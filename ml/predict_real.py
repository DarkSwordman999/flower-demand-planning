"""Generate direct real-series forecasts from a trained benchmark artifact."""
import argparse
from pathlib import Path
import numpy as np
import pandas as pd
import joblib
from .forecast_benchmark import GROUP,FEATURES,prepare,rows,quantiles

def make_future(history,calendar,horizon=14):
    if not 1<=horizon<=14:raise ValueError("horizon must lie in 1..14")
    h=prepare(history)
    cal=calendar.copy();cal["date"]=pd.to_datetime(cal.date).dt.normalize()
    if not {"date","holiday","school_holiday"}<=set(cal.columns):raise ValueError("Known calendar flags are required")
    if cal.date.duplicated().any():raise ValueError("Duplicate future calendar date")
    cal=cal.set_index("date")
    parts=[]
    ends=h.groupby(GROUP).date.max()
    for (item,store),g in h.groupby(GROUP):
        end=ends.loc[(item,store)]
        if g.loc[g.date==end,"qty"].isna().any():raise ValueError(f"No observed sales at origin: {item}/{store}")
        future=pd.date_range(end+pd.Timedelta(days=1),periods=horizon)
        if not future.isin(cal.index).all():raise ValueError("Calendar does not cover every forecast date")
        q=pd.DataFrame({"date":future,"item":item,"store":store,"qty":np.nan,"temp":np.nan})
        q["holiday"]=cal.loc[future,"holiday"].to_numpy()
        q["school_holiday"]=cal.loc[future,"school_holiday"].to_numpy()
        parts.append(q)
    f=rows(pd.concat([h,*parts],ignore_index=True),hmax=horizon,stride=1,future_only=True)
    f=f[f.origin==pd.Series([ends.loc[(a,b)] for a,b in zip(f.item,f.store)],index=f.index)]
    if not f.groupby(GROUP).size().eq(horizon).all() or len(f)!=len(ends)*horizon:
        raise ValueError("Some series lack sufficient observed trailing history")
    return f.reset_index(drop=True)

def forecast(bundle,history,calendar,model="champion",horizon=14):
    f=make_future(history,calendar,horizon)
    if model=="champion":
        model=bundle["__metadata__"]["selected_on_validation_wape"]
    if model=="ensemble":
        b=bundle[model]
        pred=np.column_stack([np.maximum(0,bundle[n]["estimator"].predict(f[FEATURES])) for n in b["names"]])@b["weights"]
        qs=quantiles(pred,b["offsets"])
    elif model=="lightgbm_native_quantiles":
        b=bundle[model]
        pred=np.column_stack([np.maximum(0,b[q].predict(f[FEATURES])) for q in ["p50","p80","p95"]])
        qs=np.maximum.accumulate(np.maximum(0,pred+b["offsets"]),axis=1)
    elif model in bundle and "estimator" in bundle[model]:
        b=bundle[model];pred=np.maximum(0,b["estimator"].predict(f[FEATURES]));qs=quantiles(pred,b["offsets"])
    else:raise ValueError(f"Model {model} is a statistical comparator, not a stored ML candidate")
    out=f[GROUP+["origin","date","horizon"]].copy()
    out[["p50","p80","p95"]]=qs;out["model"]=model
    return out.sort_values(GROUP+["date"]).reset_index(drop=True)

def main():
    p=argparse.ArgumentParser()
    for key in ["bundle","history","calendar","output"]:p.add_argument("--"+key,type=Path,required=True)
    p.add_argument("--model",default="champion");p.add_argument("--horizon",type=int,default=14)
    a=p.parse_args()
    forecast(joblib.load(a.bundle),pd.read_csv(a.history),pd.read_csv(a.calendar),a.model,a.horizon).to_csv(a.output,index=False)
if __name__=="__main__":main()
