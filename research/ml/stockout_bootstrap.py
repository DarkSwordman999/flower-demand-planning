"""Descriptive paired clustered bootstrap; no tuning or model fitting."""
import argparse, json, sys
from pathlib import Path
import joblib
import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits
from stockout_stage import SOURCE_HASH, sha, TEST, predict

def run(repo, source, artifact):
    sys.path.insert(0,str(repo/"research"))
    from ml import freshretail_benchmark as fr
    report=json.loads((artifact/"metrics.json").read_text())
    for part,expected in SOURCE_HASH.items():
        assert sha(source/f"{part}.parquet")==expected
    assert sha(artifact/"model.joblib")==report["artifact"]["sha256"]
    model=joblib.load(artifact/"model.joblib")
    fr.CUT=pd.Timestamp("2024-12-31")
    raw,_=fr.load(source/"train.parquet",source/"eval.parquet",mod=40,remainder=2)
    d,feats,_=fr.build(raw)
    t=d[d.official_eval&d.target_known&d.target.between(*TEST)]
    assert feats==model["features"] and len(t)==report["protocol"]["n_test_uncensored"]
    y=t.y.to_numpy()*t.scale.to_numpy()
    a=np.abs(predict(model["selected"],model["model"],t,feats)*t.scale.to_numpy()-y)
    b=np.abs(t.seasonal_known.to_numpy()*t.scale.to_numpy()-y)
    assert abs(a.sum()/y.sum()-report["official_eval"][model["selected"]]["point"]["wape"])<1e-10
    paired=pd.DataFrame({"store_id":t.store_id.to_numpy(),"target":t.target.to_numpy(),"diff":a-b,"actual":y})
    rng=np.random.default_rng(42)
    out={"status":"diagnostic only","paired_wape_difference":float((a-b).sum()/y.sum()),
         "candidate":model["selected"],"baseline":"seasonal_known","n_rows":len(t),"blocks":{},
         "limitations":"Same seven dates; clustering cannot remove all shared-day or store-product dependence. Not a new holdout; no causal claims."}
    for key in ["store_id","target"]:
        g=paired.groupby(key)[["diff","actual"]].sum().to_numpy()
        replicate=[]
        for _ in range(1000):
            s=g[rng.integers(len(g),size=len(g))].sum(axis=0)
            if s[1]>0:replicate.append(s[0]/s[1])
        out["blocks"][key]={"n_clusters":len(g),"replicates":len(replicate),
                            "percentile_95_interval":np.quantile(replicate,[.025,.975]).tolist()}
    (artifact/"paired-bootstrap.json").write_text(json.dumps(out,indent=2)+"\n")
    print(json.dumps(out,indent=2))

if __name__=="__main__":
    p=argparse.ArgumentParser()
    for n in ("repo","source","artifact"): p.add_argument("--"+n,type=Path,required=True)
    a=p.parse_args()
    with threadpool_limits(limits=2):run(a.repo,a.source,a.artifact)
