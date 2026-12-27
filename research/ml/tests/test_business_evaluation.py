"""Small deterministic unit fixtures only test accounting identities, not ML or business evidence."""
import pandas as pd
import pytest
from ml.business_evaluation import compare

def test_requires_inventory_and_uncensored_real_contract():
    with pytest.raises(ValueError):compare(pd.DataFrame({"date":["2026-01-01"],"quantity":[5]}),[],shelf_life=3,pack=1)
    d=pd.DataFrame({"date":["2026-01-01","2026-01-02"],"forecast_origin":["2025-12-31","2026-01-01"],
                    "demand":[2,1],"uncensored":[True,False],"baseline_order_target":[3,4],"ml_order_target":[2,2],"unit_purchase":[1,1],"unit_sale":[2,2]})
    with pytest.raises(ValueError):compare(d,[],shelf_life=2,pack=1)
def test_accounting_identity_and_fefo_expiry():
    d=pd.DataFrame({"date":["2026-01-01","2026-01-02","2026-01-03"],"forecast_origin":["2025-12-31","2026-01-01","2026-01-02"],
                    "demand":[2,1,1],"uncensored":[True]*3,"baseline_order_target":[3,3,3],"ml_order_target":[2,2,2],"unit_purchase":[1]*3,"unit_sale":[2]*3})
    r=compare(d,[{"expiry":"2026-01-01","quantity":3}],shelf_life=2,pack=1)
    for k in ("baseline","ml"):
        x=r[k];assert 3+x["ordered"]==x["sold"]+x["written_off"]+x["ending_stock"]
        assert x["sold"]+x["shortage"]==r["observed_demand"]
