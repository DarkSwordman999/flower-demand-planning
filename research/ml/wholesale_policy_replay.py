"""Conditional FEFO policy comparison on actual reported Tokyo wholesale quantities.

No retail demand, inventory, supplier terms or prices are observed. Scenario assumptions
are explicit; absent dates are unscored rather than filled with invented observations.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

TRAIN_END=pd.Timestamp("2025-10-01")
CAL_END=pd.Timestamp("2026-04-01")
TEST_END=pd.Timestamp("2026-12-01")
FEATURES=["lag1","lag7","lag14","lag28","mean7","mean14","mean28","std28","dow","month","series_id"]


def load(directory):
    frames=[];sources=[]
    for year in (2023,2024,2025,2026):
        path=directory/f"{year}.csv"
        d=pd.read_csv(path,encoding="utf-8-sig")
        sources.append({"year":year,"sha256":hashlib.sha256(path.read_bytes()).hexdigest(),"rows":len(d)})
        frames.append(d)
    raw=pd.concat(frames,ignore_index=True)
    data=raw.loc[raw["種別"].eq("切花")&raw["単位"].eq("本")&raw["販売方法"].eq("相対"),
        ["日付","花き市場ID","品名","卸売数量"]].rename(columns={"日付":"date","花き市場ID":"market","品名":"product","卸売数量":"quantity"}).dropna(subset=["quantity"])
    data.date=pd.to_datetime(data.date)
    if data.duplicated(["date","market","product"]).any() or (data.quantity<=0).any():
        raise ValueError("Invalid reported series")
    # Select the same stable top-five product rule per market from the first fiscal year only.
    a=data[data.date<pd.Timestamp("2024-04-01")]
    stats=a.groupby(["market","product"]).quantity.agg(["count","mean"]).reset_index()
    stats["coverage"]=stats["count"]/stats.market.map(a.groupby("market").date.nunique())
    selected=stats[(stats.coverage>=.8)&~stats["product"].str.startswith("その他")].sort_values(
        ["market","mean","product"],ascending=[True,False,True]).groupby("market").head(5).reset_index(drop=True)
    selected["series_id"]=np.arange(len(selected))
    dates=pd.date_range(data.date.min(),min(data.date.max(),TEST_END-pd.Timedelta(days=1)))
    blocks=[]
    for s in selected.itertuples(index=False):
        hist=data[(data.market==s.market)&(data["product"]==s.product)].set_index("date").quantity.reindex(dates)/s.mean
        f=pd.DataFrame(index=dates)
        for k in (1,7,14,28): f[f"lag{k}"]=hist.shift(k)
        past=hist.shift(1)
        for k in (7,14,28): f[f"mean{k}"]=past.rolling(k,min_periods=1).mean()
        f["std28"]=past.rolling(28,min_periods=2).std()
        f["dow"]=dates.dayofweek;f["month"]=dates.month;f["series_id"]=s.series_id
        f["date"]=dates;f["quantity"]=hist*s.mean;f["scale"]=s.mean
        # All rolling features end before the scored day; missing observations remain NaN.
        blocks.append(f[f.quantity.notna()&f.mean28.notna()&(f.date>=dates[0]+pd.Timedelta(days=56))])
    return pd.concat(blocks,ignore_index=True),sources


def forecast_metrics(y,p):
    y=np.asarray(y);p=np.asarray(p);err=p-y
    return {"mae":float(np.abs(err).mean()),"rmse":float(np.sqrt(np.mean(err*err))),
            "wape":float(np.abs(err).sum()/y.sum()),"smape":float(np.mean(2*np.abs(err)/(np.abs(y)+np.abs(p))))}


def replay(frame,target,shelf_life,pack,holding_cost=.02,shortage_cost=4.,waste_cost=1.):
    lots=[]
    totals={"ordered":0.,"sold":0.,"shortage":0.,"expired":0.,"ending_stock":0.,"stock_days":0.,"shortage_days":0,"days":len(frame)}
    previous=None
    for row,wanted in zip(frame.itertuples(index=False),target):
        if previous is not None:
            totals["stock_days"]+=sum(q*max(0,min((row.date-previous).days,(expiry-previous).days+1)) for expiry,q in lots)
        totals["expired"]+=sum(q for exp,q in lots if exp<row.date)
        lots=[(exp,q) for exp,q in lots if exp>=row.date]
        qty=math.ceil(max(0,float(wanted)-sum(q for _,q in lots))/pack)*pack
        if qty: lots.append((row.date+pd.Timedelta(days=shelf_life-1),qty))
        totals["ordered"]+=qty
        remaining=float(row.quantity);next_lots=[]
        for exp,q in sorted(lots):
            taken=min(q,remaining);remaining-=taken;q-=taken
            totals["sold"]+=taken
            if q>0:next_lots.append((exp,q))
        totals["shortage"]+=remaining;totals["shortage_days"]+=int(remaining>1e-8)
        lots=next_lots;previous=row.date
    totals["ending_stock"]=sum(q for _,q in lots)
    if not math.isclose(totals["ordered"],totals["sold"]+totals["expired"]+totals["ending_stock"],rel_tol=1e-9,abs_tol=1e-6):
        raise AssertionError("Inventory mass balance failed")
    totals["fill_rate"]=totals["sold"]/(totals["sold"]+totals["shortage"])
    totals["conditional_cost"]=shortage_cost*totals["shortage"]+waste_cost*totals["expired"]+holding_cost*totals["stock_days"]
    return totals


def run(directory):
    frames,sources=load(directory)
    train=frames[frames.date<TRAIN_END].copy()
    calibration=frames[(frames.date>=TRAIN_END)&(frames.date<CAL_END)].copy()
    test=frames[(frames.date>=CAL_END)&(frames.date<TEST_END)].copy().sort_values(["series_id","date"])
    model=HistGradientBoostingRegressor(max_iter=150,max_leaf_nodes=31,l2_regularization=.5,random_state=42)
    model.fit(train[FEATURES],train.quantity/train.scale)
    static=train.groupby("series_id").quantity.mean()
    strategies=["fixed_target","moving_average","gradient_boosting"]
    def predictions(d):
        d=d.copy()
        d["fixed_target"]=d.series_id.map(static)
        d["moving_average"]=d.mean28*d.scale
        d["gradient_boosting"]=np.maximum(0,model.predict(d[FEATURES]))*d.scale
        return d
    calibration=predictions(calibration);test=predictions(test)
    # Forecast error volatility estimated on calibration only, independent of test.
    z=NormalDist().inv_cdf(.9)
    errors={s:(calibration.quantity-calibration[s]).groupby(calibration.series_id).std() for s in strategies}
    report={"sources":sources,"observed_test_rows":len(test),"series":int(test.series_id.nunique()),
        "horizon":"next calendar day; evaluated only on reported market/product days",
        "forecast_metrics":{s:forecast_metrics(test.quantity,test[s]) for s in strategies},"scenario_results":{},
        "limitations":"Observed negotiated wholesale sales, not uncensored retail demand. Each series starts with an empty scenario inventory, same across policies. Pack=100 stems, shelf life 3 and 7 calendar days, one-day delivery; no sales or replenishment simulated on absent observation days. Costs in hypothetical units only (shortage 4, expired 1, holding .02 per stem-day); urgent demand proxy is shortage days, not actual emergency orders. No claim of realized savings."}
    for life in (3,7):
        report["scenario_results"][str(life)]={}
        for s in strategies:
            out=[]
            for key,group in test.groupby("series_id"):
                desired=group[s].to_numpy()+z*float(errors[s].loc[key])*math.sqrt(1)
                out.append(replay(group,desired,life,100))
            sums={k:sum(r[k] for r in out) for k in ("ordered","sold","shortage","expired","ending_stock","stock_days","shortage_days","days","conditional_cost")}
            sums["fill_rate"]=sums["sold"]/(sums["sold"]+sums["shortage"])
            report["scenario_results"][str(life)][s]=sums
    return report


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--data",type=Path,required=True);p.add_argument("--output",type=Path,required=True)
    a=p.parse_args();report=run(a.data);a.output.write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
    print("test rows",report["observed_test_rows"],"forecast",report["forecast_metrics"])
