import json
import logging

import pytest

from floraplan.operational_logging import LOG, configure_logging
from floraplan.main import create_app
from fastapi.testclient import TestClient


@pytest.fixture
def events():
    configure_logging()
    records = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(json.loads(record.getMessage()))

    handle = Capture()
    LOG.addHandler(handle)
    try:
        yield records
    finally:
        LOG.removeHandler(handle)


def test_log_templates_ids_and_privacy(session, events):
    app = create_app()

    @app.get("/diagnostic/{identifier}")
    def diagnostic(identifier: str):
        return {"ok": True}

    @app.get("/diagnostic-error")
    def diagnostic_error():
        raise ValueError("private-password-marker")

    # When a production frontend was built first, its catch-all route is
    # already registered. Keep diagnostic routes ahead of it in this test.
    fallback = [route for route in app.router.routes if getattr(route, "path", "") == "/{path:path}"]
    for route in fallback:
        app.router.routes.remove(route)
        app.router.routes.append(route)

    with TestClient(app) as c:
        first = c.get("/diagnostic/private-path-marker?secret=private-query-marker",
                      headers={"Authorization": "Bearer private-token-marker",
                               "X-Request-ID": "private-provided-id-marker"})
        assert first.status_code == 200
        assert first.headers["x-request-id"] != "private-provided-id-marker"
        assert len(first.headers["x-request-id"]) == 32
        denied = c.post("/api/auth/token", data={"username": "private-login-marker", "password": "private-password-marker"})
        assert denied.status_code == 401
        err = c.get("/diagnostic-error")
        assert err.status_code == 500
        assert err.headers["X-Content-Type-Options"] == "nosniff"
        assert err.json() == {"detail": "Внутренняя ошибка сервера"}

    requests = [r for r in events if r["event"] == "http.request"]
    assert len(requests) == 3
    assert requests[0]["route"] == "/diagnostic/{identifier}"
    assert requests[0]["request_id"] == first.headers["x-request-id"]
    assert requests[1]["status"] == 401 and requests[1]["level"] == "WARNING"
    assert requests[2]["status"] == 500 and requests[2]["error_type"] == "ValueError"
    assert requests[2]["request_id"] == err.headers["x-request-id"]
    assert all(r["duration_ms"] >= 0 for r in requests)
    assert len({r["request_id"] for r in requests}) == 3
    assert "private-" not in json.dumps(events)
    assert {"service.started", "service.stopped"} <= {r["event"] for r in events}


def test_scheduler_failure_no_exception_content(session, events):
    from floraplan.scheduler import _job

    @_job("test job")
    def bad_job(s):
        raise RuntimeError("private-scheduler-marker")

    bad_job()
    failures = [r for r in events if r["event"] == "job.failed"]
    assert failures and failures[-1]["job"] == "bad_job"
    assert failures[-1]["error_type"] == "RuntimeError"
    assert "private-scheduler-marker" not in json.dumps(events)


def test_emit_drops_unapproved_fields_and_controls(events):
    from floraplan.operational_logging import emit
    emit("http.request", component="api", status=200, method="GET",
         route="/foo\r\nsecret", bad_secret="marker", token="marker",
         duration_ms=1.2, request_id="not-an-id", error_type="bad\nmarker")
    emit("invalid\nmarker", password="marker")
    assert len(events) == 1
    assert events[0]["status"] == 200 and events[0]["duration_ms"] == 1.2
    assert "marker" not in json.dumps(events) and "secret" not in json.dumps(events)
    assert set(events[0]) == {"timestamp", "service", "level", "event", "component",
                              "status", "method", "duration_ms"}
