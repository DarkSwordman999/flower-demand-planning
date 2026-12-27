"""Authenticated conditional wholesale forecast API; no actual procurement action."""
import os,math
from datetime import date
from pathlib import Path
import numpy as np
import pandas as pd
from fastapi import FastAPI,Depends,HTTPException
from pydantic import BaseModel,Field,ConfigDict
from .lifecycle import load_active,drift,inspect
from .predict_tokyo import predict_prepared,prepare_origin
from .predict_core import prediction,cost_proxy
from .serving_common import access,ui
from .runtime import install_runtime,read_key

class Observation(BaseModel):
    model_config=ConfigDict(extra="forbid")
    date:date
    market:str=Field(min_length=1,max_length=80)
    product:str=Field(min_length=1,max_length=100)
    quantity:float=Field(gt=0,allow_inf_nan=False)
class Query(BaseModel):
    model_config=ConfigDict(extra="forbid")
    origin:date
    history:list[Observation]=Field(min_length=1,max_length=20000)
    explain:bool=False
    allow_seasonal_fallback:bool=True
class Outcome(BaseModel):
    model_config=ConfigDict(extra="forbid")
    market:str=Field(min_length=1,max_length=80)
    product:str=Field(min_length=1,max_length=100)
    origin:date
    target:date
    actual:float=Field(gt=0,allow_inf_nan=False)
    point:float=Field(ge=0,allow_inf_nan=False)
    p05:float=Field(ge=0,allow_inf_nan=False)
    p50:float=Field(ge=0,allow_inf_nan=False)
    p80:float=Field(ge=0,allow_inf_nan=False)
    p95:float=Field(ge=0,allow_inf_nan=False)
class Outcomes(BaseModel):
    model_config=ConfigDict(extra="forbid")
    version:str
    records:list[Outcome]=Field(min_length=1,max_length=10000)

def history_frame(req):
    d=pd.DataFrame([x.model_dump() for x in req.history]);d.date=pd.to_datetime(d.date)
    origin=pd.Timestamp(req.origin)
    if d.date.max()>origin:raise ValueError("Future observations forbidden")
    if d.duplicated(["date","market","product"]).any():raise ValueError("Duplicate observations")
    if d.date.min()<origin-pd.Timedelta(days=1500):raise ValueError("History too long")
    return d

def seasonal_fallback(d,origin):
    """Same-weekday point only, no fabricated quantiles or zero closures."""
    origin=pd.Timestamp(origin);out=[]
    for (market,product),g in d.groupby(["market","product"]):
        g=g.set_index("date").quantity.sort_index()
        seen=g[g.index>=origin-pd.Timedelta(days=28)]
        if seen.empty:continue
        for h in range(1,15):
            target=origin+pd.Timedelta(days=h)
            v=g[(g.index<=origin)&(g.index.dayofweek==target.dayofweek)&(g.index>=origin-pd.Timedelta(days=35))]
            point=float(v.iloc[-1]) if len(v) else float(seen.mean())
            out.append({"market":market,"product":product,"target":str(target.date()),"horizon":h,
                        "ensemble_stems":point,"p05_stems":None,"p50_stems":None,"p80_stems":None,"p95_stems":None})
    if not out:raise ValueError("No recent observed trade")
    return out

def grouped_shapley(a,row):
    """Grouped permutation Shapley on ensemble point; hold series and target date fixed."""
    cols=a["features"];ref=a["reference"]; original=row.iloc[0].to_dict();base=original.copy()
    groups={}
    for c in cols:
        if c.startswith("series_") or c in ("horizon","target_dow","month","year_sin","year_cos"):continue
        s=ref[c]
        if s["kind"]!="numeric":continue
        key=("lags" if c.startswith("lag") else "rolling_statistics" if c.startswith(("mean","std","count")) else c)
        groups.setdefault(key,[]).append(c);base[c]=s["median"]
    labels=list(groups);rng=np.random.default_rng(42);orders=[list(rng.permutation(labels)) for _ in range(16)]
    states=[]
    for order in orders:
        cur=base.copy();states.append({k:cur[k] for k in cols})
        for name in order:
            for c in groups[name]:cur[c]=original[c]
            states.append({k:cur[k] for k in cols})
    p=prediction(a,pd.DataFrame(states,columns=cols)).reshape(len(orders),len(labels)+1)*original["scale"]
    phi=dict.fromkeys(labels,0.)
    for order,values in zip(orders,p):
        for k,v in zip(order,np.diff(values)):phi[k]+=float(v)/len(orders)
    return {"method":"baseline substitution grouped Shapley, 16 seeded permutations","market_series_id":int(original["series_id"]),
            "horizon":int(original["horizon"]),"base_stems":float(p[0,0]),"point_stems":float(p[0,-1]),
            "contributions_stems":phi,"causal":False}

