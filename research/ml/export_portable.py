"""Offline export of tuned CatBoost point ensemble and four LightGBM quantile graphs."""
import argparse,tempfile
from pathlib import Path
import numpy as np
import pandas as pd
import joblib
import onnxmltools
from onnxmltools.convert.common.data_types import FloatTensorType
from .portable import Graph,register_portable,promote
from .tokyo_benchmark import load,build,metrics
from .predict_tokyo import read_history
from .predict_core import prediction
from .tune_tokyo import parts
from .lifecycle import load_json,atomic_json,reference,sha256

def export(a,path,data,root,active,previous,out):
    old,selected,_=load(data);fresh=read_history([data/"2026.csv"]);d=pd.concat([old,fresh],ignore_index=True)
    rows,features=build(d,selected);_,tr,cal,test=parts(rows)
    if features!=a["features"] or len(test)!=28274:raise ValueError("Unexpected feature schema or fresh test")
    x=test[features];qvalues=sorted(a["quantiles"]);graphs={}
    with tempfile.TemporaryDirectory() as tmp:
        tmp=Path(tmp)
        for n in a["ensemble_weights"]:
            f=f"point_{n}.onnx";a["models"][n].save_model(str(tmp/f),format="onnx")
            graphs["point_"+n]={"file":f,"output":"predictions"}
        for q in qvalues:
            f=f"quantile_{q}.onnx"
            g=onnxmltools.convert_lightgbm(a["quantiles"][q],initial_types=[("features",FloatTensorType([None,len(features)]))],target_opset=15,zipmap=False)
            (tmp/f).write_bytes(g.SerializeToString());graphs["quantile_"+str(q)]={"file":f,"output":g.graph.output[0].name}
        sessions={k:Graph((tmp/f["file"]).read_bytes(),f["output"],features) for k,f in graphs.items()}
        for name,weights,v in [("single_catboost_fallback",{"cat_d5":1.},previous),("tuned_ensemble",a["ensemble_weights"],active)]:
            if not set(weights)<=set(a["models"]):raise ValueError("Expected evaluated CatBoost comparator")
            original=prediction({**a,"ensemble_weights":weights},test)
            portable=sum(w*np.maximum(0,sessions["point_"+n].predict(x)) for n,w in weights.items())
            oq=np.sort(np.maximum(0,np.column_stack([a["quantiles"][q].predict(x) for q in qvalues])),axis=1)
            nq=np.sort(np.maximum(0,np.column_stack([sessions["quantile_"+str(q)].predict(x) for q in qvalues])),axis=1)
            oq=np.sort(np.maximum(0,oq+a["quantile_offsets"]),axis=1);nq=np.sort(np.maximum(0,nq+a["quantile_offsets"]),axis=1)
            parity={"n_forecast_rows":len(test),"n_unique_observed_series_dates":test[["series_id","target"]].drop_duplicates().shape[0],
              "max_abs_normalized_point":float(abs(original-portable).max()),"max_abs_normalized_quantile":float(abs(oq-nq).max()),
              "max_abs_point_stems":float((abs(original-portable)*test.scale.to_numpy()).max()),
              "original_metrics":metrics(test,original),"onnx_metrics":metrics(test,portable),
              "original_coverage":{str(q):float(np.mean(test.y.to_numpy()<=oq[:,i])) for i,q in enumerate(qvalues)},
              "onnx_coverage":{str(q):float(np.mean(test.y.to_numpy()<=nq[:,i])) for i,q in enumerate(qvalues)}}
            if parity["max_abs_normalized_point"]>1e-4 or parity["max_abs_normalized_quantile"]>1e-4 or abs(parity["original_metrics"]["wape"]-parity["onnx_metrics"]["wape"])>1e-5:
                raise ValueError(f"Parity gate failed {parity}")
            chosen={k:f for k,f in graphs.items() if k.startswith("quantile_") or k.removeprefix("point_") in weights}
            m=load_json(path.with_name("metadata.json"))
            calpoint=prediction({**a,"ensemble_weights":weights},cal)
            m={**m,"source_model_sha256":sha256(path),"metrics":parity["onnx_metrics"],"selection":name,"parity":parity,
               "files":{f["file"]:{} for f in chosen.values()},
               "spec":{"graphs":chosen,"weights":weights,"quantiles":[str(q) for q in qvalues],"offsets":a["quantile_offsets"],
                       "series":a["selected"].to_dict("records"),"reference":a["reference"],
                       "point_reference":reference(pd.DataFrame({"normalized_point":calpoint}))}}
            register_portable(root,v,tmp,m);out.mkdir(parents=True,exist_ok=True);atomic_json(out/(v+".json"),parity)
            print(v,parity,flush=True)
    promote(root,previous,research=True);promote(root,active,research=True)
def main():
    p=argparse.ArgumentParser(description=__doc__)
    for x in ("artifact","data","root","output"):p.add_argument("--"+x,type=Path,required=True)
    p.add_argument("--version",default="tokyo-onnx-v1");p.add_argument("--previous-version",default="tokyo-cat5-onnx-v1")
    a=p.parse_args();export(joblib.load(a.artifact),a.artifact,a.data,a.root,a.version,a.previous_version,a.output)
if __name__=="__main__":main()
