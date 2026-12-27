"""FEFO policy replay on real contiguous uncensored demand and initial lots.
No inferred stocks, invented actual sales or measured savings. Conditional counterfactual only.
"""
import argparse,json,math
from pathlib import Path
import numpy as np
import pandas as pd
from .lifecycle import atomic_json

def validate(data,lots):
    required={"date","demand","uncensored","baseline_order_target","ml_order_target","forecast_origin","unit_purchase","unit_sale"}
    if not required<=set(data):raise ValueError("Required real daily observations and both pre-issued order targets missing")
    if len(data)<2:raise ValueError("Need at least two observed days")
    d=data.copy();d.date=pd.to_datetime(d.date).dt.normalize();d.forecast_origin=pd.to_datetime(d.forecast_origin).dt.normalize()
    d=d.sort_values("date").reset_index(drop=True)
    if d.date.isna().any() or d.forecast_origin.isna().any() or d.date.duplicated().any() or not d.date.diff().dropna().eq(pd.Timedelta(days=1)).all():raise ValueError("Contiguous unique actual days required")
    if not (d.forecast_origin==d.date-pd.Timedelta(days=1)).all():raise ValueError("Orders must be generated before each target day")
    if not d.uncensored.map(lambda v: v is True or v==1).all():raise ValueError("Unobserved or censored demand cannot be evaluated")
    numeric=["demand","baseline_order_target","ml_order_target","unit_purchase","unit_sale"]
    a=d[numeric].to_numpy(float)
    if not np.isfinite(a).all() or (a<0).any():raise ValueError("Invalid quantities/prices")
    batch=[]
    for lot in lots:
        expiry=pd.Timestamp(lot["expiry"]).normalize();qty=float(lot["quantity"])
        if not math.isfinite(qty) or qty<0 or pd.isna(expiry):raise ValueError("Invalid observed initial lot")
        batch.append([expiry,qty])
    return d,batch

def replay(d,initial,column,*,shelf_life,pack):
    if not isinstance(shelf_life,int) or shelf_life<1 or not isinstance(pack,int) or pack<1:raise ValueError("Require actual supplier pack and shelf life")
    lots=[x.copy() for x in initial]
    totals=dict(ordered=0.,sold=0.,shortage=0.,written_off=0.,sales_value=0.,purchase_cost=0.,ending_stock=0.)
    # Each day's target issued on prior day; stock at start is FEFO usable inventory.
    # One-day lead time is fixed for this replay; not actual multi-supplier optimization.
    for row in d.itertuples(index=False):
        day=row.date
        totals["written_off"]+=sum(q for exp,q in lots if exp<day)
        lots=[(exp,q) for exp,q in lots if exp>=day]
        target=float(getattr(row,column));on_hand=sum(q for _,q in lots)
        quantity=math.ceil(max(0,target-on_hand)/pack)*pack
        if quantity:lots.append((day+pd.Timedelta(days=shelf_life-1),quantity))
        totals["ordered"]+=quantity;totals["purchase_cost"]+=quantity*row.unit_purchase
        need=float(row.demand);remain=[]
        for exp,q in sorted(lots,key=lambda x:x[0]):
            take=min(need,q);need-=take;q-=take
            totals["sold"]+=take;totals["sales_value"]+=take*row.unit_sale
            if q>0:remain.append((exp,q))
        lots=remain;totals["shortage"]+=need
    totals["ending_stock"]=sum(q for _,q in lots)
    totals["sales_minus_purchases"]=totals["sales_value"]-totals["purchase_cost"]
    totals["fill_rate"]=totals["sold"]/d.demand.sum() if d.demand.sum()>0 else None
    return totals

def compare(data,lots,*,shelf_life,pack):
    d,b=validate(data,lots)
    return {"start":str(d.date.min().date()),"end":str(d.date.max().date()),"days":len(d),
            "observed_demand":float(d.demand.sum()),"shelf_life":shelf_life,"pack":pack,"lead_time_days":1,
            "baseline":replay(d,b,"baseline_order_target",shelf_life=shelf_life,pack=pack),
            "ml":replay(d,b,"ml_order_target",shelf_life=shelf_life,pack=pack),
            "note":"Conditional replay, same observed initial lots and uncensored demand; one-day delivery; no counterfactual claim or ending stock valuation"}
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--csv",type=Path,required=True);p.add_argument("--initial-lots",type=Path,required=True)
    p.add_argument("--shelf-life",type=int,required=True);p.add_argument("--pack",type=int,required=True);p.add_argument("--output",type=Path,required=True)
    a=p.parse_args();atomic_json(a.output,compare(pd.read_csv(a.csv),json.loads(a.initial_lots.read_text(encoding="utf-8")),shelf_life=a.shelf_life,pack=a.pack))
if __name__=="__main__":main()
