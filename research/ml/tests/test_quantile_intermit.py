"""Small deterministic technical fixtures; not model quality data."""
import numpy as np
import pandas as pd
from ml.quantile_intermit import (classify, croston_paths, hurdle_quantiles, measure,
    make_profile, apply_profile, make_features, POS_Q, QS)

def test_regimes_and_censoring():
    assert classify([1.]*40)[0]=="smooth"
    assert classify([0.,1.]*20)[0]=="intermittent"
    assert classify([0.,1.,0.,12.]*20)[0]=="lumpy"
    assert classify([1.,12.]*20)[0]=="erratic"
    assert classify([1.]*40+[np.nan]*100)[1]==1
    assert classify([0.]*40) is None

def test_croston_skips_unknown_and_decays_tsb_on_observed_zero():
    a=croston_paths([2.,np.nan,0.,0.,2.])
    np.testing.assert_equal(a[0],a[1])
    assert a[2,2]<a[1,2]
    assert a[2,0]==a[1,0] and a[2,1]==a[1,1]
    assert a[4,0]<a[0,0]
    np.testing.assert_allclose(a[4,1],.95*a[4,0])

def test_hurdle_zero_atom_and_noncrossing():
    q=np.tile(np.linspace(1.,10.,len(POS_Q)),(3,1))
    out=hurdle_quantiles([0.,.2,1.],q)
    np.testing.assert_equal(out[0],[0,0,0])
    assert out[1,0]==out[1,1]==0 and out[1,2]>0
    assert (np.diff(out,axis=1)>=0).all()

def test_discrete_calibration_ties_not_penalized():
    r=pd.DataFrame({"y":[0,0,1,1],"scale":1.,"series":["a","a","b","b"],"target":pd.date_range("2020-01-01",periods=4)})
    p=np.repeat(np.array([[0,1,1]]),4,axis=0)
    z=measure(r,p)
    assert z["quantiles"]["0.5"]["coverage_lt"]==0
    assert z["quantiles"]["0.5"]["coverage_le"]==.5
    assert z["mean_calibration_gap"]==0
    assert measure(r.iloc[:0],p[:0]) is None

def test_calibration_profiles_fallback_and_shapes():
    r=pd.DataFrame({"y":np.arange(100)/20,"horizon":1,"regime":"smooth"})
    p=np.tile([1.,2.,3.],(len(r),1))
    prof=make_profile(r,p,"regime")
    assert "1:smooth" in prof
    assert "1:intermittent" not in prof
    new=r.copy();new["regime"]="lumpy"
    out=apply_profile(new,p,"regime",prof)
    assert len(out)==len(r) and (out>=0).all() and (np.diff(out,axis=1)>=0).all()

def test_prefix_features_and_asof_are_stable():
    days=pd.date_range("2020-01-01",periods=150)
    x=pd.DataFrame({"series":"a","date":days,"sales":np.tile([1.,0.,2.],50),"known":True,"stockout":0.})
    x.loc[100,"known"]=False
    a,features=make_features(x,"2020-03-01")
    altered=x.copy();altered.loc[120:,"sales"]=999.
    b,other=make_features(altered,"2020-03-01")
    assert features==other
    mask=a.origin<days[120]
    joined=a.loc[mask,["origin","target",*features]].merge(b[["origin","target",*features]],on=["origin","target"],suffixes=("_a","_b"))
    for name in features:np.testing.assert_equal(joined[name+"_a"].to_numpy(),joined[name+"_b"].to_numpy())
    assert not a.target.eq(days[100]).any()


def test_recent_calibration_window_only_uses_last_observed_days():
    from ml.quantile_recent import calibrated
    a=pd.DataFrame({"y":[1.]*30+[10.]*7,"target":pd.date_range("2020-01-01",periods=37),
                    "horizon":1,"regime":"smooth"})
    b=pd.DataFrame({"horizon":[1],"regime":["smooth"]})
    pa=np.zeros((len(a),3));pb=np.zeros((1,3))
    old,_=calibrated(a,pa,b,pb,"horizon",0)
    recent,_=calibrated(a,pa,b,pb,"horizon",7)
    assert old[0,0]==1. and recent[0,0]==10.
