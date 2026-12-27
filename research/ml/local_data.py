"""Validate explicitly authorised real retail ledger, preserve censored/closed targets."""
import argparse,json
from pathlib import Path
import numpy as np
import pandas as pd
from .lifecycle import atomic_json,sha256
REQUIRED=["date","sku","location","unit","is_open","stockout","opening","receipts","transfer_in","transfer_out","sold","waste","adjustment","closing","unit_purchase","unit_sale","holiday","school_holiday"]
def validate(d,meta):
    if meta.get("synthetic") is not False or not meta.get("source") or not meta.get("provenance_verified_by"):
        raise ValueError("Authorised real retail provenance required")
    if d.empty or len(d.columns)!=len(REQUIRED) or set(d.columns)!=set(REQUIRED):raise ValueError("Nonempty exact anonymised contract only")
    d=d.copy();d.date=pd.to_datetime(d.date,errors="raise").dt.normalize()
    for key in ("sku","location"):
        d[key]=d[key].astype("string")
        if d[key].isna().any() or d[key].str.strip().ne(d[key]).any() or d[key].str.len().eq(0).any():raise ValueError("Nonblank stable SKU/location keys required")
    if d.date.isna().any() or d.duplicated(["date","sku","location"]).any() or d[["sku","location"]].isna().any().any():raise ValueError("Unique dated item/location required")
    if not d.unit.eq("stems").all() or meta.get("unit")!="stems":raise ValueError("Convert explicitly to stems before ingestion")
    cutoff=pd.Timestamp(meta.get("as_of"))
    if pd.isna(cutoff):raise ValueError("Valid as_of date required")
    cutoff=cutoff.normalize()
    if d.date.max()>cutoff:raise ValueError("Future actuals not allowed")
    for k in ("is_open","stockout","holiday","school_holiday"):
        if not d[k].isin([0,1,True,False]).all():raise ValueError("Explicit boolean flags required")
        d[k]=d[k].astype(bool)
    for k in ("opening","receipts","transfer_in","transfer_out","sold","waste","adjustment","closing","unit_purchase","unit_sale"):
        d[k]=pd.to_numeric(d[k],errors="raise")
        if not np.isfinite(d[k]).all() or (k!="adjustment" and (d[k]<0).any()):raise ValueError("Missing or invalid observed accounting field")
    expected=d.opening+d.receipts+d.transfer_in-d.transfer_out-d.sold-d.waste+d.adjustment
    if not np.allclose(expected,d.closing,atol=1e-6,rtol=0):raise ValueError("Stock reconciliation failed")
    if ((~d.is_open)&(d.sold>0)).any():raise ValueError("Closed-day sales conflict; verify source")
    d=d.sort_values(["sku","location","date"])
    group=d.groupby(["sku","location"])
    deltas=group.date.diff()
    consecutive=deltas.eq(pd.Timedelta(days=1))
    if not np.allclose(d.loc[consecutive,"opening"],group.closing.shift().loc[consecutive],atol=1e-6,rtol=0):
        raise ValueError("Consecutive-day opening/closing stock mismatch; check unrecorded movement")
    gap_pairs=int((deltas.notna()&~consecutive).sum())
    # An observed zero on an open day with available stock is allowed; closed and stockout are not zero demand.
    known=d.is_open&~d.stockout
    x=pd.DataFrame({"date":d.date,"item":d.sku,"store":d.location,"qty":d.sold.where(known,np.nan),
                    "actual_sales":d.sold,"stockout":d.stockout,"is_open":d.is_open,
                    "holiday":d.holiday.astype(int),"school_holiday":d.school_holiday.astype(int)})
    summary={"rows":len(d),"series":d.groupby(["sku","location"]).ngroups,"known_uncensored_targets":int(known.sum()),
             "closed_rows":int((~d.is_open).sum()),"stockout_rows":int((d.is_open&d.stockout).sum()),"gaps":gap_pairs,
             "observed_sold":float(d.sold.sum()),"observed_waste":float(d.waste.sum()),
             "note":"Reconciled actual movement data; no artificial filling, no causal estimate of lost demand. FEFO still requires real initial lots and actual expiries."}
    return x,summary
def validate_lots(lots,*,as_of=None):
    fields={"lot_key","sku","location","received_at","expiry","quantity"}
    if lots.empty or len(lots.columns)!=len(fields) or set(lots.columns)!=fields:raise ValueError("Nonempty exact anonymous lot contract required")
    keys=lots[["lot_key","sku","location"]].astype("string")
    if keys.isna().any().any() or any(keys[k].str.strip().ne(keys[k]).any() or keys[k].str.len().eq(0).any() for k in keys) or keys.lot_key.duplicated().any():raise ValueError("Unique nonblank lot and SKU/location keys required")
    dates=pd.to_datetime(lots.received_at,errors="raise");expiry=pd.to_datetime(lots.expiry,errors="raise")
    q=pd.to_numeric(lots.quantity,errors="raise")
    if as_of is not None:
        cutoff=pd.Timestamp(as_of)
        if pd.isna(cutoff) or (dates.dt.normalize()>cutoff.normalize()).any():raise ValueError("Future lot receipt not allowed")
    if dates.isna().any() or expiry.isna().any() or (expiry<dates).any() or not np.isfinite(q).all() or (q<0).any():raise ValueError("Invalid actual lot history")
    return {"observed_lots":len(lots),"observed_quantity":float(q.sum())}
def main():
    p=argparse.ArgumentParser(description=__doc__)
    for n in ("csv","metadata","output"):p.add_argument("--"+n,type=Path,required=True)
    p.add_argument("--lots",type=Path);a=p.parse_args()
    meta=json.loads(a.metadata.read_text(encoding="utf-8"))
    x,r=validate(pd.read_csv(a.csv,dtype={"sku":"string","location":"string"}),meta)
    r["data_sha256"]=sha256(a.csv)
    if a.lots:r.update(validate_lots(pd.read_csv(a.lots,dtype={"lot_key":"string","sku":"string","location":"string"}),as_of=meta["as_of"]))
    else:r["lot_data_missing"]=True
    a.output.mkdir(parents=True,exist_ok=False);x.to_csv(a.output/"observed-series.csv",index=False)
    atomic_json(a.output/"report.json",r);print(json.dumps(r,ensure_ascii=False,indent=2))
if __name__=="__main__":main()
