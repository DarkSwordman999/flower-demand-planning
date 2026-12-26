"""Small rolling FEFO simulation on held-out days, comparing ML and seasonal policy."""
import argparse,json
from collections import deque
from pathlib import Path
import numpy as np
import pandas as pd
import joblib
from .baseline_forecast import make_sales
from .demand_model import rows,split,newsvendor

def simulate(demand, quantiles, *, initial=0, shelf_life=5, pack=5, price=150, cost=70, salvage=.1, daily_budget=50000):
    """Orders arrive before next day's sale. The first day begins with identical initial stock."""
    lots=deque()
    if initial: lots.append((shelf_life-1,float(initial)))
    incoming=0
    stats={"ordered":0.,"sold":0.,"shortage":0.,"written_off":0.,"ending_stock":0.,"sales_value":0.,"purchase_cost":0.}
    for day,actual in enumerate(demand):
        while lots and lots[0][0]<day:
            stats["written_off"]+=lots.popleft()[1]
        if incoming:
            lots.append((day+shelf_life-1,incoming))
        need=float(actual)
        while need>0 and lots:
            expiry,available=lots.popleft()
            take=min(need,available)
            stats["sold"]+=take
            need-=take
            if available>take: lots.appendleft((expiry,available-take))
        stats["shortage"]+=need
        incoming=0
        if day+1<len(demand):
            # Forecast for next day was made after this day's observed sales.
            stock=sum(q for expiry,q in lots if expiry>=day+1)
            q=newsvendor(quantiles[day+1],price=price,cost=cost,salvage=salvage,stock=stock,pack=pack,budget=daily_budget)
            incoming=q["quantity"]
            stats["ordered"]+=incoming
    stats["ending_stock"]=sum(q for _,q in lots)
    stats["sales_value"]=stats["sold"]*price
    stats["purchase_cost"]=stats["ordered"]*cost
    return stats

def compare(model,df,*,days=84,item=None,store=None):
    a,b,c=split(rows(df,stride=3))
    # Reconstruct every 1-day origin, but only use targets after the held-out boundary.
    test=rows(df,horizon=1,stride=1)
    test=test[test.origin>=c.origin.min()].sort_values("date")
    item=item or str(test.item.iloc[0]); store=store or str(test.store.iloc[0])
    t=test[(test.item==item)&(test.store==store)].tail(days).copy()
    if len(t)<2 or t.stockout.any(): raise ValueError("Replay requires a contiguous observed uncensored test series")
    residual=b[(b.horizon==1)&(~b.stockout)]
    errors=residual.actual-residual.seasonal_naive
    pred=model.predict(t)
    base=pd.DataFrame({f"p{int(q*100)}":np.maximum(0,t.seasonal_naive+np.quantile(errors,q)) for q in (.5,.8,.95)})
    y=t.actual.to_numpy()
    return {"item":item,"store":store,"start":str(t.date.min().date()),"end":str(t.date.max().date()),"days":len(t),
            "demand":float(y.sum()),"ml":simulate(y,pred.to_dict("records")),
            "seasonal":simulate(y,base.to_dict("records")),"note":"Single held-out series; observed sales proxy demand; simplified one-day delivery; no supplier schedule or shared budget."}

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--model",type=Path,required=True)
    s=ap.add_mutually_exclusive_group(required=True); s.add_argument("--demo",action="store_true"); s.add_argument("--csv",type=Path)
    ap.add_argument("--output",type=Path,required=True)
    ap.add_argument("--item");ap.add_argument("--store");ap.add_argument("--days",type=int,default=84)
    a=ap.parse_args()
    d=make_sales() if a.demo else pd.read_csv(a.csv)
    report=compare(joblib.load(a.model),d,days=a.days,item=a.item,store=a.store)
    a.output.write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf-8")
    print(json.dumps(report,indent=2,ensure_ascii=False))
if __name__=="__main__":
    main()
