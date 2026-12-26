"""Real-data rolling-origin comparison. All models see the same point-in-time predictors."""
import argparse,json,time,warnings
from pathlib import Path
import joblib
import numpy as np
import pandas as pd
from scipy.optimize import minimize
from sklearn.compose import ColumnTransformer,TransformedTargetRegressor
from sklearn.impute import SimpleImputer
from sklearn.preprocessing import OneHotEncoder,StandardScaler
from sklearn.pipeline import Pipeline
from sklearn.linear_model import Ridge,ElasticNet
from sklearn.ensemble import AdaBoostRegressor,RandomForestRegressor,HistGradientBoostingRegressor
from sklearn.neural_network import MLPRegressor
from catboost import CatBoostRegressor
from lightgbm import LGBMRegressor
from xgboost import XGBRegressor
from statsmodels.tsa.holtwinters import ExponentialSmoothing

GROUP=["item","store"]
NUM=["horizon","dow","month","day_year","is_holiday","is_school_holiday","lag0","lag1","lag7","lag14",
     "lag28","lag364","mean7","mean28","temp_origin","seasonal_naive"]
FEATURES=GROUP+NUM
QUANTILES=(.5,.8,.95)

def prepare(d):
    d=d.copy();d["date"]=pd.to_datetime(d.date).dt.normalize()
    if d.duplicated(GROUP+["date"]).any():raise ValueError("Duplicate series-day")
    if (d.qty.dropna()<0).any():raise ValueError("Negative sales")
    for col in GROUP:d[col]=d[col].astype(str)
    for c in ("temp","holiday","school_holiday"):
        if c not in d:d[c]=np.nan if c=="temp" else 0
    return d

def croston(y,alpha=.1):
    y=np.asarray(y,dtype=float);nz=np.flatnonzero(y>0)
    if len(nz)==0:return 0.
    z,p,last=y[nz[0]],float(nz[0]+1),nz[0]
    for i in nz[1:]:
        z+=alpha*(y[i]-z);p+=alpha*(i-last-p);last=i
    return (1-alpha/2)*z/max(p,1.)

