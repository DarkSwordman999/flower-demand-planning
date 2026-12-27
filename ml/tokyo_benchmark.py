"""Reproducible conditional wholesale cut-flower forecasts, no synthetic observations."""
import argparse, hashlib, json
from pathlib import Path
import numpy as np
import pandas as pd
import joblib
from sklearn.ensemble import HistGradientBoostingRegressor, AdaBoostRegressor
from sklearn.tree import DecisionTreeRegressor
from sklearn.neural_network import MLPRegressor
from sklearn.impute import SimpleImputer
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from catboost import CatBoostRegressor
from lightgbm import LGBMRegressor

SEED=42
TRAIN_END=pd.Timestamp('2024-04-01')
VAL_END=pd.Timestamp('2024-10-01')
CAL_END=pd.Timestamp('2025-04-01')
END=pd.Timestamp('2026-04-01')
HORIZONS=range(1,15)

def load(path):
    frames=[]; sources=[]
    for year in (2023,2024,2025):
        file=path/f'{year}.csv'
        d=pd.read_csv(file,encoding='utf-8-sig')
        sources.append({'url':f'https://www.opendata.metro.tokyo.lg.jp/shijyou/{year}/result_quantity_flower.csv',
                        'rows':len(d),'sha256':hashlib.sha256(file.read_bytes()).hexdigest(),
                        'date_min':str(d['日付'].min()),'date_max':str(d['日付'].max())})
        frames.append(d)
    raw=pd.concat(frames,ignore_index=True)
    # Negotiated sales only: don't combine overlapping sales channels.
    d=raw.loc[raw['種別'].eq('切花') & raw['単位'].eq('本') & raw['販売方法'].eq('相対'),
              ['日付','花き市場ID','品名','卸売数量']].rename(columns={'日付':'date','花き市場ID':'market','品名':'product','卸売数量':'quantity'})
    missing=int(d.quantity.isna().sum())
    d=d.dropna(subset=['quantity']).copy()
    d.date=pd.to_datetime(d.date)
    if d.duplicated(['date','market','product']).any():
        raise ValueError('duplicate observed targets')
    if not (d.quantity>0).all(): raise ValueError('nonpositive quantity')
    train=d[d.date<TRAIN_END]
    counts=train.groupby('market').date.nunique()
    stats=train.groupby(['market','product']).quantity.agg(['count','mean']).reset_index()
    stats['coverage']=stats['count']/stats.market.map(counts)
    # Same fixed rule for each market; exclude the mixed "other cut flowers" category.
    selected=(stats[(stats.coverage>=.8)&~stats['product'].str.startswith('その他')]
              .sort_values(['market','mean','product'],ascending=[True,False,True]).groupby('market').head(5).reset_index(drop=True))
    selected['series_id']=np.arange(len(selected))
    return d, selected, {'sources':sources,'raw_rows':len(raw),'negotiated_observed_rows':len(d),'negotiated_missing_rows':missing,'series':selected.to_dict('records')}

