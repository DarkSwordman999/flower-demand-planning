"""Ledger contract checks only; tiny unit fixtures are not empirical business evidence."""
import pandas as pd
import pytest
from ml.local_data import validate,validate_lots
def test_reconcile_and_censored_targets():
    def row(day,open_,stockout,sold,opening):
        return dict(date=day,sku="test",location="fixture",unit="stems",is_open=open_,stockout=stockout,
            opening=opening,receipts=0,transfer_in=0,transfer_out=0,sold=sold,waste=1,adjustment=0,closing=opening-1-sold,unit_purchase=3,unit_sale=4,holiday=0,school_holiday=0)
    d=pd.DataFrame([row("2026-01-01",True,False,0,10),row("2026-01-02",True,True,4,9),row("2026-01-03",False,False,0,4)])
    meta={"synthetic":False,"source":"unit-contract-fixture","provenance_verified_by":"test","unit":"stems","as_of":"2026-01-03"}
    x,r=validate(d,meta)
    assert x.qty.iloc[0]==0 and x.qty.iloc[1:].isna().all()
    assert r["known_uncensored_targets"]==1 and r["stockout_rows"]==1
    d.loc[0,"closing"]=8
    with pytest.raises(ValueError):validate(d,meta)
    with pytest.raises(ValueError):validate_lots(pd.DataFrame([dict(lot_key="x",sku="test",location="fixture",received_at="2026-01-02",expiry="2026-01-01",quantity=2)]))


def test_daily_carry_and_lot_cutoff():
    meta={"synthetic":False,"source":"unit-contract-fixture","provenance_verified_by":"test","unit":"stems","as_of":"2026-01-04"}
    row=dict(date="2026-01-01",sku="001",location="01",unit="stems",is_open=True,stockout=False,
        opening=10,receipts=0,transfer_in=0,transfer_out=0,sold=2,waste=1,adjustment=0,closing=7,
        unit_purchase=3,unit_sale=4,holiday=0,school_holiday=0)
    next_row={**row,"date":"2026-01-02","opening":7,"closing":4}
    d=pd.DataFrame([row,next_row])
    x,r=validate(d,meta)
    assert r["gaps"]==0 and x.item.tolist()==["001","001"]
    broken=d.copy()
    broken.loc[1,["opening","closing"]]=[8,5]
    with pytest.raises(ValueError,match="opening/closing"):validate(broken,meta)
    broken.loc[1,"date"]="2026-01-03"
    x,r=validate(broken,meta)
    assert r["gaps"]==1 and len(x)==2
    for change in ({"sku":" "},{"location":None}):
        with pytest.raises(ValueError):validate(pd.DataFrame([{**row,**change}]),meta)
    with pytest.raises(ValueError):validate(pd.DataFrame([row]),{**meta,"as_of":None})
    with pytest.raises(ValueError):validate(d.iloc[:0],meta)
    lot=dict(lot_key="0001",sku="001",location="01",received_at="2026-01-02",expiry="2026-01-05",quantity=2)
    assert validate_lots(pd.DataFrame([lot]),as_of="2026-01-04")["observed_lots"]==1
    with pytest.raises(ValueError,match="Future lot"):validate_lots(pd.DataFrame([{**lot,"received_at":"2026-01-05"}]),as_of="2026-01-04")
    with pytest.raises(ValueError):validate_lots(pd.DataFrame([{**lot,"sku":None}]))
