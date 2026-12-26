"""Forecast the next 14 days from a dense daily history CSV. Load only trusted model artifacts."""
import argparse
from pathlib import Path
import joblib
import pandas as pd
from .demand_model import forecast

def main():
    ap=argparse.ArgumentParser()
    for arg in ("model","input","output"): ap.add_argument(f"--{arg}",type=Path,required=True)
    ap.add_argument("--horizon",type=int,default=14)
    a=ap.parse_args()
    theta=joblib.load(a.model)
    forecast(theta,pd.read_csv(a.input),a.horizon).to_csv(a.output,index=False)
if __name__=="__main__":
    main()
