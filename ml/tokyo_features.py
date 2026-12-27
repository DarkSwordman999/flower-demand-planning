"""Inference-only deterministic feature builder; no training libraries."""
import numpy as np
import pandas as pd
HORIZONS=range(1,15)

def build_origin(d,selected,origin):
    """Fast inference-only feature builder; identical contract to build(..., only_origin=origin).

    It computes each history summary only as of origin and emits exactly one row per horizon.
    No future quantities are read, no dense date-by-horizon matrix is constructed.
    """
    origin=pd.Timestamp(origin).normalize()
    d=d[d.date<=origin]
    if d.empty or origin<d.date.min()+pd.Timedelta(days=56):raise ValueError("Insufficient history at origin")
    dates=pd.date_range(d.date.min(),origin);rows=[];features=None
    for series in selected.itertuples(index=False):
        hist=d[(d.market==series.market)&(d["product"]==series.product)].set_index("date").quantity.reindex(dates)/series.mean
        past={}
        for k in (0,1,2,3,7,14,21,28,56,364):
            past[f"lag{k}"]=float(hist.get(origin-pd.Timedelta(days=k),np.nan))
        for k in (7,14,28,56):
            vals=hist.iloc[-k:]
            past[f"mean{k}"]=float(vals.mean())
            past[f"std{k}"]=float(vals.std())
            past[f"count{k}"]=float(vals.count())
        observed=hist.dropna()
        past["last"]=float(observed.iloc[-1]) if len(observed) else np.nan
        for h in HORIZONS:
            x=past.copy();target=origin+pd.Timedelta(days=h)
            x.update(horizon=h,target_dow=target.dayofweek,month=target.month,
                     year_sin=np.sin(2*np.pi*target.dayofyear/365.25),year_cos=np.cos(2*np.pi*target.dayofyear/365.25))
            seasonal=np.nan
            for k in range(7,36,7):
                if k>=h:
                    candidate=hist.get(target-pd.Timedelta(days=k),np.nan)
                    if pd.notna(candidate):
                        seasonal=float(candidate);break
            if pd.isna(seasonal):seasonal=past["mean28"]
            if pd.isna(seasonal):seasonal=past["last"]
            if pd.isna(seasonal):continue
            x["seasonal"]=seasonal
            x["annual"]=float(hist.get(target-pd.Timedelta(days=364),np.nan))
            for j in selected.series_id:x[f"series_{j}"]=float(j==series.series_id)
            if features is None:features=list(x)
            x.update(origin=origin,target=target,y=np.nan,scale=series.mean,series_id=series.series_id)
            rows.append(x)
    return pd.DataFrame(rows),features
