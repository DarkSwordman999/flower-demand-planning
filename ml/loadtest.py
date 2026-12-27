"""Loopback-only real-request smoke/load test; never logs request or response contents."""
import argparse,json,time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit
import httpx
import numpy as np
from .lifecycle import atomic_json
from .runtime import read_key
def run(url,payload,key,requests=30,concurrency=2,expected_version=None):
    u=urlsplit(url)
    if u.scheme!="http" or u.hostname not in ("127.0.0.1","localhost") or u.username or u.password or u.query or u.fragment or u.path not in ("/v1/predict","/api/ml/v1/predict","/ml/v1/predict"):
        raise ValueError("Only authorized loopback research prediction endpoint allowed")
    if not 1<=requests<=200 or not 1<=concurrency<=8:raise ValueError("Bounded benchmark only")
    headers={"X-ML-Key":key}
    with httpx.Client(timeout=30,follow_redirects=False,trust_env=False) as client:
        warm=client.post(url,json=payload,headers=headers)
        warm.raise_for_status()
        value=warm.json()
        if value.get("research_only") is not True:raise ValueError("Expected research result")
        if expected_version and value.get("model_version")!=expected_version:raise ValueError("Unexpected warmup version")
        def one(_):
            start=time.perf_counter()
            try:
                r=client.post(url,json=payload,headers=headers)
                elapsed=time.perf_counter()-start
                ok=r.status_code==200 and r.json().get("research_only") is True
                if ok and expected_version:ok=r.json().get("model_version")==expected_version
                return r.status_code,elapsed,ok
            except (httpx.HTTPError,ValueError):return 0,time.perf_counter()-start,False
        start=time.perf_counter()
        with ThreadPoolExecutor(max_workers=concurrency) as pool:results=list(pool.map(one,range(requests)))
        dur=time.perf_counter()-start
    from collections import Counter
    successes=[t for _,t,ok in results if ok]
    return {"requests":requests,"concurrency":concurrency,"successful":len(successes),"statuses":dict(Counter(str(s) for s,_,_ in results)),
            "warmup_model_version":value.get("model_version"),"payload_bytes":len(json.dumps(payload,ensure_ascii=False).encode("utf-8")),
            "elapsed_seconds":dur,"requests_per_second":requests/dur,"success_latency_ms_p50":float(np.quantile(successes,.5)*1000) if successes else None,
            "success_latency_ms_p95":float(np.quantile(successes,.95)*1000) if successes else None,
            "note":"Short local research benchmark on an explicitly supplied real request; no business or production SLO claim"}
def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--url",required=True);p.add_argument("--payload",type=Path,required=True);p.add_argument("--output",type=Path,required=True)
    p.add_argument("--requests",type=int,default=30);p.add_argument("--concurrency",type=int,default=2);p.add_argument("--expected-version")
    a=p.parse_args();result=run(a.url,json.loads(a.payload.read_text(encoding="utf-8")),read_key(),a.requests,a.concurrency,a.expected_version)
    atomic_json(a.output,result);print(json.dumps(result,indent=2));raise SystemExit(0 if result["successful"]==result["requests"] else 1)
if __name__=="__main__":main()
