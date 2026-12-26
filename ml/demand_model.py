"""Direct multi-horizon quantile demand forecasts. All lagged data precedes the forecast origin."""
from dataclasses import dataclass
import numpy as np
import pandas as pd
from lightgbm import LGBMRegressor
from .baseline_forecast import HOLIDAYS

GROUP=["item","store"]
NAMES=["item","store","horizon","dow","month","days_to_holiday","holiday_factor",
       "lag0","lag1","lag7","lag14","lag28","lag364","mean7","mean28","temp_origin","seasonal_naive"]
QUANTILES=(.5,.8,.95)

def normalise(df):
    d=df.copy()
    missing=set(GROUP+["date","qty"])-set(d.columns)
    if missing: raise ValueError(f"Missing columns: {sorted(missing)}")
    d["date"]=pd.to_datetime(d["date"],errors="raise").dt.normalize()
    if d[GROUP+["date"]].isna().any().any(): raise ValueError("Missing date or series identifier")
    if d.duplicated(GROUP+["date"]).any(): raise ValueError("Duplicate series-day")
    d["qty"]=pd.to_numeric(d["qty"],errors="raise")
    if (d.qty.dropna()<0).any(): raise ValueError("Negative demand")
    for col in GROUP: d[col]=d[col].astype(str)
    if "temp" not in d: d["temp"]=np.nan
    if "stockout" not in d: d["stockout"]=False
    if not d.stockout.dropna().isin([True,False,0,1]).all(): raise ValueError("stockout must be boolean")
    d["stockout"]=d.stockout.fillna(False).astype(bool)
    parts=[]
    for _,g in d.groupby(GROUP,sort=False):
        g=g.sort_values("date").set_index("date")
        if len(g)!=len(pd.date_range(g.index.min(),g.index.max())):
            raise ValueError("Provide a dense daily panel; zero sales must be explicit, not missing")
        # Only the preceding four occurrences of this weekday can restore censored sales.
        base=pd.concat([g.qty.shift(i) for i in (7,14,21,28)],axis=1).median(axis=1)
        g["demand"]=g.qty.where(~g.stockout,np.maximum(g.qty,base.fillna(g.qty)))
        parts.append(g.reset_index())
    return pd.concat(parts,ignore_index=True)

def calendar(dates):
    unique=pd.Series(pd.DatetimeIndex(dates).unique())
    result={}
    for d in unique:
        ahead=min((pd.Timestamp(d.year+(pd.Timestamp(d.year,m,day)<d),m,day)-d).days for m,day in HOLIDAYS)
        factor=1.
        for (m,day),mult in HOLIDAYS.items():
            delta=(pd.Timestamp(d.year,m,day)-d).days
            if 0<=delta<=2: factor=max(factor,1+(mult-1)/(delta+1))
        result[pd.Timestamp(d)]=(min(ahead,30),factor)
    return result

