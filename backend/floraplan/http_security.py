"""ASGI security headers (Starlette, no extra dependency)."""
import re
import secrets
from fastapi.openapi.docs import get_swagger_ui_html
from starlette.datastructures import MutableHeaders
from starlette.responses import HTMLResponse

DEFAULT_CSP = ("default-src 'self'; img-src 'self' data: https:; script-src 'self'; "
               "style-src 'self' 'unsafe-inline'; object-src 'none'; base-uri 'self'; "
               "frame-ancestors 'none'")
HSTS = "max-age=31536000; includeSubDomains"


class SecurityHeadersMiddleware:
    """Use the ASGI scheme (already processed by the trusted Uvicorn proxy middleware).
    Never interpret an arbitrary request's X-Forwarded-Proto here. Existing route policies win.
    """
    def __init__(self, app, *, csp: str = DEFAULT_CSP, hsts_enabled: bool = False):
        if not csp.strip() or any(ord(c) < 32 or ord(c) > 126 for c in csp):
            raise ValueError("CSP must be a nonempty printable ASCII HTTP header")
        self.app, self.csp, self.hsts_enabled = app, csp, hsts_enabled

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        async def secured(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("X-Frame-Options", "DENY")
                headers.setdefault("Referrer-Policy", "same-origin")
                headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
                headers.setdefault("Content-Security-Policy", self.csp)
                if self.hsts_enabled and scope.get("scheme") == "https":
                    headers.setdefault("Strict-Transport-Security", HSTS)
            await send(message)
        await self.app(scope, receive, secured)


def swagger_response(*, openapi_url: str, title: str) -> HTMLResponse:
    """Swagger's existing CDN assets + a per-response nonce for its inline bootstrap only.
    SPA and other endpoints keep DEFAULT_CSP; no unsafe-inline scripting on docs either.
    """
    nonce = secrets.token_urlsafe(24)
    html = get_swagger_ui_html(openapi_url=openapi_url, title=title)
    body = html.body.decode("utf-8").replace("<script>", f'<script nonce="{nonce}">')
    policy = DEFAULT_CSP.replace("script-src 'self'", f"script-src 'self' https://cdn.jsdelivr.net 'nonce-{nonce}'")
    policy = policy.replace("style-src 'self' 'unsafe-inline'", "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net")
    return HTMLResponse(body, headers={"Content-Security-Policy": policy, "Cache-Control": "no-store"})


def revision() -> str | None:
    """Public Git SHA only; never expose arbitrary environment values or secrets."""
    import os
    value = os.getenv("APP_REVISION") or os.getenv("RENDER_GIT_COMMIT") or ""
    return value.lower() if re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", value) else None
