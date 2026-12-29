"""Research-only probabilistic forecasts: hurdle, direct quantiles and calibrated blends.

Frozen historical ADI/CV² strata; missing/censored observations are never zero
demand. UCI ledger absence on an active ledger date is recorded zero *sales*,
not necessarily zero unconstrained demand. The final time block is never used
to select a candidate. All output metrics are aggregate; no customer fields.
"""
import argparse
import hashlib
import io
import json
import platform
import re
from pathlib import Path
from zipfile import ZipFile

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from . import freshretail_benchmark as fr
from .stockout_stage import SOURCE_HASH, sha

QS=np.array([.5,.8,.95])
POS_Q=np.array([.05,.25,.5,.75,.9,.97,.99])
HORIZONS=(1,7,14)
LEDGER_SHA="572e36277c2390fbfde10664750731e0a86f55e33470d91919085f0408e67bfb"
REGIMES=("smooth","erratic","intermittent","lumpy")
PROTOCOL={
    "fresh":dict(prefix="2024-12-31",train="2025-04-30",a=("2025-05-15","2025-05-31"),b=("2025-06-15","2025-06-21"),c=("2025-06-22","2025-06-29"),test=("2025-07-14","2025-07-20")),
    "uci":dict(prefix="2010-11-30",train="2011-03-31",a=("2011-04-15","2011-05-31"),b=("2011-06-15","2011-07-15"),c=("2011-07-16","2011-08-31"),test=("2011-09-15","2011-11-30")),
}

def classify(a):
    a=np.asarray(a,dtype=float); a=a[np.isfinite(a)]
    pos=a[a>0]
    if len(a)<40 or len(pos)<10: return None
    adi=len(a)/len(pos)
    cv2=float(np.var(pos)/np.mean(pos)**2)
    regime=("lumpy" if cv2>=.49 else "intermittent") if adi>=1.32 else ("erratic" if cv2>=.49 else "smooth")
    return regime,float(adi),cv2,float(a.mean())

def croston_paths(a,alpha=.1):
    """As-of forecasts; missing days do not update time/positive Bernoulli states."""
    a=np.asarray(a,float); out=np.full((len(a),3),np.nan)
    z=p=prob=None; gap=0
    for i,x in enumerate(a):
        if np.isfinite(x):
            gap+=1
            if z is None:
                if x>0: z=x; p=float(gap); prob=1/p; gap=0
            else:
                prob+=alpha*(float(x>0)-prob)
                if x>0:
                    z+=alpha*(x-z); p+=alpha*(gap-p); gap=0
        if z is not None: out[i]=[z/p,(1-alpha/2)*z/p,prob*z]
    return out

def load_uci(source):
    file=source/"online-retail-ii.zip"
    if sha(file)!=LEDGER_SHA: raise ValueError("Unexpected UCI source snapshot")
    with ZipFile(file) as z:
        with z.open("online_retail_II.xlsx") as f:
            book=pd.read_excel(io.BytesIO(f.read()),sheet_name=None,usecols=["Invoice","StockCode","Quantity","InvoiceDate"],engine="openpyxl")
    d=pd.concat(book.values(),ignore_index=True); del book
    d["date"]=pd.to_datetime(d.InvoiceDate,errors="raise").dt.normalize()
    # Dataset-wide dates with any transaction; unknown availability outside them.
    days=pd.DatetimeIndex(d.date.unique()).sort_values()
    codes=d.StockCode.astype(str).str.strip().str.upper()
    keep=codes.str.fullmatch(r"[0-9]{5}[A-Z]{0,2}",na=False)&~d.Invoice.astype(str).str.upper().str.startswith("C")&d.Quantity.gt(0)
    v=d.loc[keep,["date","Quantity"]].assign(code=codes[keep].to_numpy())
    daily=v.groupby(["code","date"]).Quantity.sum(); del d,v,codes
    cutoff=pd.Timestamp(PROTOCOL["uci"]["prefix"])
    prefix=daily.loc[daily.index.get_level_values("date")<=cutoff]
    eligible=[]
    for key,s in prefix.groupby(level=0):
        s=s.droplevel(0)
        x=s.reindex(days[(days>=s.index.min())&(days<=cutoff)],fill_value=0)
        c=classify(x)
        if c is not None: eligible.append((key,c[0],s.index.min()))
    # Pre-registered capped per-regime cohort, no selection on later outcomes.
    eligible.sort(key=lambda x:hashlib.sha256(x[0].encode()).hexdigest())
    chosen=[]
    for regime in REGIMES: chosen.extend([x for x in eligible if x[1]==regime][:120])
    blocks=[]
    for code,regime,start in chosen:
        idx=days[(days>=start)&(days<=pd.Timestamp("2011-11-30"))]
        y=daily.loc[code].reindex(idx,fill_value=0)
        blocks.append(pd.DataFrame({"series":code,"date":idx,"sales":y.to_numpy(float),"known":True,"stockout":np.nan}))
    return pd.concat(blocks,ignore_index=True),{"eligible_by_regime":{r:sum(x[1]==r for x in eligible) for r in REGIMES},"chosen_by_regime":{r:sum(x[1]==r for x in chosen) for r in REGIMES},
        "source_rows_after_aggregation":len(daily),"ledger_active_dates":len(days),"sha256":LEDGER_SHA}

