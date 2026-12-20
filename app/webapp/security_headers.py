"""The response headers every answer of the app carries: no framing by another site, no MIME sniffing, no cross-site referrer.

Plain ASGI (not ``BaseHTTPMiddleware``, which re-chunks every body), so a streamed file passes through untouched.
A header a route already set stays: the document reader's image answers send their own ``nosniff``.
"""

from __future__ import annotations

from starlette.types import ASGIApp, Message, Receive, Scope, Send

# Every frame in the app is a ``srcdoc`` of its own page, so only this origin may ever frame a page.
# `same-origin`, not `no-referrer`: that policy turns a form post's Origin into "null", which the sign-in gate refuses.
SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-frame-options", b"SAMEORIGIN"),
    (b"content-security-policy", b"frame-ancestors 'self'"),
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
)


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                present = {name.lower() for name, _ in headers}
                headers.extend(pair for pair in SECURITY_HEADERS if pair[0] not in present)
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)
