"""The webapp process the tray owns: probe, spawn, stop.

``spawn()`` starts ``python -m app.webapp`` from this venv. The bind
(loopback HTTP or tailnet HTTPS) is read from config at every spawn, so a
restart picks up a changed ``remote_access`` setting. ``stop()`` only stops a process this manager
spawned; ``stop_adopted()`` ends one it did not, by the restart recipe's ownership rule. The child writes its log to ``webapp.log`` in the runtime-data
folder: a ``pythonw`` tray has no console to inherit.
"""

from __future__ import annotations

import logging
import socket
import subprocess
import sys
from typing import IO, Optional

import requests

from app.tray.single_instance import cross_process_lock
from app.webapp.bind import resolve_bind
from scripts import standalone_restart
from src.no_window import NO_WINDOW
from src.pooled_http import build_session, pooled_request
from src.scan import store
from src.settings import config
from src.settings.config import PROJECT_ROOT
from src.windows.child import child_env

logger = logging.getLogger(__name__)

_PROBE_TIMEOUT_S = 2.0
_STOP_WAIT_S = 10.0
# The log restarts empty past this size at the next spawn.
_LOG_MAX_BYTES = 5_000_000

# The probe goes to 127.0.0.1, which the tailnet certificate does not name,
# so it checks liveness without verifying the certificate.
_SESSION = build_session(pool_size=2)
# security-exempt: this app's own server on 127.0.0.1, whose certificate names the tailnet host
_SESSION.verify = False
# Off the environment: a CA bundle there overrides verify=False, and a proxy cannot reach loopback.
_SESSION.trust_env = False
try:
    import urllib3

    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except ImportError:
    pass


class WebappManager:
    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen[bytes]] = None
        self._log: Optional[IO[bytes]] = None

    @property
    def port(self) -> int:
        return int(config.load()["port"])

    @property
    def url(self) -> str:
        return resolve_bind(config.load()).local_url + "/"

    def healthy(self) -> bool:
        """``/healthz`` answers 200 over either scheme."""
        for scheme in ("https", "http"):
            try:
                # security-exempt: a literal loopback address, the configured port and a literal path; nothing from a request or a page reaches the URL
                r = pooled_request("GET", "%s://127.0.0.1:%d/healthz" % (scheme, self.port), timeout=_PROBE_TIMEOUT_S,
                                   session=_SESSION)
                if r.status_code == 200:
                    return True
            except requests.RequestException:
                continue
        return False

    def port_in_use(self) -> bool:
        """True when something accepts a connection on the webapp's loopback port, answering or not."""
        try:
            with socket.create_connection(("127.0.0.1", self.port), timeout=_PROBE_TIMEOUT_S):
                return True
        except OSError:
            return False

    def spawn(self) -> int:
        """Start ``python -m app.webapp`` and return its pid without waiting for readiness.

        Readiness is the watchdog probe's job: a wait that times out would drop the pid of a child still booting.
        """
        with cross_process_lock(r"Global\folder-explorer-webapp-start-%d" % self.port):
            return self._spawn()

    def _spawn(self) -> int:
        # A respawn comes with no stop() first, and Windows cannot unlink a log still open here.
        if self._log is not None:
            self._log.close()
            self._log = None
        log_path = store.data_dir() / "webapp.log"
        if log_path.exists() and log_path.stat().st_size > _LOG_MAX_BYTES:
            log_path.unlink()
        self._log = open(log_path, "ab")
        # The webapp child is a console program; under the pythonw tray it
        # would otherwise flash a console window.
        flags = NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "app.webapp"], cwd=str(PROJECT_ROOT), env=child_env(),
            stdin=subprocess.DEVNULL, stdout=self._log, stderr=subprocess.STDOUT, creationflags=flags,
        )
        logger.info("🚀 webapp spawned, pid %d", self._proc.pid)
        return self._proc.pid

    def stop_adopted(self) -> None:
        """End a server on the port that this manager did not spawn, only if it runs from this checkout's ``.venv``."""
        standalone_restart.stop_server()

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=_STOP_WAIT_S)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except OSError as exc:
                # A process already gone, or a handle gone bad: the restart must still launch.
                logger.warning("⚠️ webapp pid %d could not be stopped: %s", proc.pid, exc)
        if self._log is not None:
            self._log.close()
            self._log = None
