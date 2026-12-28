"""Prespecified asymmetric residual profiles on an untouched residue-3 cohort.

Model fixed to previous selected HGB-uncensored architecture; profile choice on
a chronological calibration-validation split only. Official eval scored once.
"""
import argparse,json,platform,sys
from pathlib import Path
import numpy as np,pandas as pd,joblib
from threadpoolctl import threadpool_limits
from stockout_stage import SOURCE_HASH, sha, fit, predict, point_metrics, qmetrics, QS, TEST, window

CUT="2025-04-30"; A=("2025-05-15","2025-05-31"); B=("2025-06-15","2025-06-21"); C=("2025-06-22","2025-06-29")
# name, group profile, recent-only fit, conservative P80/P95 offsets
GRID=[("global_pool","global",False,False),("horizon_pool","horizon",False,False),
      ("volume_pool","volume",False,False),("stockout_pool","stockout",False,False),
      ("joint_pool","joint",False,False),("horizon_recent","horizon",True,False),
      ("joint_recent","joint",True,False),("horizon_conservative","horizon",False,True),
      ("joint_conservative","joint",False,True)]

def groups(r,mode,bins):
    h=r.horizon.astype(int).astype(str).to_numpy()
    volume=np.searchsorted(np.asarray(bins),r.scale.to_numpy(),side="right").astype(str)
    st=r.stockout_mean28.to_numpy(float)
    exposure=np.searchsorted([.5,2.,5.],np.nan_to_num(st,nan=-1),side="right").astype(str)
    exposure=np.where(np.isnan(st),"missing",exposure)
    if mode=="volume": return np.char.add(np.char.add(h,":"),volume)
    if mode=="stockout": return np.char.add(np.char.add(h,":"),exposure)
    if mode=="joint": return np.char.add(np.char.add(np.char.add(np.char.add(h,":"),volume),":"),exposure)
    return h

def make_profile(r,p,mode,recent,conservative,bins):
    if recent:
        keep=r.target>=r.target.max()-pd.Timedelta(days=6);r=r[keep];p=p[keep.to_numpy()]
    res=r.y.to_numpy()-p
    levels=(.5,.82,.97) if conservative else QS
    quant=lambda e:np.quantile(e,levels,method="higher")
    overall=quant(res); horizon={};detail={};n_detail={}
    hvals=r.horizon.astype(int).astype(str).to_numpy()
    for h in np.unique(hvals):
        e=res[hvals==h];n=len(e)
        if n>=100: horizon[h]=quant(e).tolist()
    if mode not in ("global","horizon"):
        g=groups(r,mode,bins)
        for label in np.unique(g):
            take=g==label;n=int(take.sum())
            if n<30:continue
            base=np.asarray(horizon.get(label.split(":")[0],overall))
            w=n/(n+200)
            detail[label]=(w*quant(res[take])+(1-w)*base).tolist();n_detail[label]=n
    return {"mode":mode,"recent":recent,"conservative":conservative,"levels":list(levels),"bins":bins,
            "overall":overall.tolist(),"horizon":horizon,"detail":detail,"detail_counts":n_detail,"n_fit":len(r)}

def qp(r,p,prof):
    if prof["mode"]=="global":
        offsets=np.repeat([prof["overall"]],len(r),axis=0)
    else:
        g=groups(r,prof["mode"],prof["bins"])
        offsets=np.array([prof["detail"].get(k,prof["horizon"].get(k.split(":")[0],prof["overall"])) for k in g])
    return np.sort(np.maximum(0,p[:,None]+offsets),axis=1)

def selection_score(metrics):
    a,b,c=(metrics[str(q)]["coverage"] for q in QS)
    penalty=max(0,abs(a-.5)-.08)+max(0,.78-b)+max(0,b-.85)+max(0,.93-c)+max(0,c-.98)
    loss=float(np.mean([metrics[str(q)]["pinball"] for q in QS]))
    # Admissible risk-coverages first; then proper scoring rule.
    return (penalty>1e-12,round(penalty,12),loss)

def bootstrap(t,a,b):
    # Mean pinball difference on paired genuine observed targets, not a causal claim.
    y=t.y.to_numpy()[:,None];q=np.asarray(QS)
    loss=lambda p:np.maximum(q*(y-p),(q-1)*(y-p)).mean(axis=1)*t.scale.to_numpy()
    d=loss(a)-loss(b)
    df=pd.DataFrame({"d":d,"store_id":t.store_id.to_numpy(),"target":t.target.to_numpy()})
    rng=np.random.default_rng(42);out={"difference":float(np.mean(d)),"blocks":{}}
    for key in ["store_id","target"]:
        g=df.groupby(key).d.agg(["sum","count"]).to_numpy()
        vals=[]
        for _ in range(1000):
            x=g[rng.integers(len(g),size=len(g))].sum(axis=0);vals.append(x[0]/x[1])
        out["blocks"][key]={"n_clusters":len(g),"ci95_descriptive":np.quantile(vals,[.025,.975]).tolist()}
    return out

