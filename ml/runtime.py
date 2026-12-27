"""Bounded local serving, model cache, privacy-preserving metrics and request logging."""
import hmac
import json
import logging
import os
import threading
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from fastapi.responses import JSONResponse,PlainTextResponse
from fastapi.exceptions import RequestValidationError
from .lifecycle import state,valid_version
def load_active(root,domain):
    from .lifecycle import load_active as loader
    return loader(root,domain)

log=logging.getLogger("ml.runtime")
if not log.handlers:
    handler=logging.StreamHandler();handler.setFormatter(logging.Formatter("%(message)s"));log.addHandler(handler)
log.setLevel(logging.INFO);log.propagate=False
ROUTES=("", "/", "/health", "/health/live", "/health/ready", "/v1/model", "/v1/predict", "/v1/bki/raw", "/v1/monitor", "/v1/outcomes", "/metrics", "/docs", "/openapi.json")
BUCKETS=(.05,.1,.25,.5,1,2.5,5,10,30)

@dataclass(frozen=True)
class Settings:
    max_body:int=32*1024*1024
    concurrency:int=4
    requests_per_minute:int=120
    cache_ttl:float=60.
    def __post_init__(self):
        if not (1024<=self.max_body<=128*1024*1024 and 1<=self.concurrency<=32 and 1<=self.requests_per_minute<=10000 and 0<=self.cache_ttl<=600):raise ValueError("Invalid runtime settings")
    @classmethod
    def from_env(cls):
        return cls(int(os.getenv("ML_MAX_BODY_BYTES",32*1024*1024)),int(os.getenv("ML_MAX_CONCURRENCY",4)),
                   int(os.getenv("ML_REQUESTS_PER_MINUTE",120)),float(os.getenv("ML_MODEL_CACHE_TTL",60)))

def read_key():
    direct=os.environ.get("ML_RESEARCH_KEY")
    path=os.environ.get("ML_RESEARCH_KEY_FILE")
    if bool(direct)==bool(path):raise ValueError("Configure exactly one research key source")
    key=Path(path).read_text(encoding="utf-8").strip() if path else direct
    if not key or len(key)<16:raise ValueError("Research key requires at least 16 characters")
    return key

class Metrics:
    def __init__(self):
        self.lock=threading.Lock();self.requests=Counter();self.durations=Counter();self.sums=Counter();self.counts=Counter()
        self.ready=0;self.fallback=0;self.inflight=0
    def model(self,ready,fallback=False):
        with self.lock:self.ready=int(ready);self.fallback=int(fallback)
    def enter(self,delta):
        with self.lock:self.inflight+=delta
    def observe(self,route,status,seconds):
        with self.lock:
            self.requests[(route,status)]+=1;self.counts[route]+=1;self.sums[route]+=seconds
            for b in BUCKETS:
                if seconds<=b:self.durations[(route,b)]+=1
    def render(self):
        with self.lock:
            out=["# TYPE ml_http_requests_total counter"]
            for (route,status),n in sorted(self.requests.items()):out.append(f'ml_http_requests_total{{route="{route}",status="{status}"}} {n}')
            out.append("# TYPE ml_http_duration_seconds histogram")
            for route,n in sorted(self.counts.items()):
                for b in BUCKETS:out.append(f'ml_http_duration_seconds_bucket{{route="{route}",le="{b}"}} {self.durations[(route,b)]}')
                out.extend([f'ml_http_duration_seconds_bucket{{route="{route}",le="+Inf"}} {n}',f'ml_http_duration_seconds_sum{{route="{route}"}} {self.sums[route]:.9f}',f'ml_http_duration_seconds_count{{route="{route}"}} {n}'])
            out.extend(["# TYPE ml_model_ready gauge",f"ml_model_ready {self.ready}","# TYPE ml_fallback_active gauge",f"ml_fallback_active {self.fallback}","# TYPE ml_inflight gauge",f"ml_inflight {self.inflight}"])
            return "\n".join(out)+"\n"

class ModelCache:
    """Atomic pointer/stat fingerprint with periodic full hash verification; one load per worker."""
    def __init__(self,root,domain,ttl,metrics,loader=None,signature=None):
        self.root=Path(root);self.domain=domain;self.ttl=ttl;self.metrics=metrics;self.loader=loader;self.signature=signature
        self.lock=threading.RLock();self.key=None;self.loaded=None;self.when=0.
    def fingerprint(self):
        if self.signature is not None:return self.signature(self.root)
        s=state(self.root);parts=[json.dumps(s,sort_keys=True)]
        for name in ("active","previous"):
            v=s.get(name)
            if not v:continue
            base=self.root/valid_version(v)
            for path in (base/"manifest.json",base/"model.joblib"):
                try:
                    stat=path.stat()
                    parts.append((str(path),stat.st_size,stat.st_mtime_ns,stat.st_ino,path.is_symlink()))
                except OSError:parts.append((str(path),"missing"))
        return tuple(parts)
    def get(self):
        with self.lock:
            try:
                for _ in range(2):
                    key=self.fingerprint();now=time.monotonic()
                    if self.loaded is not None and key==self.key and now-self.when<self.ttl:
                        return self.loaded
                    loaded=(self.loader or load_active)(self.root,self.domain)
                    if key==self.fingerprint():
                        self.key=key;self.loaded=loaded;self.when=time.monotonic()
                        self.metrics.model(True,loaded[2]);return loaded
                raise RuntimeError("Registry changed during load")
            except Exception:
                self.loaded=None;self.key=None;self.metrics.model(False)
                raise RuntimeError("No verified model available") from None

