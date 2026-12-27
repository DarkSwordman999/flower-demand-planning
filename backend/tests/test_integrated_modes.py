"""Проверка общей точки входа без ML-весов и без передачи авторитетных API."""
from pathlib import Path
import httpx
from fastapi.testclient import TestClient
from floraplan.main import create_app


def test_optional_ml_separate_from_main(session, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "research"))
    from ml.proxy_bridge import mount_proxy
    received = []
    def upstream(req):
        received.append(req.url.path)
        if req.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "research_only": True})
        if req.url.path == "/v1/model":
            return httpx.Response(401 if req.headers.get("X-ML-Key") != "test-only" else 200)
        return httpx.Response(404)
    with TestClient(create_app()) as normal:
        assert normal.get("/api/health").status_code == 200
        assert normal.get("/api/ml/health").status_code == 404
    with TestClient(mount_proxy(create_app(), "http://127.0.0.1:8011", httpx.MockTransport(upstream))) as combined:
        assert combined.get("/api/health").status_code == 200
        assert combined.get("/api/ml/health").json()["research_only"] is True
        assert combined.get("/api/ml/v1/model").status_code == 401
        assert combined.get("/api/ml/v1/model", headers={"X-ML-Key":"test-only"}).status_code == 200
        assert combined.get("/api/ml/admin").status_code == 404
        assert "/admin" not in received
    def unavailable(req):
        raise httpx.ConnectError("unavailable", request=req)
    with TestClient(mount_proxy(create_app(), "http://127.0.0.1:8011", httpx.MockTransport(unavailable))) as combined:
        assert combined.get("/api/ml/health").status_code == 503
        assert combined.get("/api/health").status_code == 200
