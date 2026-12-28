"""Local test of the limit and trusted proxy boundary; no production traffic."""
import os
import uuid
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from floraplan.rate_limit import RateLimitMiddleware, RedisCounters
from floraplan import rate_limit

@pytest.fixture(autouse=True)
def fixed_window(monkeypatch):
    monkeypatch.setattr(rate_limit, "time", type("Clock", (), {"time": staticmethod(lambda: 1800000001)})())

from floraplan.http_security import SecurityHeadersMiddleware


def create(ordinary=60, auth=10, heavy=30, store=None):
    a=FastAPI()
    @a.get("/api/ping")
    def ping(): return {"ok": True}
    @a.post("/api/auth/token")
    def login(): return {"ok": True}
    @a.get("/api/reports/test")
    def reports(): return {"ok": True}
    @a.get("/api/health")
    def health(): return {"ok": True}
    a.add_middleware(RateLimitMiddleware, namespace="test", ordinary=ordinary, auth=auth, heavy=heavy, store=store)
    a.add_middleware(SecurityHeadersMiddleware)
    return a


def test_trusted_proxy_each_ip_and_retry_after():
    with TestClient(ProxyHeadersMiddleware(create(ordinary=3), trusted_hosts="testclient,10.0.0.1")) as c:
        h={"X-Forwarded-For":"203.0.113.1, 10.0.0.1"}
        # Trust testclient and edge proxy address to represent a sanitized XFF chain.
        for _ in range(3): assert c.get("/api/ping", headers=h).status_code==200
        r=c.get("/api/ping", headers=h)
        assert r.status_code==429 and 1 <= int(r.headers["Retry-After"]) <= 60
        assert r.headers["X-Content-Type-Options"]=="nosniff"
        # Новый IP из доверенной цепочки имеет свой счётчик.
        assert c.get("/api/ping", headers={"X-Forwarded-For":"203.0.113.2"}).status_code==200
        assert c.get("/api/health", headers=h).status_code==200


def test_forged_forwarded_header_not_used_from_untrusted_peer():
    with TestClient(ProxyHeadersMiddleware(create(ordinary=2), trusted_hosts="127.0.0.1")) as c:
        assert c.get("/api/ping", headers={"X-Forwarded-For":"203.0.113.1"}).status_code==200
        assert c.get("/api/ping", headers={"X-Forwarded-For":"203.0.113.2"}).status_code==200
        assert c.get("/api/ping", headers={"X-Forwarded-For":"203.0.113.3"}).status_code==429


def test_auth_heavy_and_global_buckets():
    with TestClient(create()) as c:
        for _ in range(10): assert c.post("/api/auth/token").status_code==200
        assert c.post("/api/auth/token").status_code==429
        for _ in range(30): assert c.get("/api/reports/test").status_code==200
        assert c.get("/api/reports/test").status_code==429
        for _ in range(18): assert c.get("/api/ping").status_code==200
        assert c.get("/api/ping").status_code==429


def test_configured_store_failure_not_silent_memory_fallback():
    class Down:
        async def increment(self, keys, window): raise ConnectionError
    with TestClient(create(store=Down())) as c:
        assert c.get("/api/ping").status_code==503
        assert c.get("/api/health").status_code==200


@pytest.mark.skipif(not os.getenv("TEST_RATE_LIMIT_REDIS_URL"), reason="Redis service not configured")
def test_shared_redis_store_between_instances():
    url = os.environ["TEST_RATE_LIMIT_REDIS_URL"]
    namespace = "test-" + uuid.uuid4().hex
    with TestClient(create(ordinary=3, store=RedisCounters(url, namespace))) as a:
        with TestClient(create(ordinary=3, store=RedisCounters(url, namespace))) as b:
            assert a.get("/api/ping").status_code == 200
            assert b.get("/api/ping").status_code == 200
            assert a.get("/api/ping").status_code == 200
            assert b.get("/api/ping").status_code == 429
