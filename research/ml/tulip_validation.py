"""Small honest domain check on physically counted tulip retail sales (no imputation of gaps)."""
import argparse,json
from pathlib import Path
import numpy as np
import pandas as pd
from statsmodels.tsa.holtwinters import ExponentialSmoothing
from .real_data import horticulture_tulips
from .forecast_benchmark import croston,point_metrics
def run(path):
    d=horticulture_tulips(path).sort_values("date")
    gaps=d[d.qty.isna()]
    end=gaps.date.min() if len(gaps) else d.date.max()+pd.Timedelta(days=1)
    contiguous=d[d.date<end]
    if len(contiguous)<35:raise ValueError("Less than 35 observed contiguous days")
    a,t=contiguous.iloc[:-14],contiguous.iloc[-14:]
    y=a.qty.to_numpy(); # identical frozen 14-day forecast at one origin
    preds={"seasonal_naive":np.resize(y[-7:],14),"mean7":np.repeat(y[-7:].mean(),14),
           "croston":np.repeat(croston(y),14),
           "ets":np.maximum(0,ExponentialSmoothing(y,trend=None,seasonal="add",seasonal_periods=7,initialization_method="estimated").fit(use_brute=False).forecast(14))}
    return {"source_days":len(d),"observed_days":int(d.qty.notna().sum()),"missing_days":len(gaps),
            "train_days":len(a),"test_days":len(t),"train_start":str(a.date.min().date()),"train_end":str(a.date.max().date()),
            "test_start":str(t.date.min().date()),"test_end":str(t.date.max().date()),
            "actual_units":float(t.qty.sum()),"models":{k:point_metrics(t.qty,p) for k,p in preds.items()},
            "limitation":"One series, one season, one frozen 14-day test; no reliable model selection or ML training claim."}
def main():
    p=argparse.ArgumentParser();p.add_argument("--input",type=Path,required=True);p.add_argument("--output",type=Path,required=True)
    a=p.parse_args();a.output.parent.mkdir(exist_ok=True,parents=True);r=run(a.input);a.output.write_text(json.dumps(r,indent=2,ensure_ascii=False),encoding="utf-8");print(json.dumps(r,indent=2,ensure_ascii=False))
if __name__=="__main__":main()