class Guard:
    """ASGI middleware: bounded body, concurrency, global rate cap, sanitized request metrics."""
    def __init__(self,app,key,settings,metrics):
        self.app=app;self.key=key.encode("utf-8");self.settings=settings;self.metrics=metrics
        self.sem=threading.BoundedSemaphore(settings.concurrency);self.rate_lock=threading.Lock()
        self.tokens=float(settings.requests_per_minute);self.last=time.monotonic()
    def allow(self):
        with self.rate_lock:
            now=time.monotonic();self.tokens=min(float(self.settings.requests_per_minute),self.tokens+(now-self.last)*self.settings.requests_per_minute/60);self.last=now
            if self.tokens<1:return False
            self.tokens-=1;return True
    async def __call__(self,scope,receive,send):
        if scope["type"]!="http":return await self.app(scope,receive,send)
        path=scope.get("path","");prefix=scope.get("root_path","")
        if prefix and path.startswith(prefix+"/"):path=path[len(prefix):]
        route=path if path in ROUTES else "other";method=scope.get("method","")
        headers={k.lower():v for k,v in scope.get("headers",[])}
        request_id=uuid.uuid4().hex;start=time.monotonic();status=500;acquired=False
        async def security_send(message):
            nonlocal status
            if message["type"]=="http.response.start":
                status=message["status"];h=list(message.get("headers",[]));existing={k.lower() for k,v in h}
                security={b"cache-control":b"no-store",b"x-content-type-options":b"nosniff",b"referrer-policy":b"no-referrer",
                          b"x-frame-options":b"DENY",b"x-request-id":request_id.encode("ascii")}
                h.extend((k,v) for k,v in security.items() if k not in existing);message={**message,"headers":h}
            await send(message)
        async def reject(code,reason,retry=None):
            h={} if retry is None else {"Retry-After":str(retry)}
            await JSONResponse({"detail":reason},status_code=code,headers=h)(scope,receive,security_send)
        try:
            # Exempt health and metrics from inference saturation; metrics still requires auth.
            exempt=path in ("/health","/health/live","/health/ready","/metrics")
            if not exempt and not self.allow():return await reject(429,"Rate limit exceeded",1)
            protected=path.startswith("/v1/") or path=="/metrics"
            if protected and not hmac.compare_digest(headers.get(b"x-ml-key",b""),self.key):
                return await reject(401,"Invalid research service key")
            if not exempt:
                acquired=self.sem.acquire(blocking=False)
                if not acquired:return await reject(429,"Inference capacity exhausted",1)
                self.metrics.enter(1)
            if method=="POST":
                if headers.get(b"content-type",b"").split(b";")[0].strip().lower()!=b"application/json":
                    return await reject(415,"Only application/json accepted")
                try:declared=int(headers.get(b"content-length",b"0"))
                except ValueError:return await reject(400,"Invalid Content-Length")
                if declared<0:return await reject(400,"Invalid Content-Length")
                if declared>self.settings.max_body:return await reject(413,"Request too large")
                chunks=[];size=0
                while True:
                    message=await receive()
                    if message["type"]=="http.disconnect":return
                    chunk=message.get("body",b"");size+=len(chunk)
                    if size>self.settings.max_body:return await reject(413,"Request too large")
                    chunks.append(chunk)
                    if not message.get("more_body",False):break
                body=b"".join(chunks);sent=False
                async def replay():
                    nonlocal sent
                    if not sent:
                        sent=True;return {"type":"http.request","body":body,"more_body":False}
                    return await receive()
                return await self.app(scope,replay,security_send)
            return await self.app(scope,receive,security_send)
        finally:
            if acquired:self.metrics.enter(-1);self.sem.release()
            elapsed=time.monotonic()-start;self.metrics.observe(route,status,elapsed)
            log.info(json.dumps({"request_id":request_id,"route":route,"method":method if method in ("GET","POST","HEAD") else "other","status":status,"elapsed_ms":round(elapsed*1000,2)}))

def install_runtime(app,root,domain,key,settings=None,loader=None,signature=None):
    if settings is None:settings=Settings.from_env()
    metrics=Metrics();cache=ModelCache(root,domain,settings.cache_ttl,metrics,loader,signature)
    app.state.model_cache=cache;app.state.metrics=metrics
    app.add_middleware(Guard,key=key,settings=settings,metrics=metrics)
    @app.exception_handler(RequestValidationError)
    async def invalid(_,exc):
        # Do not echo request input (FastAPI default includes values).
        return JSONResponse(status_code=422,content={"detail":[{"loc":[str(i) for i in item.get("loc",[])],"type":item.get("type","validation_error")} for item in exc.errors()]})
    @app.get("/health/live")
    def live():return {"status":"ok"}
    @app.get("/health/ready")
    def ready():
        try:
            _,m,f=cache.get()
            return {"status":"ready","fallback_version":f,"research_only":True}
        except RuntimeError:return JSONResponse(status_code=503,content={"status":"not_ready","research_only":True})
    @app.get("/metrics",response_class=PlainTextResponse,include_in_schema=False)
    def prometheus():return PlainTextResponse(metrics.render(),media_type="text/plain; version=0.0.4")
    return cache
