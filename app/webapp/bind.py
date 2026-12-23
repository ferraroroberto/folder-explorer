"""Where the webapp listens: ``src/remote_bind.py`` (vendored) decides, this module feeds it this app's inputs.

The rule is the fleet's, in the vendored component: ``remote_access`` (on unless
``config.json`` turns it off) with an app password and token set binds every
interface over HTTPS, using the tailnet certificate when one is in
``webapp/certificates/`` and a self-signed one it makes there otherwise; with no
password it stays on loopback over HTTP. Callers other than this PC sign in.
What stays here is what only this app knows: the port and the password, and the
name a window on this PC opens the page by.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from src import password
from src.api.secrets_env import PASSWORD_VAR, TOKEN_VAR, get_secret
from src.remote_bind import CERT_DIR, STATE_TAILNET, Bind, remote_access_enabled
from src.remote_bind import resolve_bind as resolve_fleet_bind


def password_set() -> bool:
    """True when a sign-in password and the token the page keeps after it are both stored."""
    return bool(password.is_configured(legacy=get_secret(PASSWORD_VAR)) and get_secret(TOKEN_VAR))


def resolve_bind(cfg: dict[str, Any], cert_dir: Path = CERT_DIR) -> Bind:
    """The bind this app's config and stored password give, made by the fleet rule."""
    return resolve_fleet_bind(int(cfg["port"]), remote_access=remote_access_enabled(cfg), password_set=password_set(),
                              cert_dir=cert_dir)


def cert_host(cert: Path) -> Optional[str]:
    """The DNS name the certificate is issued for (the tailnet name), or None when it can't be read or names none."""
    from cryptography import x509  # noqa: PLC0415 - only a certificate read needs it

    try:
        parsed = x509.load_pem_x509_certificate(cert.read_bytes())
        names = parsed.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(x509.DNSName)
    except (OSError, ValueError, x509.ExtensionNotFound):
        return None
    return next((n for n in names if ".ts.net" in n), names[0] if names else None)


def page_base(cfg: dict[str, Any], cert_dir: Path = CERT_DIR) -> str:
    """Where a browser window on this PC opens the app: the tailnet certificate's own name over HTTPS, so the page is trusted; else the bind's loopback address."""
    bind = resolve_bind(cfg, cert_dir)
    host = cert_host(bind.cert) if bind.cert and bind.state == STATE_TAILNET else None
    return "https://%s:%d" % (host, bind.port) if host else bind.local_url