def load_fresh(source):
    for part,expected in SOURCE_HASH.items():
        if sha(source/f"{part}.parquet")!=expected: raise ValueError("Unexpected FreshRetailNet source snapshot")
    # New cohort, modulus 10 residue 4 disjoint from all earlier runs.
    raw,meta=fr.load(source/"train.parquet",source/"eval.parquet",10,4)
    d=pd.DataFrame({"series":raw.store_id.astype(str)+":"+raw.product_id.astype(str),"date":raw.dt,
                    "sales":raw.sale_amount,"known":raw.stock_hour6_22_cnt.eq(0),"stockout":raw.stock_hour6_22_cnt})
    return d,{**meta,"sha256":SOURCE_HASH,"hash_modulus":10,"hash_residue":4}

def make_features(raw,prefix):
    out=[]
    for key,g in raw.groupby("series",sort=True):
        g=g.sort_values("date").set_index("date").reindex(pd.date_range(g.date.min(),g.date.max()))
        known=g.sales.where(g.known.eq(True))
        c=classify(known.loc[:prefix])
        if c is None: continue
        regime,adi,cv2,scale=c
        y=known/scale; sales=g.sales/scale
        f=pd.DataFrame(index=g.index)
        f["adi"]=adi;f["cv2"]=cv2;f["log_scale"]=np.log(scale)
        for k in (0,1,2,7,14,28):
            f[f"lag{k}"]=y.shift(k);f[f"recorded_lag{k}"]=sales.shift(k)
        for n in (7,14,28,56):
            f[f"mean{n}"]=y.rolling(n,min_periods=1).mean()
            f[f"posmean{n}"]=y.where(y>0).rolling(n,min_periods=1).mean()
            f[f"prob{n}"]=y.gt(0).where(y.notna()).rolling(n,min_periods=1).mean()
            f[f"known{n}"]=y.rolling(n,min_periods=1).count()
            f[f"st{n}"]=g.stockout.rolling(n,min_periods=1).mean()
        f[["croston","sba","tsb"]]=croston_paths(y.to_numpy())
        f["gap_days"]=(pd.Series(g.index,index=g.index)-pd.Series(g.index.where(y.gt(0)),index=g.index).ffill()).dt.days
        for h in HORIZONS:
            x=f.copy();target=g.index+pd.Timedelta(days=h)
            x["horizon"]=h
            x["dow_sin"]=np.sin(2*np.pi*target.dayofweek/7);x["dow_cos"]=np.cos(2*np.pi*target.dayofweek/7)
            x["year_sin"]=np.sin(2*np.pi*target.dayofyear/365.25);x["year_cos"]=np.cos(2*np.pi*target.dayofyear/365.25)
            x["seasonal"]=y.shift((h+6)//7*7-h).fillna(f["mean28"]).fillna(f["mean56"])
            x["y"]=y.shift(-h);x["origin"]=g.index;x["target"]=target;x["scale"]=scale;x["series"]=key;x["regime"]=regime
            x=x[(x.origin>=g.index.min()+pd.Timedelta(days=56))&x.y.notna()&x.seasonal.notna()&x.croston.notna()]
            out.append(x)
    data=pd.concat(out,ignore_index=True)
    features=[c for c in data if c not in {"y","origin","target","scale","series","regime"} and not data[c].isna().all()]
    data[features]=data[features].astype("float32")
    return data,features

def noncross(a):
    return np.sort(np.maximum(np.asarray(a,float),0),axis=1)

def hurdle_quantiles(prob,conditional):
    """Invert zero/positive mixture CDF; conditional tail approximated by interpolation."""
    prob=np.clip(np.asarray(prob,float),0,1)
    p=noncross(conditional); mass=1-prob
    u=(QS[None,:]-mass[:,None])/np.maximum(prob[:,None],1e-12)
    out=np.array([np.interp(row,POS_Q,qq) for row,qq in zip(u,p)])
    return noncross(np.where(QS[None,:]<=mass[:,None],0,out))

def fit_models(tr,features):
    # A finite square-root weighting balances large- and small-volume series.
    w=np.sqrt(tr.scale.to_numpy());w=w/w.mean()
    kwargs=dict(max_iter=70,max_leaf_nodes=31,learning_rate=.075,l2_regularization=1,random_state=42,early_stopping=False)
    direct=[]
    for q in QS:
        m=HistGradientBoostingRegressor(loss="quantile",quantile=float(q),**kwargs)
        direct.append(m.fit(tr[features],tr.y,sample_weight=w));print("direct",q,flush=True)
    clf=HistGradientBoostingClassifier(**kwargs).fit(tr[features],tr.y.gt(0),sample_weight=w)
    keep=tr.y.gt(0); positive=[]
    for q in POS_Q:
        m=HistGradientBoostingRegressor(loss="quantile",quantile=float(q),**kwargs)
        positive.append(m.fit(tr.loc[keep,features],tr.loc[keep,"y"],sample_weight=w[keep]));print("positive",q,flush=True)
    # A scale-weighted point model matches the earlier residual workflow.
    point=HistGradientBoostingRegressor(loss="absolute_error",**kwargs).fit(tr[features],tr.y,sample_weight=tr.scale/tr.scale.mean())
    return {"direct":direct,"positive":positive,"classifier":clf,"point":point}

def raw_predictions(r,features,models):
    x=r[features]
    direct=noncross(np.column_stack([m.predict(x) for m in models["direct"]]))
    hurdle=hurdle_quantiles(models["classifier"].predict_proba(x)[:,1],np.column_stack([m.predict(x) for m in models["positive"]]))
    point=np.maximum(0,models["point"].predict(x))
    return {"residual":np.repeat(point[:,None],3,axis=1),"direct":direct,"hurdle":hurdle,
            **{f"blend_{w:.2f}":w*direct+(1-w)*hurdle for w in (.25,.5,.75)}}

def measure(r,p):
    if not len(r):return None
    y=r.y.to_numpy()*r.scale.to_numpy();p=np.asarray(p)*r.scale.to_numpy()[:,None]
    err=y[:,None]-p; q=QS[None,:]
    lo=np.mean(err<-1e-9,axis=0);hi=np.mean(err<=1e-9,axis=0)
    # For distributions with atom at zero, correct nominal quantile may lie within [P(Y<q),P(Y<=q)].
    gap=np.maximum(0,np.maximum(lo-QS,QS-hi))
    pin=np.mean(np.maximum(q*err,(q-1)*err),axis=0)
    med=p[:,0];den=y.sum()
    return {"n":len(r),"series":int(r.series.nunique()),"unique_target_dates":int(r[["series","target"]].drop_duplicates().shape[0]),
            "zero_rate":float(np.mean(y==0)),"wape_p50":float(np.abs(y-med).sum()/den) if den>0 else None,
            "bias_p50":float((med-y).sum()/den) if den>0 else None,"mae_p50":float(np.abs(y-med).mean()),
            "quantiles":{str(a):{"coverage_lt":float(l),"coverage_le":float(h),"calibration_gap":float(g),"pinball":float(b)}
                         for a,l,h,g,b in zip(QS,lo,hi,gap,pin)},"mean_pinball":float(pin.mean()),
            "mean_calibration_gap":float(gap.mean())}

def point_measure(r,p):
    y=r.y.to_numpy()*r.scale.to_numpy();p=np.asarray(p)*r.scale.to_numpy();d=y.sum()
    return {"n":len(r),"wape":float(np.abs(y-p).sum()/d) if d>0 else None,
            "bias":float((p-y).sum()/d) if d>0 else None,"mae":float(np.abs(y-p).mean())}

def make_profile(r,p,mode):
    if mode=="none":return {}
    # Residual correction after quantile fitting. Width scaling for heteroscedasticity.
    scale=np.maximum(.25,p[:,2]-p[:,0]) if mode=="scaled" else np.ones(len(r))
    error=(r.y.to_numpy()[:,None]-p)/scale[:,None]
    quant=lambda e:np.array([np.quantile(e[:,i],q,method="higher") for i,q in enumerate(QS)])
    global_=quant(error);profiles={"all":global_.tolist()}
    for h in HORIZONS:
        take=r.horizon.to_numpy()==h
        if not take.any(): continue
        p_h=quant(error[take]);profiles[str(h)]=p_h.tolist()
        if mode in {"regime","scaled"}:
            for reg in REGIMES:
                mask=take&(r.regime.to_numpy()==reg);n=int(mask.sum())
                if n>=60:
                    w=n/(n+200);profiles[f"{h}:{reg}"]=(w*quant(error[mask])+(1-w)*p_h).tolist()
    return profiles

def apply_profile(r,p,mode,prof):
    if mode=="none":return noncross(p)
    sc=np.maximum(.25,p[:,2]-p[:,0]) if mode=="scaled" else np.ones(len(r))
    adj=np.asarray([prof.get(f"{int(h)}:{reg}",prof.get(str(int(h)),prof["all"])) for h,reg in zip(r.horizon,r.regime)])
    return noncross(p+sc[:,None]*adj)

def sections(r,p,raw=None):
    results={}
    for reg in ("all","intermittent_combined",*REGIMES):
        take=np.ones(len(r),bool) if reg=="all" else r.regime.isin(["intermittent","lumpy"]).to_numpy() if reg=="intermittent_combined" else r.regime.eq(reg).to_numpy()
        if not take.any(): results[reg]=None;continue
        row=r.loc[take];s=measure(row,p[take])
        s["point_baselines"]={n:point_measure(row,row[n].to_numpy()) for n in ["croston","sba","tsb","seasonal"]}
        if raw is not None:s["uncalibrated"]=measure(row,raw[take])
        results[reg]=s
    return results

def run(dataset,source,out):
    import sklearn
    config=PROTOCOL[dataset];loader=load_fresh if dataset=="fresh" else load_uci
    raw,meta=loader(source);print("source",dataset,meta,flush=True)
    d,features=make_features(raw,config["prefix"]);del raw
    print("features",len(d),d.series.nunique(),d.groupby("regime").series.nunique().to_dict(),flush=True)
    tr=d[(d.target<=config["train"])&(d.origin>=pd.Timestamp(config["prefix"]))]
    win=lambda bounds:d[d.target.between(*bounds)]
    a,b,c=map(win,(config["a"],config["b"],config["c"]))
    test=win(config["test"])
    assert tr.origin.min()>=pd.Timestamp(config["prefix"]) and tr.target.max()<a.origin.min() and a.target.max()<b.origin.min() and c.target.max()<test.origin.min()
    models=fit_models(tr,features)
    ra,rb=raw_predictions(a,features,models),raw_predictions(b,features,models)
    rankings={}
    for name in ra:
        for mode in ("none","horizon","regime","scaled"):
            if name=="residual" and mode=="none":continue
            pp=apply_profile(b,rb[name],mode,make_profile(a,ra[name],mode))
            allm=measure(b,pp)
            take=b.regime.isin(["intermittent","lumpy"]).to_numpy()
            inter=measure(b.loc[take],pp[take])
            # Focus on overall + sparse subgroup if adequate support.
            groups=[allm]+([inter] if inter and inter["series"]>=20 and inter["n"]>=100 else [])
            gap=float(np.mean([g["mean_calibration_gap"] for g in groups]))
            # Penalize calibration error beyond 2 percentage points, then rank pinball.
            penalty=float(np.mean([max(0,max(v["calibration_gap"] for v in g["quantiles"].values())-.02) for g in groups]))
            loss=float(np.mean([g["mean_pinball"]/max(1e-12,measure(b.loc[take],rb["direct"][take])["mean_pinball"] if i else measure(b,rb["direct"])["mean_pinball"]) for i,g in enumerate(groups)]))
            rankings[f"{name}/{mode}"]={"score":[penalty,loss,gap],"all":allm,"intermittent":inter}
    chosen=min(rankings,key=lambda k:rankings[k]["score"]);print("LOCKED",chosen,rankings[chosen]["score"],flush=True)
    # Calibration refit uses fresh later data, but no final-test target.
    pool=pd.concat([a,b,c],ignore_index=True); rp=raw_predictions(pool,features,models)
    names=[chosen,"residual/horizon","direct/horizon","hurdle/horizon"]
    names=list(dict.fromkeys(names));profiles={}
    for k in names:
        n,mode=k.split("/");profiles[k]=make_profile(pool,rp[n],mode)
    out.mkdir(parents=True,exist_ok=False)
    # State chosen and artifact hashes persisted BEFORE scoring final-test outcomes.
    artifact=out/"model.joblib"
    joblib.dump({"models":models,"features":features,"profiles":profiles,"chosen":chosen,"research_only":True,
                 "production_eligible":False,"protocol":config},artifact,compress=3)
    lock={"selected":chosen,"scores":rankings,"artifact_sha256":sha(artifact),"protocol":config}
    (out/"selection_lock.json").write_text(json.dumps(lock,ensure_ascii=False,allow_nan=False,indent=2))
    rt=raw_predictions(test,features,models)
    predictions={k:apply_profile(test,rt[k.split("/")[0]],k.split("/")[1],profiles[k]) for k in names}
    report={"dataset":dataset,"source":meta,"protocol":config,"features":features,"counts":{"training":len(tr),"fit_calibration":len(a),"selection":len(b),"refit":len(c),"test":len(test)},
            "selected":chosen,"selection":rankings,"eval":{k:sections(test,p,rt[k.split("/")[0]]) for k,p in predictions.items()},
            "by_horizon":{k:{str(h):sections(test.loc[test.horizon.eq(h)],p[test.horizon.eq(h).to_numpy()]) for h in HORIZONS} for k,p in predictions.items()},
            "code_sha256":sha(__file__),"artifact_sha256":sha(artifact),"selection_lock_sha256":sha(out/"selection_lock.json"),
            "versions":{"python":platform.python_version(),"numpy":np.__version__,"pandas":pd.__version__,"sklearn":sklearn.__version__},"production_eligible":False}
    restored=joblib.load(artifact);rn,rm=chosen.split("/")
    rpred=apply_profile(test,raw_predictions(test,restored["features"],restored["models"])[rn],rm,restored["profiles"][chosen])
    report["roundtrip_max_abs_difference"]=float(np.max(np.abs(rpred-predictions[chosen])))
    (out/"metrics.json").write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False)+"\n")
    print("FINAL",chosen,{k:{r:(v[r]["mean_pinball"],v[r]["mean_calibration_gap"],v[r]["series"]) if v[r] else None for r in ["all","intermittent_combined"]} for k,v in report["eval"].items()},flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--dataset",choices=PROTOCOL,required=True)
    p.add_argument("--source",type=Path,required=True);p.add_argument("--output",type=Path,required=True)
    p.add_argument("--threads",type=int,default=3);args=p.parse_args()
    with threadpool_limits(limits=args.threads):run(args.dataset,args.source,args.output)