def rows(d,hmax=14,stride=3,future_only=False):
    d=prepare(d);out=[]
    for key,g in d.groupby(GROUP,sort=False):
        g=g.sort_values("date").set_index("date").asfreq("D").reset_index()
        item,store=key
        # Missing observations remain missing. No synthetic targets or future weather.
        for h in range(1,hmax+1):
            t=pd.DataFrame({"item":item,"store":store,"date":g.date,
                            "origin":g.date-pd.to_timedelta(h,unit="D"),"actual":g.qty,"horizon":h,
                            "dow":g.date.dt.dayofweek,"month":g.date.dt.month,"day_year":g.date.dt.dayofyear,
                            "is_holiday":g.holiday,"is_school_holiday":g.school_holiday})
            for lag in (0,1,7,14,28,364):t[f"lag{lag}"]=g.qty.shift(h+lag)
            t["mean7"]=g.qty.shift(h).rolling(7,min_periods=5).mean()
            t["mean28"]=g.qty.shift(h).rolling(28,min_periods=14).mean()
            t["temp_origin"]=g.temp.shift(h);t["seasonal_naive"]=g.qty.shift(7*((h+6)//7))
            observed=t.actual.isna() if future_only else t.actual.notna()
            valid=observed&t.lag0.notna()&t.seasonal_naive.notna()&t.mean7.notna()&(((t.origin-pd.Timestamp("1970-01-01")).dt.days%stride)==0)
            out.append(t[valid])
    return pd.concat(out,ignore_index=True)

def split(d):
    days=np.sort(d.date.unique());cuts=[pd.Timestamp(days[int(len(days)*v)]) for v in (.60,.75,.85)]
    groups=[d[d.date<cuts[0]],d[(d.origin>=cuts[0])&(d.date<cuts[1])],
            d[(d.origin>=cuts[1])&(d.date<cuts[2])],d[d.origin>=cuts[2]]]
    if min(map(len,groups))==0:raise ValueError("Not enough independent cohorts on 14-day horizon")
    return groups

def preprocessor():
    return ColumnTransformer([("num",Pipeline([("fill",SimpleImputer(strategy="median",add_indicator=True,keep_empty_features=True)),("scale",StandardScaler())]),NUM),
                              ("cat",OneHotEncoder(handle_unknown="ignore",sparse_output=False),GROUP)])
def pipe(m):return Pipeline([("prep",preprocessor()),("model",m)])
def candidates(seed):
    return {"ridge":pipe(Ridge(alpha=10.)),
            "elasticnet":pipe(ElasticNet(alpha=.05,l1_ratio=.5,max_iter=3000)),
            "adaboost":pipe(AdaBoostRegressor(n_estimators=100,learning_rate=.1,loss="linear",random_state=seed)),
            "random_forest":pipe(RandomForestRegressor(n_estimators=100,max_depth=12,min_samples_leaf=8,n_jobs=2,random_state=seed)),
            "hist_gradient":pipe(HistGradientBoostingRegressor(loss="absolute_error",max_iter=150,max_leaf_nodes=31,random_state=seed)),
            "catboost":pipe(CatBoostRegressor(loss_function="MAE",iterations=200,depth=5,learning_rate=.07,random_seed=seed,thread_count=2,verbose=False,allow_writing_files=False)),
            "xgboost":pipe(XGBRegressor(objective="reg:absoluteerror",n_estimators=200,max_depth=5,learning_rate=.07,random_state=seed,n_jobs=2)),
            "mlp_adam":TransformedTargetRegressor(regressor=pipe(MLPRegressor(hidden_layer_sizes=(64,32),solver="adam",alpha=.01,batch_size=256,
                 learning_rate_init=.001,max_iter=100,early_stopping=True,validation_fraction=.15,n_iter_no_change=10,random_state=seed)),transformer=StandardScaler()),
            "lightgbm_p50":pipe(LGBMRegressor(objective="quantile",alpha=.5,n_estimators=200,learning_rate=.05,num_leaves=31,min_child_samples=15,n_jobs=2,random_state=seed,verbosity=-1))}
def stats_predictions(d,target):
    """Refit classical models at each origin with only preceding observed data."""
    data=prepare(d);lookup={key:g.sort_values("date").set_index("date").qty for key,g in data.groupby(GROUP)}
    result={"ets":pd.Series(index=target.index,dtype=float),"croston":pd.Series(index=target.index,dtype=float)}
    start=time.perf_counter()
    for (item,store,origin),g in target.groupby(GROUP+["origin"]):
        s=lookup[(item,store)].loc[:origin].tail(365).asfreq("D")
        # No missing target fabrication; model uses most recent contiguous history.
        if s.isna().any():s=s.loc[s.index[s.isna()][-1]+pd.Timedelta(days=1):]
        if len(s)<7:
            forecast=np.repeat(float(g.lag0.iloc[0]),14); cr=float(g.lag0.iloc[0])
        else:
            cr=croston(s.to_numpy())
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    fit=ExponentialSmoothing(s.to_numpy(),trend=None,seasonal="add" if len(s)>=14 else None,seasonal_periods=7 if len(s)>=14 else None,initialization_method="estimated").fit(use_brute=False)
                    forecast=np.clip(fit.forecast(14),0,None)
            except (ValueError,TypeError,RuntimeError,FloatingPointError):
                forecast=np.resize(s.to_numpy()[-7:],14)
        result["ets"].loc[g.index]=forecast[g.horizon.to_numpy()-1]
        result["croston"].loc[g.index]=cr
    return {k:v.to_numpy() for k,v in result.items()},time.perf_counter()-start

def point_metrics(y,pred):
    y=np.asarray(y);pred=np.asarray(pred);err=pred-y; denom=np.abs(y).sum()
    return dict(n=len(y),wape=float(np.abs(err).sum()/denom) if denom else None,
                bias=float(err.sum()/denom) if denom else None,mae=float(np.abs(err).mean()),rmse=float(np.sqrt((err**2).mean())))
def quantile_metrics(y,qs):
    y=np.asarray(y);metrics={}
    for i,q in enumerate(QUANTILES):
        delta=y-qs[:,i]
        metrics[f"p{int(q*100)}_pinball"]=float(np.maximum(q*delta,(q-1)*delta).mean())
        metrics[f"p{int(q*100)}_coverage"]=float((delta<=0).mean())
    return metrics
def calibrate_offsets(c,p):
    return np.array([np.quantile(np.asarray(c.actual)-p,q) for q in QUANTILES])
def quantiles(p,offsets):
    return np.maximum.accumulate(np.maximum(0,p[:,None]+offsets),axis=1)
def blend_weights(pred,y):
    # Optimise validation MAE only. Validation and final test never overlap.
    n=pred.shape[1];r=minimize(lambda w:np.abs(pred@w-y).mean(),np.ones(n)/n,method="SLSQP",
                            bounds=[(0,1)]*n,constraints=[{"type":"eq","fun":lambda w:w.sum()-1}],options={"maxiter":400,"ftol":1e-8})
    w=np.clip(r.x,0,1) if r.success else np.ones(n)
    return w/w.sum()
def run(d,out,seed=42,stride=3):
    allrows=rows(d,stride=stride);a,v,c,t=split(allrows)
    partitions={"validation":v,"calibration":c,"test":t}
    predictions={};reports={};fitted={}
    for name,m in candidates(seed).items():
        start=time.perf_counter();m.fit(a[FEATURES],a.actual);fit=time.perf_counter()-start
        predictions[name]={k:np.maximum(0,m.predict(part[FEATURES])) for k,part in partitions.items()}
        reports[name]={"fit_seconds":round(fit,3)}
        fitted[name]=m
        print(name,"fit",round(fit,2),"validation WAPE",round(point_metrics(v.actual,predictions[name]["validation"])["wape"],4),flush=True)
    # Native quantile LightGBM, not just point forecast with residuals.
    native={}
    for q in (.8,.95):
        model=pipe(LGBMRegressor(objective="quantile",alpha=q,n_estimators=200,learning_rate=.05,num_leaves=31,min_child_samples=15,n_jobs=2,random_state=seed,verbosity=-1))
        model.fit(a[FEATURES],a.actual);native[q]=model
    for name in ("seasonal_naive","mean7"):
        predictions[name]={k:part[name].to_numpy() for k,part in partitions.items()};reports[name]={"fit_seconds":0.0}
    elapsed=0.
    for k,p in partitions.items():
        stats,dt=stats_predictions(d,p);elapsed+=dt
        for n,pred in stats.items():predictions.setdefault(n,{})[k]=pred;reports.setdefault(n,{"fit_seconds":None})
    names=list(fitted)
    weights=blend_weights(np.column_stack([predictions[n]["validation"] for n in names]),v.actual.to_numpy())
    predictions["ensemble"]={k:np.column_stack([predictions[n][k] for n in names])@weights for k in partitions}
    reports["ensemble"]={"fit_seconds":0.}
    selected=min(predictions,key=lambda n:point_metrics(v.actual,predictions[n]["validation"])["wape"])
    model_bundle={}
    for n,pp in predictions.items():
        offsets=calibrate_offsets(c,pp["calibration"]); qs=quantiles(pp["test"],offsets)
        reports[n].update({"validation":point_metrics(v.actual,pp["validation"]),"test_point":point_metrics(t.actual,pp["test"]),
                           "test_quantile":quantile_metrics(t.actual,qs),"test_calibrated_p50":point_metrics(t.actual,qs[:,0]),
                           "quantile_offsets":offsets.tolist(),
                           "test_by_horizon":{str(h):point_metrics(t.actual[t.horizon==h],pp["test"][(t.horizon==h).to_numpy()]) for h in range(1,15)},
                           "test_by_item":{str(item):point_metrics(t.actual[t.item==item],pp["test"][(t.item==item).to_numpy()]) for item in sorted(t.item.unique())}})
        if n in fitted:model_bundle[n]={"estimator":fitted[n],"offsets":offsets}
    cal_q=np.column_stack([predictions["lightgbm_p50"]["calibration"]]+[np.maximum(0,native[q].predict(c[FEATURES])) for q in (.8,.95)])
    test_q=np.column_stack([predictions["lightgbm_p50"]["test"]]+[np.maximum(0,native[q].predict(t[FEATURES])) for q in (.8,.95)])
    offsets=np.array([np.quantile(c.actual-cal_q[:,i],q) for i,q in enumerate(QUANTILES)])
    qnative=np.maximum.accumulate(np.maximum(0,test_q+offsets),axis=1)
    reports["lightgbm_native_quantiles"]={"test_quantile":quantile_metrics(t.actual,qnative),"test_calibrated_p50":point_metrics(t.actual,qnative[:,0]),"offsets":offsets.tolist()}
    model_bundle["lightgbm_native_quantiles"]={"p50":fitted["lightgbm_p50"],"p80":native[.8],"p95":native[.95],"offsets":offsets}
    model_bundle["ensemble"]={"names":names,"weights":weights,"offsets":calibrate_offsets(c,predictions["ensemble"]["calibration"])}
    model_bundle["__metadata__"]={"selected_on_validation_wape":selected,"features":FEATURES,"series":d[GROUP].drop_duplicates().values.tolist()}
    joblib.dump(model_bundle,out/"models.joblib",compress=3)
    report={"source_rows":len(d),"observed_rows":int(d.qty.notna().sum()),"series":int(d.groupby(GROUP).ngroups),
            "stride_days":stride,"cohorts":{k:{"n":len(p),"first_target":str(p.date.min().date()),"last_target":str(p.date.max().date()),
                         "first_origin":str(p.origin.min().date()),"last_origin":str(p.origin.max().date())} for k,p in zip(("train","validation","calibration","test"),(a,v,c,t))},
            "selected_on_validation_wape":selected,"ensemble_weights":dict(zip(names,weights.tolist())),"classical_total_seconds":elapsed,
            "models":reports}
    return report
def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--csv",type=Path,required=True);ap.add_argument("--output",type=Path,required=True);ap.add_argument("--stride",type=int,default=3)
    a=ap.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    r=run(pd.read_csv(a.csv),a.output,stride=a.stride)
    (a.output/"benchmark.json").write_text(json.dumps(r,indent=2,ensure_ascii=False),encoding="utf-8")
    print(json.dumps(r,indent=2,ensure_ascii=False))
if __name__=="__main__":main()
