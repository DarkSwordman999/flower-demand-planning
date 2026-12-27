"""Local immutable model registry. Only trusted, locally trained joblib artifacts."""
import argparse
import hashlib
import json
import os
import re
import shutil
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from importlib.metadata import version, PackageNotFoundError
import numpy as np
import pandas as pd

VERSION=re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}\Z")
PACKAGES=("numpy","pandas","scikit-learn","joblib","catboost","lightgbm","xgboost","xgboost-cpu")
def sha256(path):
    h=hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda:f.read(1024*1024),b""):h.update(chunk)
    return h.hexdigest()
def versions():
    result={}
    for p in PACKAGES:
        try:result[p]=version(p)
        except PackageNotFoundError:pass
    return result
def atomic_json(path,content):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(prefix=".pending-",dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as f:
            json.dump(content,f,ensure_ascii=False,indent=2,allow_nan=False)
            f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
def load_json(path):return json.loads(Path(path).read_text(encoding="utf-8"))
def valid_version(v):
    if not isinstance(v,str) or not VERSION.fullmatch(v) or v in (".",".."):raise ValueError("Invalid version")
    return v
@contextmanager
def write_lock(root):
    root=Path(root);root.mkdir(parents=True,exist_ok=True)
    lock=root/".writer.lock"
    try:lock.mkdir()
    except FileExistsError:raise RuntimeError("Registry busy; investigate stale lock before removal")
    try:yield
    finally:lock.rmdir()
def _dir(root,v):
    p=Path(root)/valid_version(v)
    if p.is_symlink():raise ValueError("Registry versions may not be symlinks")
    return p
def state(root):
    p=Path(root)/"active.json"
    return load_json(p) if p.exists() else {"active":None,"previous":None}
def register(root,v,artifact,metadata):
    """Snapshot artifact and aggregate metadata; never automatically promote."""
    root=Path(root);target=_dir(root,v)
    required={"schema","domain","source","data_sha256","git_sha","metrics","production_eligible","limitations"}
    if not required<=set(metadata):raise ValueError(f"Missing metadata: {sorted(required-set(metadata))}")
    if metadata["production_eligible"] is not False:
        raise ValueError("Research registry deliberately cannot register production-eligible versions")
    with write_lock(root):
        if target.exists():raise FileExistsError(target)
        stage=Path(tempfile.mkdtemp(prefix=".register-",dir=root))
        try:
            shutil.copyfile(artifact,stage/"model.joblib")
            digest=sha256(stage/"model.joblib")
            info={**metadata,"version":v,"sha256":digest,"bytes":(stage/"model.joblib").stat().st_size,
                  "registered_utc":datetime.now(timezone.utc).isoformat(),"runtime":versions()}
            atomic_json(stage/"manifest.json",info)
            os.rename(stage,target)
        finally:
            if stage.exists():shutil.rmtree(stage)
    return info
def inspect(root,v,verify=True):
    p=_dir(root,v); manifest=p/"manifest.json"; artifact=p/"model.joblib"
    if manifest.is_symlink() or artifact.is_symlink():raise ValueError("No symlink artifacts")
    m=load_json(manifest)
    if m.get("version")!=v:raise ValueError("Manifest version mismatch")
    if verify and (artifact.stat().st_size!=m["bytes"] or sha256(artifact)!=m["sha256"]):
        raise ValueError("Artifact digest mismatch")
    return m
def promote(root,v,*,research=False):
    if not research:raise ValueError("Explicit --research promotion required; no production promotion")
    with write_lock(root):
        m=inspect(root,v)
        old=state(root)
        if old["active"]==v:return old
        # Do not silently reuse a different feature contract as fallback.
        previous=old["active"]
        if previous:
            prev=inspect(root,previous,verify=False)
            if prev["schema"]!=m["schema"] or prev["domain"]!=m["domain"]:previous=None
        s={"active":v,"previous":previous,"schema":m["schema"],"domain":m["domain"]}
        atomic_json(Path(root)/"active.json",s)
    return s
def rollback(root):
    with write_lock(root):
        old=state(root)
        if not old["previous"]:raise ValueError("No compatible previous version")
        inspect(root,old["previous"])
        new={"active":old["previous"],"previous":old["active"],"schema":old.get("schema"),"domain":old.get("domain")}
        atomic_json(Path(root)/"active.json",new)
    return new
def load_active(root,expected_domain):
    """Load verified active artifact; compatible previous version only on artifact failure."""
    import joblib
    s=state(root);failures=[]
    for v in (s.get("active"),s.get("previous")):
        if not v:continue
        try:
            m=inspect(root,v)
            if m["domain"]!=expected_domain or m["production_eligible"] is not False or (s.get("schema") is not None and m["schema"]!=s["schema"]):
                raise ValueError("Wrong research domain")
            installed=versions()
            if any(installed.get(k)!=value for k,value in m.get("runtime",{}).items()):
                raise ValueError("Runtime packages differ from training manifest")
            # Trusted registry only: digest catches corruption, not a malicious author.
            obj=joblib.load(_dir(root,v)/"model.joblib")
            return obj,m,v!=s.get("active")
        except Exception as e:failures.append(type(e).__name__)
    raise RuntimeError("No verified compatible research version: "+",".join(failures))
def reference(x):
    """Aggregate training distributions, not raw records. Unique decile edges may be sparse."""
    out={}
    for c in x.columns:
        if pd.api.types.is_numeric_dtype(x[c]):
            a=pd.to_numeric(x[c],errors="coerce").to_numpy(float)
            finite=a[np.isfinite(a)]
            if not len(finite):out[c]={"kind":"empty"};continue
            edges=np.unique(np.quantile(finite,np.linspace(0,1,11)[1:-1]))
            bins=np.searchsorted(edges,finite,side="right")
            counts=np.bincount(bins,minlength=len(edges)+1).tolist()+[int(len(a)-len(finite))]
            out[c]={"kind":"numeric","edges":edges.tolist(),"counts":counts,"median":float(np.median(finite))}
        else:
            cnt=x[c].fillna("__missing__").astype(str).value_counts()
            cats=cnt.head(50).index.tolist()
            out[c]={"kind":"category","categories":cats,"counts":[int(cnt[k]) for k in cats]+[int(cnt.iloc[50:].sum())],"mode":cats[0]}
    return out
def drift(x,ref):
    out={}
    for c,s in ref.items():
        if c not in x or s["kind"]=="empty":continue
        if s["kind"]=="numeric":
            a=pd.to_numeric(x[c],errors="coerce").to_numpy(float);finite=a[np.isfinite(a)]
            k=len(s["edges"])+1
            q=np.r_[np.bincount(np.searchsorted(s["edges"],finite,side="right"),minlength=k),len(a)-len(finite)]
        else:
            a=x[c].fillna("__missing__").astype(str)
            counts=a.value_counts()
            q=np.array([counts.get(v,0) for v in s["categories"]]+[int((~a.isin(s["categories"])).sum())])
        p=np.asarray(s["counts"],float);q=np.asarray(q,float)
        p=(p+.5)/(p.sum()+.5*len(p));q=(q+.5)/(q.sum()+.5*len(q))
        psi=float(np.sum((q-p)*np.log(q/p)))
        out[c]={"psi":psi,"level":"high" if psi>=.25 else "warning" if psi>=.10 else "stable"}
    return out
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--root",type=Path,required=True)
    sub=p.add_subparsers(dest="cmd",required=True)
    r=sub.add_parser("register");r.add_argument("--version",required=True);r.add_argument("--artifact",type=Path,required=True);r.add_argument("--metadata",type=Path,required=True)
    r=sub.add_parser("promote");r.add_argument("--version",required=True);r.add_argument("--research",action="store_true")
    sub.add_parser("rollback");sub.add_parser("status")
    r=sub.add_parser("inspect");r.add_argument("--version",required=True)
    a=p.parse_args()
    if a.cmd=="register":res=register(a.root,a.version,a.artifact,load_json(a.metadata))
    elif a.cmd=="promote":res=promote(a.root,a.version,research=a.research)
    elif a.cmd=="rollback":res=rollback(a.root)
    elif a.cmd=="inspect":res=inspect(a.root,a.version)
    else:res=state(a.root)
    print(json.dumps(res,ensure_ascii=False,indent=2))
if __name__=="__main__":main()
