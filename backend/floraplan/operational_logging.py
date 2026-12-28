"""Безопасные структурированные эксплуатационные события (JSON Lines, stdout)."""
from datetime import datetime, timezone
import json
import logging
import math
import re
import sys
from time import perf_counter
from uuid import uuid4

from starlette.requests import Request
from starlette.responses import JSONResponse

SERVICE = __package__
LOG = logging.getLogger(f"{SERVICE}.events")
METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}


def configure_logging() -> None:
    if not LOG.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(message)s"))
        LOG.addHandler(handler)
    LOG.setLevel(logging.INFO)
    LOG.propagate = False
    # Стандартный access log печатает исходный URL с параметрами.
    logging.getLogger("uvicorn.access").disabled = True
    # HTTPX INFO содержит исходный URL внешней системы.
    logging.getLogger("httpx").setLevel(logging.WARNING)


_EVENT_FIELDS = {
    "service.started": {"component", "revision"},
    "service.stopped": {"component"},
    "http.request": {"component", "request_id", "method", "route", "status", "duration_ms", "error_type"},
    "job.completed": {"component", "job", "duration_ms"},
    "job.failed": {"component", "job", "duration_ms", "error_type"},
    "job.audit_failed": {"component", "job", "error_type"},
}


def _safe_fields(event, fields):
    safe = {}
    for key in _EVENT_FIELDS[event]:
        value = fields.get(key)
        if key == "component" and value in ("api", "scheduler"):
            safe[key] = value
        elif key == "method" and isinstance(value, str) and value in METHODS | {"OTHER"}:
            safe[key] = value
        elif key == "status" and type(value) is int and 100 <= value <= 599:
            safe[key] = value
        elif key == "duration_ms" and type(value) in (float, int) and 0 <= value < 1e12 and math.isfinite(value):
            safe[key] = value
        elif isinstance(value, str):
            pattern = {
                "request_id": r"[a-f0-9]{32}",
                "revision": r"[a-zA-Z0-9_.-]{1,80}",
                "route": r"(?:\[unmatched\]|/[a-zA-Z0-9_{}:./-]{0,255})",
                "job": r"[a-zA-Z_][a-zA-Z0-9_]{0,79}",
                "error_type": r"[a-zA-Z_][a-zA-Z0-9_]{0,79}",
            }.get(key)
            if pattern and re.fullmatch(pattern, value):
                safe[key] = value
    return safe


def emit(event: str, *, level: int = logging.INFO, **fields) -> None:
    """Вызывать только с заранее отобранными техническими полями, без сырых данных."""
    if event not in _EVENT_FIELDS:
        return
    LOG.log(level, json.dumps({
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "service": SERVICE, "level": logging.getLevelName(level), "event": event, **_safe_fields(event, fields),
    }, ensure_ascii=True, separators=(",", ":")))


class OperationalLoggingMiddleware:
    """Один итог запроса: шаблон маршрута, статус, время и серверный UUID."""
    def __init__(self, app, *, error_response=None, component="api"):
        self.app = app
        self.error_response = error_response
        self.component = component

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        request_id = uuid4().hex
        started = perf_counter()
        status = None
        error_type = None

        async def send_with_id(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() != b"x-request-id"]
                message = {**message, "headers": [*headers, (b"x-request-id", request_id.encode("ascii"))]}
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        except Exception as exc:
            # Строка исключения/traceback может содержать SQL, токен или данные заявки.
            error_type = type(exc).__name__
            if status is not None:
                # После начала ответа заменить его нельзя. Не передаём оригинал
                # исключения в серверный журнал.
                raise RuntimeError("response stream interrupted") from None
            if self.error_response:
                response = await self.error_response(Request(scope, receive=receive), exc)
            else:
                response = JSONResponse({"detail": "Внутренняя ошибка сервера"}, 500)
            await response(scope, receive, send_with_id)
        finally:
            route = getattr(scope.get("route"), "path", None) or "[unmatched]"
            method = scope.get("method")
            code = status if status is not None else 500
            fields = {
                "component": self.component, "request_id": request_id,
                "method": method if method in METHODS else "OTHER", "route": route,
                "status": code, "duration_ms": round((perf_counter() - started) * 1000, 3),
            }
            if error_type:
                fields["error_type"] = error_type
            level = logging.ERROR if error_type or code >= 500 else logging.WARNING if code in (401, 403, 413, 429) else logging.INFO
            emit("http.request", level=level, **fields)