def create_app(root:Path,key:str,settings=None,loader=None,signature=None,inspector=inspect):
    check=access(key);app=FastAPI(title="FloraPlan research ML",version="1")
    cache=install_runtime(app,root,"flower-tokyo",key,settings,loader,signature)
    def current():
        try:return cache.get()
        except RuntimeError as e:raise HTTPException(503,"No verified research model") from e
    @app.get("/",include_in_schema=False)
    def home():return ui("ФлораПлан ML — исследование","v1/predict")
    @app.get("/health")
    def health():
        _,m,f=current();return {"status":"ok","fallback_version":f,"research_only":True}
    @app.get("/v1/model",dependencies=[Depends(check)])
    def model():
        _,m,f=current();return {**{k:v for k,v in m.items() if k!="spec"},"fallback_version":f}
    @app.post("/v1/predict",dependencies=[Depends(check)])
    def predict(req:Query):
        try:d=history_frame(req)
        except ValueError as e:raise HTTPException(422,str(e)) from e
        try:a,m,f=current()
        except HTTPException:
            if not req.allow_seasonal_fallback:raise
            try:rows=seasonal_fallback(d,req.origin)
            except ValueError as e:raise HTTPException(422,str(e)) from e
            return {"model_version":None,"fallback":True,"fallback_reason":"no_verified_model",
                    "research_only":True,"quantiles_available":False,"rows":rows}
        try:
            rows=prepare_origin(a,d,req.origin)
            pred=predict_prepared(a,rows)
        except ValueError as e:
            # Unknown or stale series never silently enter a model trained on different items.
            if not req.allow_seasonal_fallback:raise HTTPException(422,str(e)) from e
            try:points=seasonal_fallback(d,req.origin)
            except ValueError as err:raise HTTPException(422,str(err)) from err
            return {"model_version":None,"fallback":True,"fallback_reason":"incompatible_history",
                    "research_only":True,"quantiles_available":False,"rows":points}
        pred["origin"]=pd.to_datetime(pred.origin).dt.strftime("%Y-%m-%d")
        pred["target"]=pd.to_datetime(pred.target).dt.strftime("%Y-%m-%d")
        return {"model_version":m["version"],"fallback":f,"research_only":True,"quantiles_available":True,
                "domain":"conditional wholesale stems","rows":pred.to_dict("records"),
                "explanation":grouped_shapley(a,rows.iloc[:1]) if req.explain else None}
    @app.post("/v1/monitor",dependencies=[Depends(check)])
    def monitor(req:Query):
        a,m,f=current()
        try:x=prepare_origin(a,history_frame(req),req.origin)
        except ValueError as e:raise HTTPException(422,str(e)) from e
        return {"model_version":m["version"],"n_forecasts":len(x),"feature_drift":drift(x[a["features"]],a["reference"]),
                "prediction_drift":drift(pd.DataFrame({"normalized_point":prediction(a,x)}),a["point_reference"]),
                "warning":"Overlapping horizons correlated; PSI heuristic, not formal significance"}
    @app.post("/v1/outcomes",dependencies=[Depends(check)])
    def outcomes(req:Outcomes):
        try:m=inspector(root,req.version)
        except (ValueError,OSError,KeyError) as e:raise HTTPException(422,"Unknown or invalid version") from e
        if m["domain"]!="flower-tokyo":raise HTTPException(422,"Wrong version domain")
        keys=set()
        published=m.get("spec",{}).get("series")
        allowed={(str(item["market"]),str(item["product"])) for item in published} if published else None
        for r in req.records:
            k=(r.market,r.product,r.origin,r.target)
            if k in keys or not 1<=(r.target-r.origin).days<=14 or not r.p05<=r.p50<=r.p80<=r.p95 or (allowed is not None and (r.market,r.product) not in allowed):raise HTTPException(422,"Misaligned or unordered forecast outcomes")
            keys.add(k)
        y=np.array([r.actual for r in req.records]);p=np.array([r.point for r in req.records])
        res={"model_version":req.version,"n":len(y),"series_dates":len({(r.market,r.product,r.target) for r in req.records}),"wape":float(abs(p-y).sum()/y.sum()),"bias":float((p-y).sum()/y.sum()),
             "coverage":{name:float(np.mean(y<=np.array([getattr(r,name) for r in req.records]))) for name in ("p05","p50","p80","p95")},
             "pinball_stems":{name:float(np.mean(np.maximum(level*(y-q),(level-1)*(y-q))))
                 for name,level in (("p05",.05),("p50",.5),("p80",.8),("p95",.95))
                 for q in [np.array([getattr(r,name) for r in req.records])]},
             "cost_proxy":cost_proxy(y,p),"note":"Caller-supplied observed positive wholesale outcomes, hypothetical cost ratio; no real procurement saving"}
        return res
    return app
def app():return create_app(Path(os.environ["ML_REGISTRY"]),read_key())