def build(d,selected,keep_unobserved=False,end_date=None,only_origin=None):
    """Rows originate at end of day t; features use observations <=t, targets t+h."""
    dates=pd.date_range(d.date.min(), d.date.max() if end_date is None else pd.Timestamp(end_date))
    blocks=[]; features=None
    for s in selected.itertuples(index=False):
        hist=d[(d.market==s.market)&(d['product']==s.product)].set_index('date').quantity.reindex(dates)/s.mean
        past=pd.DataFrame(index=dates)
        for k in (0,1,2,3,7,14,21,28,56,364):
            past[f'lag{k}']=hist.shift(k)
        for k in (7,14,28,56):
            past[f'mean{k}']=hist.rolling(k,min_periods=1).mean()
            past[f'std{k}']=hist.rolling(k,min_periods=2).std()
            past[f'count{k}']=hist.rolling(k,min_periods=1).count()
        past['last']=hist.ffill()
        for h in HORIZONS:
            x=past.copy()
            target=dates+pd.to_timedelta(h,unit='D')
            x['horizon']=h
            x['target_dow']=target.dayofweek
            x['month']=target.month
            x['year_sin']=np.sin(2*np.pi*target.dayofyear/365.25)
            x['year_cos']=np.cos(2*np.pi*target.dayofyear/365.25)
            # Latest available same-weekday target lag, >=7 days and no future dates.
            base=pd.Series(np.nan,index=dates)
            for k in range(7,36,7):
                if k>=h: base=base.fillna(hist.shift(k-h))
            x['seasonal']=base.fillna(past['mean28']).fillna(past['last'])
            x['annual']=hist.shift(364-h)
            for j in selected.series_id: x[f'series_{j}']=float(j==s.series_id)
            if features is None: features=list(x.columns)
            x['origin']=dates; x['target']=target; x['y']=hist.shift(-h).values
            x['scale']=s.mean; x['series_id']=s.series_id
            x=x[x.origin>=dates[0]+pd.Timedelta(days=56)]
            x=x[x.seasonal.notna()]
            if not keep_unobserved: x=x[x.y.notna()]
            if only_origin is not None: x=x[x.origin==pd.Timestamp(only_origin)]
            blocks.append(x)
    return pd.concat(blocks,ignore_index=True),features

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

def split(rows):
    # Forecast origins for a new split cannot precede its start minus one day.
    return {
        'train':rows[rows.target<TRAIN_END],
        'validation':rows[(rows.origin>=TRAIN_END-pd.Timedelta(days=1))&(rows.target<VAL_END)],
        'calibration':rows[(rows.origin>=VAL_END-pd.Timedelta(days=1))&(rows.target<CAL_END)],
        'test':rows[(rows.origin>=CAL_END-pd.Timedelta(days=1))&(rows.target<END)],
    }

