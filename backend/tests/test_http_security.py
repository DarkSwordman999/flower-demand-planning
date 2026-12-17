"""Regressions for login throttling and HTTP security headers."""


def test_login_is_throttled_before_another_password_check(client, login):
    # Put a small test limit on this isolated application instance.
    client.app.state.login_limiter.per_login = 2
    for name in ("Test-counter", "test-counter"):
        response = client.post("/api/auth/token", data={"username": name, "password": "unrecognised"})
        assert response.status_code == 401
    blocked = client.post("/api/auth/token", data={"username": "TEST-counter", "password": "unrecognised"})
    assert blocked.status_code == 429
    assert 0 < int(blocked.headers["Retry-After"]) <= 60
    assert client.get("/api/auth/me", headers=login("admin")).status_code == 200


def test_default_security_headers(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "same-origin"



def test_login_limit_is_shared_across_network_peers():
    from types import SimpleNamespace

    import pytest
    from fastapi import HTTPException

    from floraplan.login_limit import LoginLimiter

    limiter = LoginLimiter()
    limiter.per_login = 1
    limiter.check(SimpleNamespace(client=SimpleNamespace(host="192.0.2.1")), "first")
    with pytest.raises(HTTPException) as blocked:
        limiter.check(SimpleNamespace(client=SimpleNamespace(host="192.0.2.2")), "FIRST")
    assert blocked.value.status_code == 429
