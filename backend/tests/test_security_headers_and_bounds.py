import re
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from floraplan.main import create_app
from floraplan.config import get_settings
from floraplan.http_security import HSTS

def test_headers_and_proxy(client, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "hsts_enabled", True)
    app = create_app()
    @app.get("/api/test-error")
    def error():
        raise RuntimeError("PRIVATE-TRACE")
    app.router.routes.insert(0, app.router.routes.pop())
    with TestClient(app, raise_server_exceptions=False) as direct:
        r = direct.get("/api/health", headers={"X-Forwarded-Proto": "https"})
        assert r.status_code == 200 and "strict-transport-security" not in r.headers
        assert r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
        assert len(r.headers.get_list("content-security-policy")) == 1
        doc = direct.get("/api/docs")
        nonce = re.search(r'<script nonce="([^"]+)"', doc.text).group(1)
        assert f"'nonce-{nonce}'" in doc.headers["content-security-policy"]
        assert direct.get("/api/test-error").status_code == 500
        assert "PRIVATE-TRACE" not in direct.get("/api/test-error").text
    with TestClient(ProxyHeadersMiddleware(app, trusted_hosts="testclient")) as trusted:
        r = trusted.get("/api/health", headers={"X-Forwarded-Proto": "https"})
        assert r.headers["strict-transport-security"] == HSTS
        assert len(r.headers.get_list("strict-transport-security")) == 1

def test_limit_and_injection(client, login):
    assert client.get("/api/health?limit=100000").status_code == 422
    assert client.get("/api/health?size=0").status_code == 422
    r = client.post("/api/auth/token", data={"username": "' OR 1=1 --", "password": "no"})
    assert r.status_code == 401
    assert client.get("/api/admin/users", headers=login("florist")).status_code == 403
    assert client.get("/api/admin/settings", headers=login("florist")).status_code == 403
