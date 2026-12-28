"""Ограничения до выполнения SQL/разбора тела запроса."""
from urllib.parse import parse_qsl

from pydantic import BaseModel as PydanticModel, ConfigDict
from starlette.responses import JSONResponse


class InputModel(PydanticModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_max_length=2000)


class RequestLimitsMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)
        query = scope.get("query_string", b"")
        try:
            if len(query) > 8192:
                raise ValueError()
            for name, value in parse_qsl(query.decode("ascii"), keep_blank_values=True, max_num_fields=100):
                bounds = {"limit": (1, 100), "size": (1, 100), "page_size": (1, 100),
                          "page": (1, 1000), "offset": (0, 100000)}
                if name in bounds:
                    low, high = bounds[name]
                    if not low <= int(value) <= high:
                        raise ValueError()
                elif len(value) > 2000:
                    raise ValueError()
        except (ValueError, UnicodeError):
            return await JSONResponse({"detail": "Недопустимый размер или параметры страницы"}, 422)(scope, receive, send)
        headers = dict(scope.get("headers", []))
        maximum = 50 * 1024 * 1024 if headers.get(b"content-type", b"").startswith(b"multipart/form-data") else 2 * 1024 * 1024
        try:
            length = int(headers.get(b"content-length", b"0"))
            if not 0 <= length <= maximum:
                raise ValueError()
        except ValueError:
            return await JSONResponse({"detail": "Тело запроса слишком велико"}, 413)(scope, receive, send)
        if scope["method"] in ("POST", "PUT", "PATCH", "DELETE"):
            # Буфер ограничен даже для chunked-запросов без Content-Length.
            chunks = []
            size = 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                size += len(chunk)
                if size > maximum:
                    return await JSONResponse({"detail": "Тело запроса слишком велико"}, 413)(scope, receive, send)
                chunks.append(chunk)
                if not message.get("more_body", False):
                    break
            async def replay():
                if chunks:
                    chunk = b"".join(chunks)
                    chunks.clear()
                    return {"type": "http.request", "body": chunk, "more_body": False}
                return await receive()
            return await self.app(scope, replay, send)
        return await self.app(scope, receive, send)
