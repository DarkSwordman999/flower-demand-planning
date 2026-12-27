"""Actual German cut-flower checkout turnover. Revenue is not stem demand."""
import argparse,json
from pathlib import Path
import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from xgboost import XGBRegressor
from .lifecycle import atomic_json,sha256

HORIZONS=(1,7,14)
CUTS=tuple(pd.Timestamp(x) for x in ("2018-12-31","2019-06-30","2019-12-31"))
SOURCE_COMMIT="779cf6ddb75d0b4cba564f54748f3135d1b31aac"
SOURCE_HASH="eeedb99ae728600c8e301f7fb33339d52228f8941681eb39ca01ac115e680600"

def load(path):
    d=pd.read_csv(path,sep=";",decimal=",",usecols=["Date","CutFlowers","public_holiday","school_holiday"])
    d.Date=pd.to_datetime(d.Date,format="%Y-%m-%d",errors="raise")
    d=d.sort_values("Date")
    if d.Date.isna().any() or d.Date.duplicated().any() or not d.Date.diff().dropna().eq(pd.Timedelta(days=1)).all():raise ValueError("Expected complete observed calendar")
    if d.CutFlowers.isna().any() or not np.isfinite(d.CutFlowers).all() or (d.CutFlowers<0).any():raise ValueError("Invalid actual checkout turnover")
    if d[["public_holiday","school_holiday"]].isna().any().any():raise ValueError("Missing holiday calendar")
    return d.set_index("Date")

def make_rows(d):
    y=d.CutFlowers.to_numpy(float);dates=d.index
    result=[]
    for i in range(56,len(d)):
        for h in HORIZONS:
            j=i+h
            if j>=len(d):continue
            t=dates[j];aligned=j-7*int(np.ceil(h/7));week=[y[aligned-7*k] for k in range(4)]
            mother=pd.Timestamp(year=t.year,month=5,day=1)
            mother+=pd.Timedelta(days=(6-mother.dayofweek)%7+7)
            vday=pd.Timestamp(year=t.year,month=2,day=14)
            prevyear=j-364
            row={"origin":dates[i],"target":t,"actual":y[j],"horizon":h,
                 "seasonal":week[0],"median4":float(np.median(week)),
                 "annual":y[prevyear] if prevyear>=0 else float(np.median(week)),
                 "annual_known":int(prevyear>=0),"dow_sin":np.sin(2*np.pi*t.dayofweek/7),
                 "dow_cos":np.cos(2*np.pi*t.dayofweek/7),"year_sin":np.sin(2*np.pi*t.dayofyear/365.25),
                 "year_cos":np.cos(2*np.pi*t.dayofyear/365.25),"holiday":int(d.public_holiday.iloc[j]!="no"),
                 "school_holiday":int(d.school_holiday.iloc[j]!="no"),"mother_offset":max(-15,min(15,(t-mother).days)),
                 "valentine_offset":max(-15,min(15,(t-vday).days)),"origin_day":i}
            for k in range(7):row["dow_"+str(k)]=int(t.dayofweek==k)
            for k in (0,1,2,3,6,7,13,14,20,27,42,55):row[f"lag{k}"]=y[i-k]
            for k in (7,14,28,56):
                hist=y[i-k+1:i+1]
                row[f"mean{k}"]=float(hist.mean());row[f"median{k}"]=float(np.median(hist));row[f"std{k}"]=float(hist.std())
            result.append(row)
    return pd.DataFrame(result)

def partition(r):
    a,b,c=CUTS
    parts={"train":r[r.target<=a],"validation":r[(r.origin>a)&(r.target<=b)],
           "calibration":r[(r.origin>b)&(r.target<=c)],"test":r[r.origin>c]}
    if any(len(x)==0 for x in parts.values()):raise ValueError("Empty chronological window")
    return parts

def metrics(y,p):
    y,p=np.asarray(y,float),np.asarray(p,float);err=p-y
    if y.sum()<=0:raise ValueError("Nonzero observed turnover required")
    return {"n":len(y),"wape":float(np.abs(err).sum()/y.sum()),"bias":float(err.sum()/y.sum()),
            "mae":float(np.abs(err).mean()),"rmse":float(np.sqrt(np.mean(err**2)))}

def create_models():
    return {"ridge":make_pipeline(StandardScaler(),Ridge(alpha=30)),
            "hgb":HistGradientBoostingRegressor(loss="absolute_error",max_iter=200,max_leaf_nodes=15,min_samples_leaf=20,l2_regularization=1,random_state=42),
            "xgb":XGBRegressor(objective="reg:absoluteerror",n_estimators=220,max_depth=3,learning_rate=.05,subsample=.9,
                                colsample_bytree=.85,reg_lambda=4,n_jobs=2,random_state=42,tree_method="hist")}
