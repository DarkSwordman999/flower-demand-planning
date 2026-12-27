"""Empirical conditional quantile offsets, inference-only numpy/pandas."""
import numpy as np
import re
Q=(.05,.5,.8,.95)
MODES=("global","horizon","series","series_horizon")
def keys(rows,mode):
    h=np.asarray(rows.horizon,dtype=int);s=np.asarray(rows.series_id,dtype=int)
    if not ((h>=1)&(h<=14)).all() or (s<0).any():raise ValueError("Invalid horizon or series")
    bucket=np.where(h<=3,0,np.where(h<=7,1,2))
    if mode=="global":return np.full(len(h),"global",dtype=object)
    if mode=="horizon":return np.array([f"h{v}" for v in bucket],dtype=object)
    if mode=="series":return np.array([f"s{v}" for v in s],dtype=object)
    if mode=="series_horizon":return np.array([f"s{a}:h{b}" for a,b in zip(s,bucket)],dtype=object)
    raise ValueError("Unknown offset mode")
def fit(rows,raw,mode,shrink=500,min_rows=100):
    raw=np.asarray(raw,float);y=rows.y.to_numpy(float)
    if raw.shape!=(len(y),len(Q)) or len(y)<min_rows or not np.isfinite(raw).all() or not np.isfinite(y).all():raise ValueError("Aligned observed calibration rows required")
    labels=keys(rows,mode);residual=y[:,None]-raw
    def quantile(r):return np.array([np.quantile(r[:,i],q,method="higher") for i,q in enumerate(Q)])
    global_offsets=quantile(residual);offsets={};counts={}
    if mode!="global":
        for key in sorted(set(labels)):
            mask=labels==key;n=int(mask.sum())
            if n<min_rows:continue
            w=n/(n+shrink)
            offsets[key]=(w*quantile(residual[mask])+(1-w)*global_offsets).tolist();counts[key]=n
    return {"mode":mode,"global":global_offsets.tolist(),"offsets":offsets,"counts":counts,"shrink":shrink,"min_rows":min_rows}
def validate_profile(profile):
    if not isinstance(profile,dict) or profile.get("mode") not in MODES:raise ValueError("Invalid calibration profile")
    offsets=profile.get("offsets");counts=profile.get("counts")
    if not isinstance(offsets,dict) or not isinstance(counts,dict) or set(offsets)!=set(counts) or len(offsets)>2000:raise ValueError("Invalid group profile")
    pattern={"global":r"global","horizon":r"h[012]","series":r"s[0-9]+","series_horizon":r"s[0-9]+:h[012]"}[profile["mode"]]
    if profile["mode"]=="global" and offsets:raise ValueError("Unexpected global overrides")
    for k,v in offsets.items():
        if not re.fullmatch(pattern,k) or type(counts[k]) is not int or counts[k]<1:raise ValueError("Invalid group key/count")
        a=np.asarray(v,float)
        if a.shape!=(len(Q),) or not np.isfinite(a).all():raise ValueError("Invalid group vector")
    g=np.asarray(profile.get("global"),float)
    if g.shape!=(len(Q),) or not np.isfinite(g).all():raise ValueError("Invalid global vector")
def apply(rows,raw,profile):
    validate_profile(profile)
    raw=np.asarray(raw,float);base=np.asarray(profile["global"],float)
    if raw.shape!=(len(rows),len(Q)) or base.shape!=(len(Q),) or not np.isfinite(raw).all() or not np.isfinite(base).all():raise ValueError("Invalid quantile shape or offsets")
    labels=keys(rows,profile["mode"]);out=np.repeat(base[None,:],len(rows),axis=0)
    for k in set(labels):
        if k not in profile["offsets"]:continue
        value=np.asarray(profile["offsets"][k],float)
        if value.shape!=base.shape or not np.isfinite(value).all():raise ValueError("Invalid conditional offsets")
        out[labels==k]=value
    return np.sort(np.maximum(0,raw+out),axis=1)
