"""14-calendar-day conditional wholesale quantity forecasts for trained series."""
import argparse
from pathlib import Path
import numpy as np
import pandas as pd
from ml.tokyo_features import build_origin

def read_history(paths):
    rows=pd.concat([pd.read_csv(p,encoding='utf-8-sig') for p in paths],ignore_index=True)
    d=rows.loc[rows['種別'].eq('切花') & rows['単位'].eq('本') & rows['販売方法'].eq('相対'),
               ['日付','花き市場ID','品名','卸売数量']].rename(columns={'日付':'date','花き市場ID':'market','品名':'product','卸売数量':'quantity'})
    d=d.dropna(subset=['quantity']).copy()
    d.date=pd.to_datetime(d.date)
    if d.duplicated(['date','market','product']).any() or not (d.quantity>0).all():
        raise ValueError('History must have unique positive observations')
    return d

def prepare_origin(artifact,history,origin):
    origin=pd.Timestamp(origin).normalize()
    history=history.loc[history.date<=origin].copy()
    if history.empty or history.date.min()>origin-pd.Timedelta(days=56):
        raise ValueError('At least 56 calendar days of history required')
    selected=artifact['selected']
    # Refuse stale series; closure is not an observed zero.
    recent=history[history.date>=origin-pd.Timedelta(days=28)]
    expected=set(zip(selected.market,selected['product']))
    if expected-set(zip(recent.market,recent['product'])):
        raise ValueError('One or more trained series have no observation in the past 28 days')
    rows,features=build_origin(history,selected,origin)
    rows=rows.loc[rows.origin==origin].copy()
    if features!=artifact['features'] or len(rows)!=14*len(selected):
        raise ValueError('Feature contract or horizon mismatch')
    return rows

def predict_origin(artifact,history,origin):
    return predict_prepared(artifact,prepare_origin(artifact,history,origin))

def predict_prepared(artifact,rows):
    features=artifact['features']; selected=artifact['selected']
    X=rows[features]; scale=rows.scale.to_numpy()
    predictions={}
    for name in artifact['ensemble_weights']:
        if name in ('seasonal','mean28'):
            values=rows[name].fillna(rows.seasonal).to_numpy()
        else:
            values=artifact['models'][name].predict(X)
        predictions[name]=np.maximum(0,values)
    point=sum(w*predictions[name] for name,w in artifact['ensemble_weights'].items())
    qs=sorted(artifact['quantiles'])
    q=np.sort(np.maximum(0,np.column_stack([artifact['quantiles'][x].predict(X) for x in qs])),axis=1)
    if artifact.get('conditional_quantile_profile') is not None:
        from .conditional_calibration import apply
        if tuple(qs)!=(.05,.5,.8,.95):raise ValueError("Conditional calibration quantile mismatch")
        q=apply(rows,q,artifact['conditional_quantile_profile'])
    else:
        q=np.sort(np.maximum(0,q+artifact['quantile_offsets']),axis=1)
    result=rows[['series_id','origin','target','horizon']].merge(selected[['series_id','market','product']],on='series_id',validate='many_to_one')
    result['ensemble_stems']=point*scale
    for i,quantile in enumerate(qs):result[f'p{int(quantile*100):02d}_stems']=q[:,i]*scale
    result['conditional_on_reported_trade']=True
    return result.sort_values(['market','product','horizon'])

def main():
    import joblib
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifact',type=Path,required=True,help='Trusted locally trained joblib')
    parser.add_argument('--history',type=Path,nargs='+',required=True)
    parser.add_argument('--origin',required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    result=predict_origin(joblib.load(args.artifact),read_history(args.history),args.origin)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    result.to_csv(args.output,index=False)
if __name__=='__main__':main()
