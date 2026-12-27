"""Small deterministic contract fixture; never used to fit or report a model."""
import numpy as np
import pandas as pd
from ml.freshretail_benchmark import build

def test_stockout_is_not_zero_target_and_features_do_not_read_future():
    dates=pd.date_range("2025-01-01","2025-06-15")
    d=pd.DataFrame({"city_id":1,"store_id":1,"product_id":1,"dt":dates,"sale_amount":2.,
        "stock_hour6_22_cnt":0,"discount":1.,"official_eval":False})
    target=pd.Timestamp("2025-06-03");origin=target-pd.Timedelta(days=1)
    d.loc[d.dt==target,"stock_hour6_22_cnt"]=8
    first,cols,_=build(d)
    row=first[(first.origin==origin)&(first.horizon==1)].iloc[0]
    assert not row.target_known and row.y>0
    d.loc[d.dt==target,"sale_amount"]=100.
    second,cols2,_=build(d)
    other=second[(second.origin==origin)&(second.horizon==1)].iloc[0]
    assert cols==cols2 and row.y!=other.y
    np.testing.assert_allclose(row[cols].to_numpy(dtype=float),other[cols].to_numpy(dtype=float),equal_nan=True)
