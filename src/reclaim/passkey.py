"""The passkey another device proves itself with before it may move anything (adapted from app-launcher's gate).

A device is enrolled only inside a short window opened on this PC. Each move
then needs a fresh assertion over a one-time challenge bound to the exact items
asked for, so an assertion can never be replayed or used for other items. Only
public keys are stored (``passkeys.json`` in the runtime-data folder).
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import logging
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from src.files.atomic_write import atomic_write_text
from src.runtime_data import runtime_data_dir

logger = logging.getLogger(__name__)

# How long the PC's window stays open, and how long a ceremony may take once started.
WINDOW_S = 300.0
CHALLENGE_TTL_S = 120.0
MAX_DEVICES = 8

_USER_ID = b"folder-explorer-owner"
_USER_NAME = "folder-explorer"


def available() -> bool:
    """Whether the ``webauthn`` package is installed here."""
    return importlib.util.find_spec("webauthn") is not None


@dataclass(frozen=True)
class RelyingParty:
    rp_id: str  # the certificate's host name
    origin: str  # https://host:port, as the browser reports it


def digest(keys: list[list[object]]) -> str:
    """One name for a set of items, whatever their order."""
    ordered = sorted(json.dumps(k) for k in keys)
    return hashlib.sha256("\n".join(ordered).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _Pending:
    challenge: bytes
    bound: str  # the device label while enrolling, the items' digest while asserting
    at: float


class PasskeyGate:
    """The enrolled devices, the enrolment window and the one pending ceremony of each kind."""

    def __init__(self, path: Optional[Path] = None, clock: Callable[[], float] = time.monotonic) -> None:
        self._path = path
        self._clock = clock
        self._lock = threading.Lock()
        self._until = 0.0
        self._enrolling: Optional[_Pending] = None
        self._asserting: Optional[_Pending] = None

    # ------------------------------------------------------------ the devices

    def _file(self) -> Path:
        return self._path or runtime_data_dir("folder-explorer", create=True) / "passkeys.json"

    def _load(self) -> list[dict[str, Any]]:
        try:
            return list(json.loads(self._file().read_text(encoding="utf-8"))["devices"])
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("⚠️ passkey: the device list could not be read, so no device is trusted: %s", exc)
            return []

    def _save(self, devices: list[dict[str, Any]]) -> None:
        atomic_write_text(self._file(), json.dumps({"devices": devices}, indent=2) + "\n")

    def devices(self) -> list[dict[str, Any]]:
        """The enrolled devices, without key material."""
        return [{k: d.get(k) for k in ("id", "label", "added_at", "last_used")} for d in self._load()]

    def remove(self, device_id: str) -> bool:
        with self._lock:
            devices = self._load()
            kept = [d for d in devices if d.get("id") != device_id]
            if len(kept) == len(devices):
                return False
            self._save(kept)
        logger.info("ℹ️ passkey: a device was removed")
        return True

    # ------------------------------------------------------------- enrolment

    def open_window(self) -> None:
        with self._lock:
            self._until = self._clock() + WINDOW_S
        logger.info("ℹ️ passkey: enrolment window open for %d s", WINDOW_S)

    def window_left(self) -> int:
        with self._lock:
            return max(0, int(self._until - self._clock()))

    def begin_enrolment(self, rp: RelyingParty, label: str) -> dict[str, Any]:
        from webauthn import (
            base64url_to_bytes,
            generate_registration_options,
            options_to_json,
        )
        from webauthn.helpers.structs import (
            AuthenticatorAttachment,
            AuthenticatorSelectionCriteria,
            PublicKeyCredentialDescriptor,
            ResidentKeyRequirement,
            UserVerificationRequirement,
        )

        if not self.window_left():
            raise PermissionError("the enrolment window is closed: open it in Settings on the PC")
        devices = self._load()
        if len(devices) >= MAX_DEVICES:
            raise PermissionError("%d devices are enrolled already: remove one on the PC first" % MAX_DEVICES)
        options = generate_registration_options(
            rp_id=rp.rp_id, rp_name="Folder explorer", user_id=_USER_ID, user_name=_USER_NAME, user_display_name=label,
            authenticator_selection=AuthenticatorSelectionCriteria(
                authenticator_attachment=AuthenticatorAttachment.PLATFORM, resident_key=ResidentKeyRequirement.PREFERRED,
                user_verification=UserVerificationRequirement.REQUIRED),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(d["credential_id"])) for d in devices],
        )
        with self._lock:
            self._enrolling = _Pending(options.challenge, label, self._clock())
        return json.loads(options_to_json(options))

    def finish_enrolment(self, rp: RelyingParty, credential: dict[str, Any]) -> dict[str, Any]:
        from webauthn import verify_registration_response
        from webauthn.helpers import bytes_to_base64url

        with self._lock:
            pending, self._enrolling = self._enrolling, None
        if pending is None or self._clock() - pending.at > CHALLENGE_TTL_S:
            raise PermissionError("the enrolment took too long: start it again")
        if not self.window_left():
            raise PermissionError("the enrolment window closed: open it again on the PC")
        verified = _verify(lambda: verify_registration_response(
            credential=credential, expected_challenge=pending.challenge, expected_rp_id=rp.rp_id, expected_origin=rp.origin,
            require_user_verification=True))
        device = {"id": secrets.token_hex(8), "label": pending.bound, "credential_id": bytes_to_base64url(verified.credential_id),
                  "public_key": bytes_to_base64url(verified.credential_public_key), "sign_count": verified.sign_count,
                  "added_at": datetime.now().isoformat(timespec="seconds"), "last_used": None}
        with self._lock:
            self._save(self._load() + [device])
            self._until = 0.0  # one device per window
        logger.info("✅ passkey: a device was enrolled")
        return {"id": device["id"], "label": device["label"]}

    # ------------------------------------------------------------- assertions

    def begin_assertion(self, rp: RelyingParty, items_digest: str) -> dict[str, Any]:
        from webauthn import (
            base64url_to_bytes,
            generate_authentication_options,
            options_to_json,
        )
        from webauthn.helpers.structs import (
            PublicKeyCredentialDescriptor,
            UserVerificationRequirement,
        )

        devices = self._load()
        if not devices:
            raise PermissionError("no passkey is enrolled: add this device in Settings")
        options = generate_authentication_options(
            rp_id=rp.rp_id, user_verification=UserVerificationRequirement.REQUIRED,
            allow_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(d["credential_id"])) for d in devices])
        with self._lock:
            self._asserting = _Pending(options.challenge, items_digest, self._clock())
        return json.loads(options_to_json(options))

    def check_assertion(self, rp: RelyingParty, credential: Any, items_digest: str) -> None:
        """Raise ``PermissionError`` unless ``credential`` is a fresh assertion for exactly these items; spends the challenge."""
        from webauthn import base64url_to_bytes, verify_authentication_response

        with self._lock:
            pending, self._asserting = self._asserting, None
        if pending is None or self._clock() - pending.at > CHALLENGE_TTL_S:
            raise PermissionError("the passkey check expired: start the move again")
        if pending.bound != items_digest:
            raise PermissionError("the passkey check was for other items: start the move again")
        presented = credential.get("id") if isinstance(credential, dict) else None
        with self._lock:
            devices = self._load()
            match = next((d for d in devices if d.get("credential_id") == presented), None)
            if match is None:
                raise PermissionError("that passkey is not enrolled here")
            verified = _verify(lambda: verify_authentication_response(
                credential=credential, expected_challenge=pending.challenge, expected_rp_id=rp.rp_id, expected_origin=rp.origin,
                credential_public_key=base64url_to_bytes(match["public_key"]),
                credential_current_sign_count=int(match.get("sign_count") or 0), require_user_verification=True))
            match["sign_count"] = verified.new_sign_count
            match["last_used"] = datetime.now().isoformat(timespec="seconds")
            self._save(devices)


def _verify(call: Callable[[], Any]) -> Any:
    """The library's verification, every way it can reject an answer made one refusal."""
    try:
        return call()
    except Exception as exc:  # noqa: BLE001 -- a malformed or forged answer raises many types; none may pass
        logger.warning("⚠️ passkey: an answer did not verify: %s", exc)
        raise PermissionError("the passkey answer did not verify") from exc
