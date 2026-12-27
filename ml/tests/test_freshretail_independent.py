import numpy as np
import pandas as pd
from ml.freshretail_independent import offsets,apply_offsets,quantile_metrics
def test_group_offsets_and_sparse_fallback():
    # Deterministic contract fixture, not used in research training.
    d=pd.DataFrame({"y":np.arange(12,dtype=float),"horizon":[1]*6+[7]*6,"stockout_mean28":[0]*12,"scale":[1.]*12})
    p=np.tile([1.,2.,3.],(12,1))
    o=offsets(d,p,"horizon_stockout",minimum=10)
    assert all(not x["groups"] for x in o.values())
    q=apply_offsets(d,p,"horizon_stockout",o)
    assert (q[:,0]<=q[:,1]).all() and (q[:,1]<=q[:,2]).all()
    assert quantile_metrics(d,q)["0.95"]["coverage"]>=.95