def run(repo,source,out):
    sys.path.insert(0,str(repo/"research"));from ml import freshretail_benchmark as fr
    import sklearn,pyarrow
    for part,expected in SOURCE_HASH.items():assert sha(source/f"{part}.parquet")==expected
    fr.CUT=pd.Timestamp("2024-12-31")
    raw,sample=fr.load(source/"train.parquet",source/"eval.parquet",mod=40,remainder=3)
    d,feats,scale=fr.build(raw);del raw
    print("sample",sample,len(scale),len(d),flush=True)
    tr=d[d.target<=CUT]
    train_scale=tr[["store_id","product_id","scale"]].drop_duplicates().scale.to_numpy()
    bins=np.quantile(train_scale,[.3333,.6667]).tolist()
    m=fit("hgb_uncensored",tr,feats)
    a=window(d,*A);a=a[a.target_known];b=window(d,*B);b=b[b.target_known];c=window(d,*C);c=c[c.target_known]
    assert tr.target.max()<a.origin.min() and a.target.max()<b.origin.min()
    pa=predict("hgb_uncensored",m,a,feats);pb=predict("hgb_uncensored",m,b,feats)
    validation={};specs={}
    for name,mode,recent,conservative in GRID:
        prof=make_profile(a,pa,mode,recent,conservative,bins)
        v=qmetrics(b,qp(b,pb,prof));score=selection_score(v)
        validation[name]={"metrics":v,"score":list(score),"fit_n":prof["n_fit"]}
        specs[name]=(mode,recent,conservative)
        print("calibration-val",name,validation[name],flush=True)
    chosen=min(validation,key=lambda x:tuple(validation[x]["score"]))
    print("LOCKED_PROFILE",chosen,flush=True)
    pooled=pd.concat([a,b,c],ignore_index=True);pp=predict("hgb_uncensored",m,pooled,feats)
    profiles={n:make_profile(pooled,pp,*specs[n],bins) for n in {chosen,"horizon_pool"}}
    # Test used only here after architecture and calibration rule fixed.
    test=window(d[d.official_eval],*TEST);known=test[test.target_known]
    assert pooled.target.max()<known.origin.min()
    p=predict("hgb_uncensored",m,known,feats)
    preds={n:qp(known,p,v) for n,v in profiles.items()}
    result={n:qmetrics(known,pr) for n,pr in preds.items()}
    by_horizon={n:{str(int(h)):qmetrics(known[known.horizon==h],pr[known.horizon.to_numpy()==h]) for h in sorted(known.horizon.unique())}
                for n,pr in preds.items()}
    boot=bootstrap(known,preds[chosen],preds["horizon_pool"])
    out.mkdir(parents=True,exist_ok=False);file=out/"model.joblib"
    joblib.dump({"model":m,"features":feats,"scale":scale,"profile":profiles[chosen],"selected_profile":chosen,
                 "research_only":True,"hash_modulus":40,"hash_remainder":3,"production_eligible":False},file,compress=3)
    restored=joblib.load(file)
    restored_q=qp(known,predict("hgb_uncensored",restored["model"],known,feats),restored["profile"])
    report={"source":"Dingdong-Inc/FreshRetailNet-LT CC BY 4.0; normalized real sales quantities, not stems",
            "source_sha256":SOURCE_HASH,"code_sha256":sha(__file__),"sample":{**sample,"used_series":len(scale),"rows":len(d),
                "hash_modulus":40,"hash_remainder":3,"disjoint_prior_mod10_residues":[0,1,2],"scale_cutoff":"2024-12-31"},
            "protocol":{"fixed_model":"HGB uncensored selected earlier on disjoint residue2; no model changes here",
                "train_cutoff":CUT,"profile_fit":A,"profile_selection":B,"calibration_refit":C,
                "refit_pooled":[A,B,C],"official_eval":TEST,"criterion":"coverage corridor P50 .42-.58, P80 .78-.85, P95 .93-.98; choose minimal violation then mean pinball. no eval selection",
                "n_train":len(tr),"n_fit":len(a),"n_selection":len(b),"n_refit_tail":len(c),"n_test_all":len(test),
                "n_test_uncensored":len(known),"n_test_censored":len(test)-len(known)},
            "selected_profile":chosen,"validation":validation,"point_metrics":point_metrics(known,p),"eval_quantiles":result,
            "by_horizon":by_horizon,"paired_bootstrap_vs_horizon_pool":boot,
            "artifact":{"sha256":sha(file),"roundtrip_max_abs_difference":float(np.max(np.abs(restored_q-preds[chosen]))),"production_eligible":False},
            "environment":{"python":platform.python_version(),"numpy":np.__version__,"pandas":pd.__version__,
                "sklearn":sklearn.__version__,"pyarrow":pyarrow.__version__,"joblib":joblib.__version__},
            "limitations":["Independent series; same calendar/source, no new time window.",
                "Only uncensored observed targets scored, no true lost demand.",
                "Group-based empirical calibration, no formal guarantees; 7 target dates.",
                "No flower identities, real lot/cost/1C stock data; no production promotion."]}
    (out/"metrics.json").write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False)+"\n")
    print("EVAL",chosen,result,boot,flush=True);print("DONE",sha(file),flush=True)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    for n in ("repo","source","output"):p.add_argument("--"+n,type=Path,required=True)
    a=p.parse_args()
    with threadpool_limits(limits=2):run(a.repo,a.source,a.output)
