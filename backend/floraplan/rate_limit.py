"""Rate limiting for trusted request.client IP; fixed 60s windows, optional shared Redis."""
import asyncio
import hashlib
import logging
import re
import time
from starlette.responses import JSONResponse

log = logging.getLogger(__name__)
AUTH = re.compile(r"^/(?:api/)?(?:auth/(?:token|login|register)|login|register)$|^/api/applications/[^/]+/register$")
HEAVY = re.compile(r"^/api/(?:reports|data|forecast|clients|loans|applications|models|inventory|sales|online-orders|dashboard|purchasing|receiving|expiry|audit|integration-log|nsi|shop)(?:/|$)")


class MemoryCounters:
    def __init__(self, maximum=30000):
        self.maximum = maximum
        self.window = -1
        self.counts = {}
        self.lock = asyncio.Lock()

    async def increment(self, keys, window):
        async with self.lock:
            if window != self.window:
                self.window = window
                self.counts.clear()
            if len(self.counts) + sum(k not in self.counts for k in keys) > self.maximum:
                return None
            for k in keys:
                self.counts[k] = self.counts.get(k, 0) + 1
            return [self.counts[k] for k in keys]


class RedisCounters:
    def __init__(self, url, namespace):
        from redis.asyncio import Redis
        self.client = Redis.from_url(url, socket_timeout=1.5, socket_connect_timeout=1.5)
        self.namespace = namespace

    async def increment(self, keys, window):
        # MULTI/EXEC increments and applies expiry atomically; same namespace across instances.
        async with self.client.pipeline(transaction=True) as p:
            for k in keys:
                key = f"{self.namespace}:rl:{window}:{k}"
                p.incr(key)
                p.expire(key, 120)
            result = await p.execute()
        return [int(n) for n in result[::2]]


class RateLimitMiddleware:
    def __init__(self, app, *, namespace, enabled=True, ordinary=60, auth=10, heavy=30,
                 redis_url="", production=False, store=None):
        self.app, self.enabled = app, enabled
        self.ordinary, self.auth, self.heavy = ordinary, auth, heavy
        self.store = store if store is not None else (RedisCounters(redis_url, namespace) if redis_url else MemoryCounters())
        if enabled and production and not redis_url and store is None:
            log.warning("Rate limiting uses process-local memory; configure shared Redis/Render Key Value before scaling.")

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if not self.enabled or scope["type"] != "http" or path in ("/api/health", "/health") or (
                scope.get("method") in ("GET", "HEAD") and (path.startswith("/assets/") or path == "/favicon.svg")):
            await self.app(scope, receive, send)
            return
        # Uvicorn resolves X-Forwarded-For only from allowed proxies; raw client headers are never trusted.
        ip = str((scope.get("client") or ("unknown", 0))[0])
        key = hashlib.sha256(ip.encode("utf-8")).hexdigest()
        keys, limits = ["ordinary:" + key], [self.ordinary]
        if AUTH.match(path):
            keys.append("auth:" + key); limits.append(self.auth)
        # list/search/aggregate routes share a per-IP costly-operation bucket
        elif HEAVY.match(path) and (scope.get("method") == "GET" or path.endswith(("/run", "/validate", "/monitoring", "/calculate", "/plan", "/evaluate"))):
            keys.append("heavy:" + key); limits.append(self.heavy)
        now = int(time.time())
        retry = max(1, 60 - now % 60)
        try:
            counts = await self.store.increment(keys, now // 60)
        except Exception:
            # Do not silently switch to process memory if a configured shared store fails.
            response = JSONResponse({"detail": "Ограничитель запросов временно недоступен"}, status_code=503,
                                    headers={"Retry-After": "5", "Cache-Control": "no-store"})
            await response(scope, receive, send)
            return
        if counts is None or any(n > k for n, k in zip(counts, limits)):
            response = JSONResponse({"detail": "Слишком много запросов; повторите позже"}, status_code=429,
                                    headers={"Retry-After": str(retry), "Cache-Control": "no-store"})
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
