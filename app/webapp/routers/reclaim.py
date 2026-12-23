"""Reclaimable: the rules' matches, the move to the Recycle Bin, and the passkey another device proves itself with.

A match is named by rule, root, scan id, kind and item id, never by a client
path. This PC moves with no passkey. Any other device must be signed in and,
for each move, answer a fresh passkey check bound to the exact items.
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import ExitStack
from typing import Any, Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request

from app.webapp.auth import is_pc_itself, require_this_pc
from app.webapp.bind import CERT_DIR, cert_host
from app.webapp.state import POOL, ScanChanged, refresh_pool, scanned_item_path
from src.reclaim import find, move, passkey, rules
from src.scan import store
from src.scan.scan_lock import ScanBusy
from src.settings import config
from src.settings.roots import Root, onedrive_folders, resolve_roots
from src.windows import desktop

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")

GATE = passkey.PasskeyGate()


def _roots() -> list[Root]:
    return resolve_roots(config.load()["roots"])


def _json_only(request: Request) -> None:
    """Refuse a POST not typed as JSON.

    A page of another origin on this PC passes the sign-in gate's other-site rule (another port is the same site), and
    this PC needs no token. A JSON request from it must be preflighted, which the app never answers.
    """
    if not request.headers.get("content-type", "").lower().startswith("application/json"):
        raise HTTPException(status_code=415, detail="send JSON")


# Every POST that changes or reads files takes this: here and in Duplicates.
JSON_ONLY = Depends(_json_only)


def relying_party(request: Request) -> Optional[passkey.RelyingParty]:
    """The name a passkey is tied to: the certificate's host over HTTPS on this server's port; None without one."""
    cert = CERT_DIR / "cert.pem"
    host = cert_host(cert) if cert.is_file() else None
    server = request.scope.get("server")
    if not host or request.url.scheme != "https" or not server:
        return None
    port = server[1]
    return passkey.RelyingParty(host.lower(), "https://%s%s" % (host.lower(), "" if port == 443 else ":%d" % port))


def _passkey_problem(request: Request) -> str:
    """Why a passkey cannot work for this caller at all, or an empty string."""
    if not passkey.available():
        return "the webauthn package is not installed on the PC (run setup.bat there)"
    rp = relying_party(request)
    if rp is None:
        return "a passkey needs remote access over HTTPS with its certificate"
    if request.url.hostname != rp.rp_id:
        return "open the app as " + rp.origin + " to use a passkey"
    return ""


def how_to_move(request: Request) -> dict[str, str]:
    """``{mode, reason}``: ``pc`` moves at once, ``passkey`` asks for one, ``off`` says why it cannot."""
    if desktop.desktop_off():
        return {"mode": "off", "reason": "Moving is off for this instance"}
    if is_pc_itself(request):
        return {"mode": "pc", "reason": ""}
    problem = _passkey_problem(request)
    if problem:
        return {"mode": "off", "reason": "From this device, " + problem}
    if not GATE.devices():
        return {"mode": "off", "reason": "To move from this device, add a passkey for it in Settings, under Remote access"}
    return {"mode": "passkey", "reason": ""}


@router.get("/reclaim")
def reclaimable(request: Request) -> dict[str, Any]:
    """Every rule's matches across the roots with a finished scan, from their indexes alone."""
    roots = _roots()
    opened = []
    for root in roots:
        scan = store.current_index(root.key)
        if scan is not None:
            opened.append((root, POOL.get(store.index_dir() / scan["index_file"]), scan["id"]))
    started = time.perf_counter()
    with ExitStack() as stack:
        for _, (_, lock), _ in opened:
            stack.enter_context(lock)
        matches = find.find([(root, index) for root, (index, _), _ in opened], time.time(), onedrive_folders())
    body = find.listing(matches)
    scans = {root.key: scan_id for root, _, scan_id in opened}
    for rule in body["rules"]:
        for match in rule["matches"]:
            match["scan_id"] = scans[match["root"]]
    logger.info("ℹ️ reclaim: %d match(es) in %.0f ms", len(matches), (time.perf_counter() - started) * 1000)
    return {**body, "move": how_to_move(request), "scanned_roots": len(opened)}


