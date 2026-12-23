"""Duplicates: the groups of identical files, the run that finds them, and keeping one copy.

A copy is named by root, scan id and item id, never by a client path. This PC
moves with no passkey; any other device must be signed in and, for each move,
answer a fresh passkey check bound to the kept copy and the ones to move
(Reclaimable's gate, ``routers/reclaim.py``).
"""

from __future__ import annotations

import logging
import os
import time
from contextlib import ExitStack
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import JSONResponse

from app.webapp.routers import reclaim
from app.webapp.state import POOL, ScanChanged, refresh_pool, scanned_item_path
from src.duplicates import groups, move, stage
from src.reclaim import passkey
from src.scan import store
from src.scan.scan_lock import ScanBusy
from src.settings import config
from src.settings.roots import Root, onedrive_folders, resolve_roots

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")


@router.get("/duplicates")
def duplicates(request: Request) -> dict[str, Any]:
    """The groups across the roots with a finished scan, from their indexes and the stored hashes alone."""
    cfg = config.load()
    opened = []
    for root in resolve_roots(cfg["roots"]):
        scan = store.current_index(root.key)
        if scan is not None:
            opened.append((root, POOL.get(store.index_dir() / scan["index_file"]), scan["id"]))
    started = time.perf_counter()
    with ExitStack() as stack:
        for _, (_, lock), _ in opened:
            stack.enter_context(lock)
        found = groups.find([(root, index) for root, (index, _), _ in opened], cfg["duplicates"]["min_mb"] * stage.MB,
                            onedrive_folders())
    body = groups.listing(found)
    scans = {root.key: scan_id for root, _, scan_id in opened}
    for group in body["groups"]:
        for copy in group["copies"]:
            copy["scan_id"] = scans[copy["root"]]
    logger.info("ℹ️ duplicates: %d group(s) in %.0f ms", len(found), (time.perf_counter() - started) * 1000)
    return {**body, "move": reclaim.how_to_move(request), "scanned_roots": len(opened), "run": stage.status(),
            "min_mb": cfg["duplicates"]["min_mb"]}


@router.get("/duplicates/status")
def status() -> dict[str, Any]:
    """The Scans tab's card: whether a run is going and what the newest one did; asks nothing of the disk."""
    return {**stage.status(), "min_mb": config.load()["duplicates"]["min_mb"]}


@router.post("/duplicates/run", dependencies=[reclaim.JSON_ONLY])
def start() -> JSONResponse:
    if stage.activity().running:
        return JSONResponse({"detail": "a duplicates run is already going"}, status_code=409)
    stage.spawn("app")
    return JSONResponse({"started": True}, status_code=202)


def _ref(row: object) -> move.Ref:
    if not (isinstance(row, dict) and all(isinstance(row.get(k), int) and not isinstance(row.get(k), bool) for k in ("id", "scan_id"))):
        raise HTTPException(status_code=400, detail="not a file")
    return move.Ref(str(row.get("root")), row["scan_id"], row["id"])


def _request(body: dict[str, Any]) -> tuple[move.Ref, list[move.Ref]]:
    others = body.get("move")
    if not isinstance(others, list) or not others or len(others) > groups.MAX_COPIES:
        raise HTTPException(status_code=400, detail="name 1 to %d files to move" % groups.MAX_COPIES)
    keep, refs = _ref(body.get("keep")), [_ref(row) for row in others]
    if keep in refs:
        raise HTTPException(status_code=400, detail="the kept file cannot also be moved")
    return keep, refs


def _digest(keep: move.Ref, others: list[move.Ref]) -> str:
    """What a passkey answers for: which copy is kept and which move."""
    return passkey.digest([[what, r.root, r.scan_id, r.id]
                           for what, refs in (("keep", [keep]), ("move", others)) for r in refs])


@router.post("/duplicates/challenge", dependencies=[reclaim.JSON_ONLY])
def challenge(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    keep, others = _request(body)
    how = reclaim.how_to_move(request)
    if how["mode"] != "passkey":
        raise HTTPException(status_code=403, detail=how["reason"] or "this PC needs no passkey")
    try:
        return reclaim.GATE.begin_assertion(reclaim.relying_party(request), _digest(keep, others))  # type: ignore[arg-type]
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def _path(roots: list[Root], ref: move.Ref) -> Optional[str]:
    try:
        return scanned_item_path(roots, ref.root, ref.scan_id, "file", ref.id)[2]
    except ScanChanged as exc:
        raise HTTPException(status_code=409, detail="the index changed since this list was made: open it again") from exc
    except KeyError:
        return None


@router.post("/duplicates/move", dependencies=[reclaim.JSON_ONLY])
def move_to_bin(request: Request, body: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """Read the kept copy and the others again, then move those with the same bytes to the Recycle Bin of this PC."""
    keep, others = _request(body)
    how = reclaim.how_to_move(request)
    if how["mode"] == "off":
        raise HTTPException(status_code=403, detail=how["reason"])
    if how["mode"] == "passkey":
        try:
            reclaim.GATE.check_assertion(reclaim.relying_party(request), body.get("passkey"), _digest(keep, others))  # type: ignore[arg-type]
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
    roots = resolve_roots(config.load()["roots"])
    keep_path = _path(roots, keep)
    paths = [_path(roots, ref) for ref in others]
    try:
        done = move.run(keep_path, others, paths, roots, onedrive_folders())
    except ScanBusy as exc:
        raise HTTPException(status_code=409, detail="a scan or another move is running: try after it finishes") from exc
    refresh_pool(roots)
    results = [{"name": os.path.basename(path) if path else "", "where": os.path.dirname(path) if path else "", **result}
               for path, result in zip(paths, done["results"])]  # type: ignore[call-overload]
    return {"results": results, "stale_roots": done["stale_roots"]}
