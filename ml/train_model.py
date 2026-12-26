"""python -m ml.train_model --demo --output artifacts/forecast"""
import argparse,json
from pathlib import Path
import joblib
import pandas as pd
from .baseline_forecast import make_sales
from .demand_model import train,forecast

def main():
    parser=argparse.ArgumentParser()
    source=parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo",action="store_true")
    source.add_argument("--csv",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--iterations",type=int,default=160)
    parser.add_argument("--stride",type=int,default=3)
    a=parser.parse_args()
    df=make_sales() if a.demo else pd.read_csv(a.csv)
    model,report=train(df,iterations=a.iterations,stride=a.stride)
    report["source"]="synthetic demonstration; not validated on florist sales" if a.demo else "user-supplied daily CSV"
    a.output.mkdir(parents=True,exist_ok=True)
    joblib.dump(model,a.output/"lightgbm_quantiles.joblib",compress=3)
    (a.output/"metrics.json").write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding="utf-8")
    forecast(model,df).to_csv(a.output/"forecast.csv",index=False)
    print(json.dumps(report,indent=2,ensure_ascii=False))
if __name__=="__main__":
    main()