BASELINES=("seasonal","median4","annual")
def predict(name,model,frame,cols):
    return np.maximum(0,frame[name].to_numpy(float) if name in BASELINES else model.predict(frame[cols]))
def offsets(rows,p,per_horizon):
    result={};r=rows.actual.to_numpy()-p
    for h in HORIZONS if per_horizon else (0,):
        take=rows.horizon.eq(h).to_numpy() if h else np.ones(len(rows),bool)
        result[h]=np.quantile(r[take],[.5,.8,.95]).tolist()
    return result
def quantiles(rows,p,ofs):
    if 0 in ofs:delta=np.tile(ofs[0],(len(rows),1))
    else:delta=np.array([ofs[h] for h in rows.horizon])
    return np.maximum.accumulate(np.maximum(0,p[:,None]+delta),axis=1)
def qmetrics(y,q):
    r=np.asarray(y)[:,None]-q
    return {f"p{int(level*100)}":{"coverage":float((r[:,k]<=0).mean()),"pinball":float(np.maximum(level*r[:,k],(level-1)*r[:,k]).mean())}
            for k,level in enumerate((.5,.8,.95))}
def run(path,output):
    if sha256(path)!=SOURCE_HASH:raise ValueError("Unexpected cashier source version")
    d=load(path);rows=make_rows(d);parts=partition(rows);cols=[c for c in rows if c not in ("origin","target","actual")]
    a,v,c,t=(parts[k] for k in ("train","validation","calibration","test"))
    models=create_models();validation={}
    for name in (*BASELINES,*models):
        model=models.get(name)
        if model is not None:model.fit(a[cols],a.actual)
        validation[name]=metrics(v.actual,predict(name,model,v,cols))
    winner=min(validation,key=lambda k:validation[k]["wape"])
    finalists=create_models();model=finalists.get(winner)
    av=pd.concat([a,v],ignore_index=True)
    if model is not None:model.fit(av[cols],av.actual)
    # Choose interval scheme exclusively on calibration data, separated by the 14-day horizon.
    ca=c[c.target<=pd.Timestamp("2019-09-30")]
    cv=c[c.origin>pd.Timestamp("2019-09-30")]
    pa=predict(winner,model,ca,cols);pv=predict(winner,model,cv,cols)
    cmp={}
    for key,per_h in (("pooled",False),("by_horizon",True)):
        ofs=offsets(ca,pa,per_h);cmp[key]=qmetrics(cv.actual,quantiles(cv,pv,ofs))
    # Prefer feasible 90% validation coverage, then tail loss. Falls back transparently.
    feasible=[k for k,m in cmp.items() if m["p95"]["coverage"]>=.90]
    mode=min(feasible or list(cmp),key=lambda k:cmp[k]["p95"]["pinball"])
    full_offset=offsets(c,predict(winner,model,c,cols),mode=="by_horizon")
    p=predict(winner,model,t,cols);qs=quantiles(t,p,full_offset)
    test={k:metrics(t.actual,predict(k,None,t,cols)) for k in BASELINES}
    test["selected"]=metrics(t.actual,p)
    breakdown={}
    for h in HORIZONS:
        take=t.horizon.eq(h).to_numpy();breakdown[str(h)]={"selected":metrics(t.actual[take],p[take]),
            "seasonal":metrics(t.actual[take],t.seasonal[take]),"quantiles":qmetrics(t.actual[take],qs[take])}
    report={"source":{"url":"https://github.com/grimmlab/HorticulturalSalesPredictions","commit":SOURCE_COMMIT,"sha256":SOURCE_HASH,
            "observed_days":len(d),"start":str(d.index.min().date()),"end":str(d.index.max().date()),"unit":"cash turnover EUR; not stems"},
        "partitions":{k:{"forecast_rows":len(x),"unique_dates":x.target.nunique(),"origin_start":str(x.origin.min().date()),
            "target_end":str(x.target.max().date())} for k,x in parts.items()},
        "validation":validation,"selected":winner,"test":test,"horizons":breakdown,"calibration_comparison":cmp,"calibration_mode":mode,
        "test_quantiles":qmetrics(t.actual,qs),"test_unique_days":t.target.nunique(),
        "limitations":["one retailer; sales turnover not units or unconstrained demand","no inventory, batch expiry, costs or waste",
            "future target weather excluded; zeros remain observed cash turnover","correlated overlapping forecasts; research only"]}
    output.mkdir(parents=True,exist_ok=False)
    atomic_json(output/"metrics.json",report)
    joblib.dump({"model":model,"selected":winner,"features":cols,"offsets":full_offset,"research_only":True,"unit":"cash turnover EUR"},output/"model.joblib",compress=3)
    print(json.dumps(report,indent=2,ensure_ascii=False),flush=True)

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--source",type=Path,required=True);p.add_argument("--output",type=Path,required=True)
    a=p.parse_args();run(a.source,a.output)
if __name__=="__main__":main()
