"""Ledger contract checks only; tiny unit fixtures are not empirical business evidence."""
import pandas as pd
import pytest
from ml.local_data import validate,validate_lots
def test_reconcile_and_censored_targets():
    def row(day,open_,stockout,sold):
        return dict(date=day,sku="test",location="fixture",unit="stems",is_open=open_,stockout=stockout,
            opening=10,receipts=0,transfer_in=0,transfer_out=0,sold=sold,waste=1,adjustment=0,closing=9-sold,unit_purchase=3,unit_sale=4,holiday=0,school_holiday=0)
    d=pd.DataFrame([row("2026-01-01",True,False,0),row("2026-01-02",True,True,4),row("2026-01-03",False,False,0)])
    meta={"synthetic":False,"source":"unit-contract-fixture","provenance_verified_by":"test","unit":"stems","as_of":"2026-01-03"}
    x,r=validate(d,meta)
    assert x.qty.iloc[0]==0 and x.qty.iloc[1:].isna().all()
    assert r["known_uncensored_targets"]==1 and r["stockout_rows"]==1
    d.loc[0,"closing"]=8
    with pytest.raises(ValueError):validate(d,meta)
    with pytest.raises(ValueError):validate_lots(pd.DataFrame([dict(lot_key="x",sku="test",location="fixture",received_at="2026-01-02",expiry="2026-01-01",quantity=2)]))
