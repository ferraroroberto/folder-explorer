"""Sign-in for callers on other devices: password -> bearer token, loopback exempt (the fleet rule, ``src/remote_bind.py``).

A request from this PC (loopback, or the PC's own tailnet or LAN address) always passes. A request from any other
device must carry ``Authorization: Bearer <token>``; the page gets the token
by posting the password to ``/api/login`` through the vendored sign-in sheet.
The page shells (``/`` and the document window ``/doc``), static assets, ``/healthz`` and ``/api/version`` stay open so
the sheet and the build line can render before sign-in.

No API request from an opaque origin passes, from this PC or any other
(``Origin: null``, or a cross-site no-cors fetch): that is what a page in a
sandboxed frame sends (the HTML viewer draws a file's page in one, scripts
on), and the loopback exemption must not hand it the API. A page on another
site may navigate to the app but never send it a request that changes
something.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Any, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.webapp.bind import CERT_DIR, cert_host
from src import password
from src.api.secret_compare import secrets_equal
from src.api.secrets_env import (
    PASSWORD_VAR,
    TELEGRAM_CHAT_VAR,
    TELEGRAM_TOKEN_VAR,
    TOKEN_VAR,
    get_secret,
)
from src.api.this_pc import is_local_address
from src.local_caller import forwarded_by_proxy, is_local_caller
from src.login_alert import build_login_alert
from src.login_lockout import LoginLockout, retry_after_header
from src.notify import Notifier, TelegramConfig, build_notifier
from src.safe_files.safe_body import limited_json

#: A sign-in body holds one password.
MAX_LOGIN_BYTES = 16 * 1024

logger = logging.getLogger(__name__)

_OPEN_EXACT = frozenset({"/", "/doc", "/healthz", "/api/login", "/api/version", "/favicon.ico", "/manifest.webmanifest"})
_OPEN_PREFIXES = ("/static/",)

router = APIRouter()


def _client(scope_or_request: Any) -> str:
    client = scope_or_request.client if hasattr(scope_or_request, "client") else scope_or_request.get("client")
    if client is None:
        return ""
    return client.host if hasattr(client, "host") else str(client[0])


@lru_cache(maxsize=1)
def this_pc_names() -> frozenset[str]:
    """The names a request may give for this PC: ``localhost``, the computer's name, and the certificate's name.

    Read once per process: a new certificate only takes effect when the server restarts anyway.
    """
    names = {"localhost", socket.gethostname().lower()}
    cert = CERT_DIR / "cert.pem"
    issued = cert_host(cert) if cert.is_file() else None
    if issued:
        names.update({issued.lower(), issued.split(".", 1)[0].lower()})
    return frozenset(names)


def _named_host(scope_or_request: Any) -> str:
    """The host the request names (its ``Host`` header without the port), lower-cased; empty when it names none."""
    scope = scope_or_request.scope if hasattr(scope_or_request, "scope") else scope_or_request
    raw = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1").strip().lower()
    if raw.startswith("["):
        return raw[1:raw.find("]")] if "]" in raw else raw
    return (raw.rsplit(":", 1)[0] if raw.count(":") == 1 else raw).rstrip(".")


def _names_this_pc(named: str) -> bool:
    # A bare address always means that address, so only a name can point somewhere it should not; a client that
    # names no host at all is not a browser page.
    if not named:
        return True
    try:
        ipaddress.ip_address(named.split("%", 1)[0])
    except ValueError:
        return named in this_pc_names()
    return True


def _peer_is_this_pc(scope_or_request: Any) -> bool:
    """Whether the socket's peer is this machine and no proxy or tunnel forwarded the request.

    ``is_local_caller`` answers for loopback. The app also binds the tailnet directly, so the PC opening it through
    its own tailnet or LAN address arrives from that address, not from loopback; that is this PC too, unless a proxy
    header says the peer is a hop for some other caller.
    """
    scope = scope_or_request.scope if hasattr(scope_or_request, "scope") else scope_or_request
    headers = Headers(scope=scope)
    peer = _client(scope_or_request)
    if forwarded_by_proxy(headers):
        return False
    return is_local_caller(peer, headers) or is_local_address(peer)


def is_pc_itself(scope_or_request: Any) -> bool:
    """True for a caller on this PC: it needs no token and is never locked out.

    The app binds the tailnet directly (no tunnel in front), so a socket whose
    peer is loopback or one of this machine's own addresses (the PC opening the
    app through its tailnet name) is this machine. A page loaded under some
    other site's name can still reach loopback, so the request must also name
    this PC: an address, ``localhost``, the computer's name or the certificate's.
    """
    if not _peer_is_this_pc(scope_or_request):
        return False
    named = _named_host(scope_or_request)
    if _names_this_pc(named):
        return True
    logger.info("ℹ️ a request from this PC named %s, not this PC; it signs in like another device", named)
    return False


def require_this_pc(request: Request) -> None:
    """The dependency of a PC-only route: 403 for a caller on any other device."""
    if not is_pc_itself(request):
        raise HTTPException(status_code=403, detail="this works on the PC only")


def token_ok(presented: str) -> bool:
    return secrets_equal(presented, get_secret(TOKEN_VAR))


def _framed_page_mark(scope: Scope) -> Optional[str]:
    """The header that shows an API request came from an opaque origin (the HTML viewer's sandboxed frame), or None.

    A CORS request from one says ``Origin: null``; a no-cors one (an ``<img>``, a ``fetch`` in no-cors mode) carries no
    Origin, but the browser marks it ``Sec-Fetch-Site: cross-site``. The app's own page sends neither, a top-level
    navigation stays allowed, and clients that aren't browsers send no such header.
    """
    if not str(scope.get("path", "")).startswith("/api/"):
        return None
    headers = dict(scope.get("headers") or [])
    if headers.get(b"origin", b"").strip().lower() == b"null":
        return "Origin: null"
    if headers.get(b"sec-fetch-site", b"").lower() == b"cross-site" and headers.get(b"sec-fetch-mode", b"").lower() != b"navigate":
        return "Sec-Fetch-Site: cross-site"
    return None


_READ_ONLY_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _other_site_mark(scope: Scope) -> Optional[str]:
    """The method of an API request another site's page sent that would change something, or None.

    The browser marks every request a page on another site starts ``Sec-Fetch-Site: cross-site``, a top-level
    navigation included. Such a page may still open a link into the app, but only the app's own page (same-origin) and
    clients that aren't browsers (no such header) may change anything, since a caller on this PC needs no token.
    """
    if not str(scope.get("path", "")).startswith("/api/"):
        return None
    method = str(scope.get("method", "GET")).upper()
    if method in _READ_ONLY_METHODS:
        return None
    headers = dict(scope.get("headers") or [])
    return method if headers.get(b"sec-fetch-site", b"").lower() == b"cross-site" else None


class SignInMiddleware:
    """Plain ASGI gate (not ``BaseHTTPMiddleware``, which re-chunks every body)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        mark = _framed_page_mark(scope) if scope["type"] == "http" else None
        if mark is not None:
            logger.info("ℹ️ refused an API request from a sandboxed page (%s): %s", mark, scope.get("path", ""))
            refused = JSONResponse({"detail": "a page shown in the viewer cannot call the app", "reason": "framed_page"},
                                   status_code=403)
            await refused(scope, receive, send)
            return
        method = _other_site_mark(scope) if scope["type"] == "http" else None
        if method is not None:
            logger.info("ℹ️ refused a %s from another site's page: %s", method, scope.get("path", ""))
            refused = JSONResponse({"detail": "a page on another site can only open the app", "reason": "other_site"},
                                   status_code=403)
            await refused(scope, receive, send)
            return
        if scope["type"] != "http" or self._allowed(scope):
            await self.app(scope, receive, send)
            return
        response = JSONResponse({"detail": "sign in required"}, status_code=401,
                                headers={"WWW-Authenticate": 'Bearer realm="folder-explorer"'})
        await response(scope, receive, send)

    def _allowed(self, scope: Scope) -> bool:
        if is_pc_itself(scope):
            # security-exempt: __call__ has already refused a cross-site unsafe method (_other_site_mark) and an opaque origin, so this admits this PC's own pages and scripts
            return True
        path = scope.get("path", "")
        if path in _OPEN_EXACT or path.startswith(_OPEN_PREFIXES):
            return True
        headers = dict(scope.get("headers") or [])
        auth = headers.get(b"authorization", b"").decode("latin-1")
        return auth.lower().startswith("bearer ") and token_ok(auth[7:].strip())


APP_NAME = "folder-explorer"


def alert_notifier() -> Notifier | None:
    """The ``coding alerts`` Telegram notifier from ``.env``, or None when the bot or the chat is not set."""
    token, chat = get_secret(TELEGRAM_TOKEN_VAR), get_secret(TELEGRAM_CHAT_VAR)
    if not (token and chat):
        return None
    return build_notifier("telegram", TelegramConfig(token, chat))


def make_lockout(clock: Callable[[], float] = time.monotonic) -> LoginLockout:
    # Late-bound, so a test can replace alert_notifier; .env is read per alert either way.
    return LoginLockout(on_alert=build_login_alert(APP_NAME, lambda: alert_notifier()), clock=clock)


_lockout = make_lockout()


@router.post("/api/login")
async def login(request: Request) -> Any:
    client = _client(request) or "?"
    legacy, token = get_secret(PASSWORD_VAR), get_secret(TOKEN_VAR)
    if not password.is_configured(legacy=legacy) or not token:
        logger.info("ℹ️ sign-in attempt from %s, but no password or token is set", client)
        raise HTTPException(status_code=503, detail="password sign-in is not set up")
    exempt = is_pc_itself(request)
    wait = 0.0 if exempt else _lockout.retry_after(client)
    if wait > 0:
        return JSONResponse({"detail": "too many attempts"}, status_code=429, headers=retry_after_header(wait))
    try:
        body = await limited_json(request, MAX_LOGIN_BYTES)
    except ValueError:
        body = {}
    presented = str(body.get("password") or "") if isinstance(body, dict) else ""
    if not password.check_password(presented, legacy=legacy):
        if not exempt:
            _lockout.record_failure(client)
        logger.warning("⚠️ failed sign-in from %s", client)
        raise HTTPException(status_code=401, detail="wrong password")
    _lockout.reset(client)
    logger.info("✅ sign-in from %s", client)
    return {"token": token}