def _int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _items(body: dict[str, Any]) -> list[move.Item]:
    raw = body.get("items")
    if not isinstance(raw, list) or not raw or len(raw) > find.MAX_MATCHES:
        raise HTTPException(status_code=400, detail="name 1 to %d items" % find.MAX_MATCHES)
    items = []
    for row in raw:
        if not (isinstance(row, dict) and row.get("rule") in rules.BY_KEY and row.get("kind") in ("folder", "file")
                and _int(row.get("id")) and _int(row.get("scan_id"))):
            raise HTTPException(status_code=400, detail="not an item")
        if rules.BY_KEY[row["rule"]].action == rules.REPORT:
            raise HTTPException(status_code=400, detail="that rule only reports a size")
        items.append(move.Item(row["rule"], str(row.get("root")), row["scan_id"], row["kind"], row["id"]))
    if len(items) > 1 and any(rules.BY_KEY[i.rule].action == rules.MOVE_ONE for i in items):
        raise HTTPException(status_code=400, detail="those are moved one at a time")
    return items


def _digest(items: list[move.Item]) -> str:
    return passkey.digest([item.key() for item in items])


@router.post("/reclaim/challenge", dependencies=[JSON_ONLY])
def challenge(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """The passkey challenge for moving exactly these items."""
    items = _items(body)
    how = how_to_move(request)
    if how["mode"] != "passkey":
        raise HTTPException(status_code=403, detail=how["reason"] or "this PC needs no passkey")
    try:
        return GATE.begin_assertion(relying_party(request), _digest(items))  # type: ignore[arg-type]  # passkey mode has one
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/reclaim/move", dependencies=[JSON_ONLY])
def move_to_bin(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Move the named matches to the Recycle Bin of this PC and correct the indexes."""
    items = _items(body)
    how = how_to_move(request)
    if how["mode"] == "off":
        raise HTTPException(status_code=403, detail=how["reason"])
    if how["mode"] == "passkey":
        try:
            GATE.check_assertion(relying_party(request), body.get("passkey"), _digest(items))  # type: ignore[arg-type]
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
    roots = _roots()
    paths: list[Optional[str]] = []
    names: list[str] = []
    for item in items:
        try:
            path = scanned_item_path(roots, item.root, item.scan_id, item.kind, item.id)[2]
        except ScanChanged as exc:
            raise HTTPException(status_code=409, detail="the index changed since this list was made: open it again") from exc
        except KeyError:
            path = None
        paths.append(path)
        names.append(os.path.basename(path) if path else "")
    try:
        done = move.run(items, paths, roots, onedrive_folders())
    except ScanBusy as exc:
        raise HTTPException(status_code=409, detail="a scan is running: move after it finishes") from exc
    refresh_pool(roots)
    results = [{"name": name, **result} for name, result in zip(names, done["results"])]  # type: ignore[arg-type]
    return {"results": results, "stale_roots": done["stale_roots"]}


# ---------------------------------------------------------------------- passkeys


def _required_rp(request: Request) -> passkey.RelyingParty:
    problem = _passkey_problem(request)
    if problem:
        raise HTTPException(status_code=503, detail=problem[0].upper() + problem[1:])
    return relying_party(request)  # type: ignore[return-value]  # no problem means there is one


@router.get("/passkey")
def passkey_status(request: Request) -> dict[str, Any]:
    pc = is_pc_itself(request)
    return {"pc": pc, "window_left": GATE.window_left(), "devices": GATE.devices(),
            "problem": "" if pc else _passkey_problem(request)}


@router.post("/passkey/window", dependencies=[Depends(require_this_pc), JSON_ONLY])
def passkey_window(request: Request) -> dict[str, Any]:
    """Let one new device enrol in the next minutes; asked on this PC only."""
    GATE.open_window()
    return passkey_status(request)


@router.post("/passkey/enroll/begin", dependencies=[JSON_ONLY])
def passkey_begin(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    label = str(body.get("label") or "").strip()[:40] or "Phone"
    try:
        return GATE.begin_enrolment(_required_rp(request), label)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.post("/passkey/enroll/finish", dependencies=[JSON_ONLY])
def passkey_finish(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    try:
        return GATE.finish_enrolment(_required_rp(request), body)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.delete("/passkey/devices/{device_id}", dependencies=[Depends(require_this_pc)])
def passkey_remove(request: Request, device_id: str) -> dict[str, Any]:
    if not GATE.remove(device_id):
        raise HTTPException(status_code=404, detail="no such device")
    return passkey_status(request)