def rows(df, horizon=14, stride=1, future_only=False):
    if not 1<=horizon<=14: raise ValueError("horizon must be 1..14")
    d=normalise(df)
    outputs=[]
    cal=calendar(d.date)
    for (item,store),g in d.groupby(GROUP,sort=False):
        g=g.sort_values("date").reset_index(drop=True)
        for h in range(1,horizon+1):
            t=pd.DataFrame({"date":g.date,"origin":g.date-pd.to_timedelta(h,unit="D"),
                            "item":item,"store":store,"horizon":h,"actual":g.qty,"target":g.demand,
                            "stockout":g.stockout})
            for lag in (0,1,7,14,28,364):
                t[f"lag{lag}"]=g.demand.shift(h+lag)
            t["mean7"]=g.demand.shift(h).rolling(7,min_periods=7).mean()
            t["mean28"]=g.demand.shift(h).rolling(28,min_periods=14).mean()
            t["temp_origin"]=g.temp.shift(h)
            t["seasonal_naive"]=g.demand.shift(7*((h+6)//7))
            t["dow"]=t.date.dt.dayofweek
            t["month"]=t.date.dt.month
            t["days_to_holiday"]=t.date.map(lambda x:cal[x][0])
            t["holiday_factor"]=t.date.map(lambda x:cal[x][1])
            t=t[t.lag0.notna()&t.mean7.notna()&t.seasonal_naive.notna()]
            if future_only:
                t=t[t.actual.isna()]
            else:
                t=t[t.target.notna() & (((t.origin-pd.Timestamp("1970-01-01")).dt.days % stride)==0)]
            outputs.append(t)
    return pd.concat(outputs,ignore_index=True)

@dataclass
class DemandModel:
    estimators: dict
    categories: dict
    offsets: dict

    def features(self, d):
        x=d[NAMES].copy()
        for c in GROUP: x[c]=pd.Categorical(x[c],categories=self.categories[c])
        return x

    def predict(self,d):
        x=self.features(d)
        raw=np.column_stack([np.maximum(0,self.estimators[q].predict(x)+self.offsets.get(q,0.)) for q in QUANTILES])
        # Prevent quantile crossing without moving a lower quantile upwards.
        raw=np.maximum.accumulate(raw,axis=1)
        return pd.DataFrame(raw,columns=["p50","p80","p95"],index=d.index)

def split(data):
    days=np.sort(data.date.unique())
    cut=[pd.Timestamp(days[int(len(days)*v)]) for v in (.70,.85)]
    # At split boundary, a prediction is made only after the preceding cohort has ended.
    a=data[data.date<cut[0]]
    b=data[(data.origin>=cut[0])&(data.date<cut[1])]
    c=data[data.origin>=cut[1]]
    if any(len(x)==0 for x in (a,b,c)): raise ValueError("Insufficient independent time cohorts")
    return a,b,c

def evaluation(data,pred):
    valid=(~data.stockout)&data.actual.notna()
    y=data.loc[valid,"actual"].to_numpy()
    a=pred.loc[valid].to_numpy()
    if not len(y) or y.sum()<=0: raise ValueError("No observed non-censored demand for evaluation")
    base=data.loc[valid,"seasonal_naive"].to_numpy()
    out={"n":len(y),"wape":float(np.abs(y-a[:,0]).sum()/y.sum()),"bias":float((a[:,0]-y).sum()/y.sum()),
         "seasonal_naive_wape":float(np.abs(y-base).sum()/y.sum())}
    for i,q in enumerate(QUANTILES):
        delta=y-a[:,i]
        out[f"p{int(q*100)}_pinball"]=float(np.maximum(q*delta,(q-1)*delta).mean())
        out[f"p{int(q*100)}_coverage"]=float((y<=a[:,i]).mean())
    return out

def train(df, *, iterations=160, stride=3):
    dataset=rows(df,stride=stride)
    a,b,c=split(dataset)
    cats={col:sorted(a[col].unique()) for col in GROUP}
    model=DemandModel({},cats,{})
    x=model.features(a)
    for q in QUANTILES:
        estimator=LGBMRegressor(objective="quantile",alpha=q,n_estimators=iterations,
                                 learning_rate=.07,num_leaves=31,min_child_samples=40,
                                 random_state=42,n_jobs=2,verbosity=-1)
        estimator.fit(x,a.target,categorical_feature=GROUP)
        model.estimators[q]=estimator
        observed=b[~b.stockout]
        model.offsets[q]=float(np.quantile(observed.actual-estimator.predict(model.features(observed)),q))
    y=model.predict(c)
    report={"train_n":len(a),"calibration_n":len(b),"test_n":len(c),
            "train_last_target":str(a.date.max().date()),"calibration_first_origin":str(b.origin.min().date()),
            "calibration_last_target":str(b.date.max().date()),"test_first_origin":str(c.origin.min().date()),
            "offsets":model.offsets,"test":evaluation(c,y),
            "by_horizon":{str(k):evaluation(g,y.loc[g.index]) for k,g in c.groupby("horizon") if g.actual.sum()>0},
            "holiday":evaluation(c[c.days_to_holiday<=2],y.loc[c.index[c.days_to_holiday<=2]]) if (c.days_to_holiday<=2).any() else None}
    return model,report

def forecast(model,history,horizon=14):
    d=normalise(history).drop(columns="demand")
    if d.qty.isna().any(): raise ValueError("Past sales must be known")
    additions=[]
    for (item,store),g in d.groupby(GROUP):
        end=g.date.max()
        additions.append(pd.DataFrame({"item":item,"store":store,"date":pd.date_range(end+pd.Timedelta(days=1),periods=horizon),
                                       "qty":np.nan,"temp":np.nan,"stockout":False}))
    x=rows(pd.concat([d,*additions],ignore_index=True),horizon=horizon,future_only=True)
    # Retain exactly one forecast origin per series, its latest observed day.
    ends=d.groupby(GROUP).date.max()
    x=x[x.origin==pd.Series([ends.loc[(i,s)] for i,s in zip(x.item,x.store)],index=x.index)]
    pred=model.predict(x)
    return pd.concat([x[GROUP+["origin","date","horizon"]],pred],axis=1).sort_values(GROUP+["date"]).reset_index(drop=True)

def newsvendor(forecast_df, *, price, cost, salvage, stock, pack, budget=None):
    """Daily marginal quantity, not the quantile of a sum of dependent days."""
    if price<=cost or cost<=0 or not 0<=salvage<1 or pack<=0 or stock<0 or (budget is not None and budget<0):
        raise ValueError("Invalid cost or inventory")
    alpha=(price-cost)/((price-cost)+cost*(1-salvage))
    # Only interpolation inside the assessed quantile range is supported.
    used=float(np.clip(alpha,.5,.95))
    need=float(np.interp(used,[.5,.8,.95],[forecast_df["p50"],forecast_df["p80"],forecast_df["p95"]]))
    qty=int(np.ceil(max(need-stock,0)/pack)*pack)
    if budget is not None: qty=min(qty,int(budget/(cost*pack))*pack)
    return {"alpha":alpha,"quantile_used":used,"quantity":qty,"forecast_demand":need,"cost":qty*cost}
