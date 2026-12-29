"""The FastAPI app: the browse, search, scan and settings API, sign-in, and the static PWA.

It is not read-only: it saves documents, files mail and moves Reclaimable's
matches and duplicate files to the Recycle Bin. What it may read, write and open on disk, and the
one module allowed to do each, is set by the hard rules in ``CLAUDE.md``, which
are the single statement of that surface.
Start it with ``python -m app.webapp`` (which picks the bind from the
``remote_access`` setting) or from the tray.
"""

from __future__ import annotations

import logging
import mimetypes
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.responses import Response
from starlette.types import Scope

from app.webapp import auth
from app.webapp.build import BUILD_INFO, STATIC_DIR
from app.webapp.routers import (
    archive,
    archive_v1,
    browse,
    data_structure,
    docs,
    duplicates,
    emails,
    explorer_v1,
    inbox_v1,
    reclaim,
    scans,
    search,
    search_v1,
    settings,
    shortlist,
)
from app.webapp.security_headers import SecurityHeadersMiddleware
from app.webapp.state import EMAILS, LIVE_EMAILS, POOL, REQUEST_STATS, refresh_pool
from src.api.secrets_env import PASSWORD_VAR, get_secret
from src.compression import StreamSafeGZipMiddleware
from src.email.archiver import filed_log
from src.email.live.live_schedule import LiveSchedule
from src.js_bundle import BUNDLE_DIR, JsBundleHost
from src.remote_bind import STATE_NO_PASSWORD
from src.request_timing import RequestTimingMiddleware
from src.scan import scan_runner, store
from src.security_routes import security_router
from src.self_restart import TRAY_RESTART, RestartTarget, restart_router
from src.settings import config
from src.settings.roots import resolve_roots
from src.shell_etag import shell_response
from src.usage_log import usage_router

logger = logging.getLogger(__name__)

# Hash-stamped assets cache for a year: the fleet hash in the URL changes on
# every edit, so a stale copy is never served. Icons and the manifest
# revalidate daily. The shell always revalidates, or it would pin old URLs.
_LONG_CACHE = "public, max-age=31536000, immutable"
_DAY_CACHE = "public, max-age=86400"
_DAILY_SUFFIXES = frozenset({".webmanifest", ".png", ".ico", ".svg"})


# static-mount-exempt: this repo's own static mount; moving it to static_mount.py is its own change
class CachingStaticFiles(StaticFiles):
    """``StaticFiles`` with a per-suffix ``Cache-Control`` and hash-stamped JS imports."""

    def file_response(self, full_path: "os.PathLike[str]", stat_result: os.stat_result, scope: Scope,
                      status_code: int = 200) -> Response:
        path = Path(full_path)
        suffix = path.suffix.lower()
        if suffix == ".js":
            try:
                body = path.read_text(encoding="utf-8")
            except OSError:
                return super().file_response(full_path, stat_result, scope, status_code)
            media_type, _ = mimetypes.guess_type(str(path))
            return Response(BUILD_INFO.stamp_js(body, path), status_code=status_code,
                            media_type=media_type or "text/javascript", headers={"Cache-Control": _LONG_CACHE})
        response = super().file_response(full_path, stat_result, scope, status_code)
        if suffix == ".css":
            response.headers["Cache-Control"] = _LONG_CACHE
        elif suffix in _DAILY_SUFFIXES:
            response.headers["Cache-Control"] = _DAY_CACHE
        return response


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    scan_runner.settle_if_idle()
    filed_log.start()
    refresh_pool(resolve_roots(config.load()["roots"]))
    scheduler = scan_runner.Scheduler()
    scheduler.start()
    live_mail = LiveSchedule(archive_v1.outlook_busy)
    live_mail.start()
    # Bundles on its own thread: a cold build downloads esbuild, so start-up never waits on it
    # and the page loads module by module until it lands.
    app.state.js_bundle.start()
    logger.info("ℹ️ folder-explorer %s up; in-app schedule: %s", BUILD_INFO.git_sha, config.load()["schedule"])
    yield
    scheduler.stop()
    live_mail.stop()
    POOL.close_all()
    EMAILS.close()
    LIVE_EMAILS.close()


