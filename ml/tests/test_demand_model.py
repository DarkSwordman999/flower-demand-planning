import numpy as np
import pandas as pd
from ml.demand_model import rows,forecast,train,newsvendor,split

def history(n=450):
    dates=pd.date_range("2023-01-01",periods=n)
    return pd.DataFrame({"date":dates,"item":"rose","store":"1","qty":10+7*(dates.dayofweek>=4).astype(int)})

def test_features_not_changed_by_future_sales():
    h=history()
    cutoff=pd.Timestamp("2023-11-01")
    a=rows(h)
    h.loc[h.date>cutoff,"qty"]=999
    b=rows(h)
    k=(a.origin==cutoff)&(a.horizon==14)
    assert a.loc[k,"lag0"].iloc[0]==b.loc[k,"lag0"].iloc[0]
    assert a.loc[k,"mean28"].iloc[0]==b.loc[k,"mean28"].iloc[0]
    assert a.loc[k,"seasonal_naive"].iloc[0]==b.loc[k,"seasonal_naive"].iloc[0]
def test_split_and_model_roundtrip(tmp_path):
    import joblib
    h=history()
    a,b,c=split(rows(h,stride=3))
    assert a.date.max()<b.origin.min() and b.date.max()<c.origin.min()
    m,r=train(h,iterations=10)
    path=tmp_path/"m.joblib"
    joblib.dump(m,path)
    f=forecast(joblib.load(path),h)
    assert len(f)==14 and f.date.min()==h.date.max()+pd.Timedelta(days=1)
    assert (f.p95>=f.p80).all() and (f.p80>=f.p50).all() and (f.p50>=0).all()
def test_newsvendor_respects_pack_budget():
    r=newsvendor({"p50":15,"p80":26,"p95":31},price=150,cost=60,salvage=.1,stock=4,pack=5,budget=600)
    assert r["quantity"]%5==0 and r["cost"]<=600
def test_replay_balance_and_expiry():
    from ml.replay import simulate
    q=[{"p50":10,"p80":12,"p95":14} for _ in range(10)]
    r=simulate([0,5,0,0,6,0,0,0,0,0],q,shelf_life=2,pack=5)
    assert r["ordered"]==r["sold"]+r["written_off"]+r["ending_stock"]
    assert r["sold"]+r["shortage"]==11
    assert r["written_off"]>0
