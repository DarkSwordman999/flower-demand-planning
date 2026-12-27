"""Mount a loopback-only reverse proxy to a separate ML environment.
Used by the main application without importing pandas/sklearn or loading model artifacts.
"""
from urllib.parse import urlsplit
import httpx
from fastapi import FastAPI,HTTPException,Request
from fastapi.responses import Response,JSONResponse

ALLOWED_GET={"","health","health/live","health/ready","v1/model","openapi.json","metrics"}
ALLOWED_POST={"v1/predict","v1/bki/raw","v1/monitor","v1/outcomes"}
def create_proxy(upstream,transport=None):
    url=urlsplit(upstream)
    if url.scheme!="http" or url.hostname not in ("127.0.0.1","localhost") or url.username or url.password or url.path not in ("","/") or url.query or url.fragment:
        raise ValueError("ML upstream must be a dedicated loopback http://127.0.0.1:PORT")
    app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
    @app.api_route("/{path:path}",methods=["GET","POST"],include_in_schema=False)
    async def proxy(request:Request,path:str):
        if (request.method=="GET" and path not in ALLOWED_GET) or (request.method=="POST" and path not in ALLOWED_POST):
            raise HTTPException(404,"Unknown research route")
        limit=32*1024*1024;chunks=[];size=0
        async for chunk in request.stream():
            size+=len(chunk)
            if size>limit:raise HTTPException(413,"Request too large")
            chunks.append(chunk)
        body=b"".join(chunks)
        headers={"X-ML-Key":request.headers.get("X-ML-Key",""),"Content-Type":"application/json"}
        try:
            async with httpx.AsyncClient(transport=transport,timeout=30,follow_redirects=False,trust_env=False) as client:
                # A vetted absolute loopback base and allowlisted endpoint only; no cookies or session tokens forwarded.
                r=await client.request(request.method,upstream.rstrip("/")+"/"+path,content=body,headers=headers)
        except httpx.HTTPError:
            return JSONResponse(status_code=503,content={"research_available":False,"authoritative_system_unchanged":True})
        if 300<=r.status_code<400:raise HTTPException(502,"Unexpected upstream redirect")
        return Response(content=r.content,status_code=r.status_code,media_type=r.headers.get("content-type","application/json").split(";")[0],headers={k:r.headers[k] for k in ("retry-after","cache-control","x-request-id","x-content-type-options","referrer-policy","x-frame-options","content-security-policy") if k in r.headers})
    return app
def mount_proxy(base,upstream,transport=None):
    proxy=create_proxy(upstream,transport=transport)
    for path in ("/api/ml","/ml"):
        if any(getattr(r,"path",None)==path for r in base.router.routes):
            raise ValueError("ML research path already in use")
        base.mount(path,proxy,name="ml_proxy_"+path.replace("/","_"))
        base.router.routes.insert(0,base.router.routes.pop())
    return base