def create_app() -> FastAPI:
    app = FastAPI(title="folder-explorer", lifespan=_lifespan, docs_url=None, redoc_url=None)
    # The bundle's cache sits beside the app's other runtime data, never in a code folder.
    app.state.js_bundle = JsBundleHost(STATIC_DIR, store.data_dir() / BUNDLE_DIR, BUILD_INFO.fleet_hash)
    app.include_router(auth.router)
    app.include_router(settings.router)
    app.include_router(browse.router)
    app.include_router(docs.router)
    app.include_router(scans.router)
    app.include_router(search.router)
    app.include_router(search_v1.router)
    app.include_router(search_v1.mail_router)
    app.include_router(search_v1.folders_router)
    app.include_router(archive_v1.router)
    app.include_router(inbox_v1.router)
    app.include_router(explorer_v1.router)
    app.include_router(emails.router)
    app.include_router(archive.router)
    app.include_router(shortlist.router)
    app.include_router(reclaim.router)
    app.include_router(duplicates.router)
    app.include_router(data_structure.router)
    # Local-only view/tap log, under the same sign-in rule as every other route.
    app.include_router(usage_router(store.data_dir() / store.USAGE_DB))
    # The build readout's restart sheet runs this repo's own `tray.bat --restart`; SignInMiddleware
    # already gates every /api route, so the router's guard has nothing left to add.
    app.include_router(restart_router(
        targets=[RestartTarget("app", "Restart app", TRAY_RESTART)],
        status_dir=store.data_dir() / "restart",
        guard=lambda: None,
        startup_target="app",
    ))
    # Settings' Set password sheet, behind the same SignInMiddleware gate. Each login reads the stored hash, so only
    # a process that started on loopback for want of a password needs a restart to open to other devices.
    app.include_router(security_router(
        guard=lambda: None,
        restart_needed=lambda: settings.effective_state() == STATE_NO_PASSWORD,
        legacy=lambda: get_secret(PASSWORD_VAR),
    ))

    def shell(request: Request, page: str) -> Response:
        # The shell revalidates on every launch; an unchanged build answers with no body.
        return shell_response(request, BUILD_INFO.stamp_html((STATIC_DIR / page).read_text(encoding="utf-8")))

    @app.get("/", include_in_schema=False)
    def index(request: Request) -> Response:
        # The main page runs on the module bundle once it is built, and its ETag changes then.
        host: JsBundleHost = request.app.state.js_bundle
        if host.bundle is not None:
            BUILD_INFO.add_assets(f"{BUNDLE_DIR}/{name}" for name in host.bundle.files if name.endswith(".js"))
        html = BUILD_INFO.stamp_html(host.render_shell((STATIC_DIR / "index.html").read_text(encoding="utf-8")))
        return shell_response(request, html)

    # Registered before the static mount, which would otherwise answer /static/js-bundle/*.
    @app.get(f"/static/{BUNDLE_DIR}/{{name}}", include_in_schema=False)
    def js_bundle_file(request: Request, name: str) -> Response:
        hit = request.app.state.js_bundle.file(name)
        if hit is None:
            return Response(status_code=404)
        return Response(hit[0], media_type=hit[1], headers={"Cache-Control": _LONG_CACHE})

    @app.get("/doc", include_in_schema=False)
    def doc_page(request: Request) -> Response:
        """The document window's shell; it holds no document, which the page fetches by id after sign-in."""
        return shell(request, "doc.html")

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon() -> FileResponse:
        return FileResponse(STATIC_DIR / "icons" / "favicon.ico", headers={"Cache-Control": _DAY_CACHE})

    app.mount("/static", CachingStaticFiles(directory=str(STATIC_DIR)), name="static")
    app.add_middleware(auth.SignInMiddleware)
    # Outside the gate, so a refused request is timed too: Server-Timing on every /api answer and a log line for a slow one.
    app.add_middleware(RequestTimingMiddleware, stats=REQUEST_STATS, long_polls=archive.LONG_POLLS)
    # Outside the gate and the timing layer: a 401 from the gate passes through unchanged.
    app.add_middleware(StreamSafeGZipMiddleware, bypass_paths=())
    # Added last, so it is the outermost layer: the gate's own 401 and 403 carry the headers too.
    app.add_middleware(SecurityHeadersMiddleware)
    return app


app = create_app()
