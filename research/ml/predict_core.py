"""Inference and conditional cost proxy without training dependencies."""
import numpy as np

def prediction(artifact,x):
    preds={}
    for name in artifact["ensemble_weights"]:
        preds[name]=x[name].fillna(x.seasonal).to_numpy() if name in ("seasonal","mean28") else np.maximum(0,artifact["models"][name].predict(x[artifact["features"]]))
    return sum(artifact["ensemble_weights"][name]*p for name,p in preds.items())
def cost_proxy(y,p,c_short=4.,c_over=1.):
    """Illustrative one-day normalized imbalance penalty; no inventory or realized savings."""
    y=np.asarray(y,float);p=np.asarray(p,float)
    return {"under_stems":float(np.maximum(y-p,0).sum()),"over_stems":float(np.maximum(p-y,0).sum()),
            "cost_units":float((c_short*np.maximum(y-p,0)+c_over*np.maximum(p-y,0)).sum()),
            "assumed_shortage_unit_penalty":c_short,"assumed_overage_unit_penalty":c_over}