def metrics(d,p):
    y=d.y.to_numpy()*d.scale.to_numpy()
    p=np.maximum(0,p)*d.scale.to_numpy()
    error=p-y
    macro=pd.DataFrame({'a':abs(error),'y':y,'id':d.series_id.to_numpy()}).groupby('id').sum()
    return {'wape':float(abs(error).sum()/y.sum()),'mae_stems':float(abs(error).mean()),
            'rmse_stems':float(np.sqrt(np.mean(error**2))),'bias':float(error.sum()/y.sum()),
            'macro_wape': float((macro.a/macro.y).mean())}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--data',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(); out=args.output; out.mkdir(parents=True,exist_ok=True)
    d,selected,meta=load(args.data)
    rows,features=build(d,selected)
    parts=split(rows)
    print('sample',len(d),len(selected),{k:len(v) for k,v in parts.items()},flush=True)
    model_funcs={
      'hist_gradient':HistGradientBoostingRegressor(max_iter=180,max_leaf_nodes=31,learning_rate=.07,random_state=SEED),
      'lightgbm':LGBMRegressor(n_estimators=350,learning_rate=.04,num_leaves=31,n_jobs=4,verbosity=-1,random_state=SEED),
      'catboost':CatBoostRegressor(iterations=350,depth=7,learning_rate=.07,thread_count=4,verbose=False,random_seed=SEED,allow_writing_files=False),
      'adaboost':make_pipeline(SimpleImputer(strategy='median',add_indicator=True),AdaBoostRegressor(estimator=DecisionTreeRegressor(max_depth=5),n_estimators=50,learning_rate=.1,random_state=SEED)),
      'mlp_adam':make_pipeline(SimpleImputer(strategy='median',add_indicator=True),StandardScaler(),MLPRegressor(hidden_layer_sizes=(48,24),solver='adam',max_iter=55,early_stopping=False,random_state=SEED)),
    }
    tr=parts['train']; predictions={}; models={}
    for name in ('seasonal','mean28'):
        predictions[name]={k:frame[name].to_numpy() for k,frame in parts.items() if k!='train'}
        if name=='mean28':
            predictions[name]={k:np.where(np.isnan(p),parts[k]['seasonal'],p) for k,p in predictions[name].items()}
    for name,m in model_funcs.items():
        print('fit',name,flush=True)
        m.fit(tr[features],tr.y)
        models[name]=m
        predictions[name]={k:np.maximum(0,m.predict(frame[features])) for k,frame in parts.items() if k!='train'}
        print(name,metrics(parts['validation'],predictions[name]['validation']),flush=True)
    # Ensemble weights fixed by validation WAPE, never selected on test.
    scores={name:metrics(parts['validation'],p['validation'])['wape'] for name,p in predictions.items()}
    top=sorted(scores,key=scores.get)[:3]
    w=np.array([1/scores[n]**2 for n in top]); w/=w.sum()
    predictions['ensemble']={k:sum(weight*predictions[name][k] for name,weight in zip(top,w)) for k in ('validation','calibration','test')}
    result={'metadata':meta,'rows':{k:{'forecast_rows':len(v),'distinct_series_dates':int(v[['series_id','target']].drop_duplicates().shape[0]),'origin_min':str(v.origin.min()),'target_min':str(v.target.min()),'target_max':str(v.target.max())} for k,v in parts.items()},
            'ensemble_weights':dict(zip(top,w.tolist())),
            'metrics':{name:{k:metrics(parts[k],p[k]) for k in ('validation','test')} for name,p in predictions.items()}}
    result['selected_on_validation']=min(result['metrics'],key=lambda x:result['metrics'][x]['validation']['wape'])
    result['horizon_metrics']={name:{str(h):metrics(parts['test'][parts['test'].horizon==h],p['test'][parts['test'].horizon.to_numpy()==h]) for h in (1,7,14)} for name,p in predictions.items()}
    qs=(.05,.5,.8,.95); qmodels={}
    for q in qs:
        m=LGBMRegressor(objective='quantile',alpha=q,n_estimators=350,learning_rate=.04,num_leaves=31,n_jobs=4,verbosity=-1,random_state=SEED)
        m.fit(tr[features],tr.y); qmodels[q]=m
    cal=parts['calibration']; test=parts['test']
    qcal=np.sort(np.maximum(0,np.column_stack([qmodels[q].predict(cal[features]) for q in qs])),axis=1)
    qtest=np.sort(np.maximum(0,np.column_stack([qmodels[q].predict(test[features]) for q in qs])),axis=1)
    # Empirical calibration on held-out calibration forecasts, dependent observations;
    # no formal conformal coverage guarantee under temporal dependence.
    offsets=[]
    for i,q in enumerate(qs):
        offsets.append(float(np.quantile(cal.y.to_numpy()-qcal[:,i],q,method='higher')))
    adjusted=np.sort(np.maximum(0,qtest+offsets),axis=1)
    result['quantile']={'offsets_normalized':dict(zip(map(str,qs),offsets)),
        'raw_coverage':{str(q):float(np.mean(test.y.to_numpy()<=qtest[:,i])) for i,q in enumerate(qs)},
        'calibrated_coverage':{str(q):float(np.mean(test.y.to_numpy()<=adjusted[:,i])) for i,q in enumerate(qs)},
        'pinball_stems':{str(q):float(np.mean(np.maximum(q*(test.y.to_numpy()-adjusted[:,i]),(q-1)*(test.y.to_numpy()-adjusted[:,i]))*test.scale.to_numpy())) for i,q in enumerate(qs)},
        'median_point_metrics':metrics(test,adjusted[:,1])}
    joblib.dump({'selected_model':result['selected_on_validation'],'models':models,'quantiles':qmodels,'quantile_offsets':offsets,'selected':selected,'features':features,'ensemble_weights':dict(zip(top,w.tolist()))},out/'tokyo_models.joblib',compress=3)
    (out/'tokyo_metrics.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v['test'] for k,v in result['metrics'].items()},indent=2),flush=True)
    print(result['quantile'],flush=True)
if __name__=='__main__': main()
