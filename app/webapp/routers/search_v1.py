"""The versioned read API for other apps: ``/api/v1/search/{status,folders,emails,live-emails}``, ``/api/v1/folders/resolve`` and ``/api/v1/mail/{lookup,flagged,filed}``, shapes in ``docs/service-api.md``.

Thin over the same searches the Search tab runs; ``src.api.search_api`` owns the
states and the hit shapes. A caller on this PC needs no sign-in (the
loopback exemption in ``app.webapp.auth``); any other device needs the token.
"""

from __future__ import annotations

import logging
import sqlite3
import time
from contextlib import ExitStack
from datetime import date
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse

from app.webapp.auth import require_this_pc
from app.webapp.state import EMAILS, LIVE_EMAILS, POOL
from src.api import mail_lookup, search_api
from src.api.search_api import DEFAULT_LIMIT, MAX_LIMIT, OK, doc
from src.email.archiver import filed_log
from src.email.index import bodies, indexer
from src.email.live import live_index, live_pass
from src.email.search.search import SORTS, EmailIndex
from src.email.settings import EmailPart, email_part
from src.scan import folder_resolve, scan_runner, store
from src.scan.run_state import Derived
from src.search import folder_search
from src.settings import config, features
from src.settings.roots import Root, resolve_roots

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/search")
mail_router = APIRouter(prefix="/api/v1/mail")
folders_router = APIRouter(prefix="/api/v1/folders")

_SORT_PATTERN = "^(" + "|".join(SORTS) + ")$"
# The longest path Windows takes, in characters.
_MAX_PATH = 32_767
_DAY_PATTERN = r"^\d{4}-\d{2}-\d{2}$"


def _answer(body: dict[str, Any]) -> JSONResponse:
    return JSONResponse(body, status_code=search_api.HTTP_STATUS[body["state"]])


def _scan() -> Derived:
    return scan_runner.scan_state(scan_runner.scan_lock_held())


def _emails(cfg: dict[str, Any], roots: list[Root]) -> tuple[EmailPart, tuple[str, Optional[str]]]:
    """The email part and its search state with the reason; the run is read only when the answer depends on it."""
    part = email_part(cfg, roots)
    if part.ready:
        return part, search_api.emails_state(part, None, indexer.first_build(part.own))
    return part, search_api.emails_state(part, indexer.activity(), None)


def _roots(cfg: dict[str, Any]) -> tuple[list[Root], list[tuple[Root, dict[str, Any]]]]:
    """The roots set up, and those with a finished scan paired with their current scan."""
    roots = resolve_roots(cfg["roots"])
    return roots, [(r, scan) for r in roots if (scan := store.current_index(r.key)) is not None]


def _live_status(cfg: dict[str, Any]) -> dict[str, Any]:
    """The live mail index's part of the status answer."""
    try:
        seen = live_index.freshness(live_index.live_path())
        state, reason = search_api.live_state(live_pass.off_reason(cfg), seen)
        count = 0
        if state == OK:
            index = LIVE_EMAILS.get(live_index.live_path())
            with index.lock:
                count = index.count()
    except (OSError, ValueError, sqlite3.Error) as exc:
        logger.warning("⚠️ v1 search status: the live mail index could not be read: %s", exc)
        return {"state": search_api.ERROR, "reason": "the live mail index could not be read: " + str(exc), "count": 0,
                "fresh": False, "as_of": None, "pending": 0}
    return {"state": state, "reason": reason, "count": count, "fresh": state == OK and seen.fresh, "as_of": seen.as_of,
            "pending": seen.pending}


@router.get("/status")
def status() -> dict[str, Any]:
    """Each part's state, so a caller can tell "not set up" and "building" from "no match"."""
    cfg = config.load()
    roots, scanned = _roots(cfg)
    scan = _scan()
    f_state, f_reason = search_api.folders_state(len(roots), len(scanned), scan)
    part, (e_state, e_reason) = _emails(cfg, roots)
    run = indexer.activity()
    count = 0
    if e_state == OK and part.index_path is not None:
        try:
            index = EMAILS.get(part.index_path)
            with index.lock:
                count = index.count()
        except (OSError, ValueError, sqlite3.Error) as exc:
            logger.warning("⚠️ v1 search status: the email index could not be read: %s", exc)
            e_state, e_reason = search_api.ERROR, "the email index could not be read: " + str(exc)
    return doc(OK, folders={"state": f_state, "reason": f_reason, "roots": len(roots), "scanned": len(scanned),
                            "scanning": scan.running, "run": scan.state.value},
               emails={"state": e_state, "reason": e_reason, "count": count, "run": run.state.value},
               live_emails=_live_status(cfg))


@router.get("/folders")
def folders(q: str = "", limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT),
            within: list[str] = Query(default=[])) -> JSONResponse:
    """Folders whose full path holds every word, best first, optionally kept to the ``within`` folders."""
    empty: dict[str, Any] = {"query": q, "results": [], "total": 0, "truncated": False, "needs_rescan": [],
                             "missing": [], "page": search_api.page_link("folders", q)}
    cfg = config.load()
    roots, scanned = _roots(cfg)
    state, reason = search_api.folders_state(len(roots), len(scanned), _scan() if not scanned else None)
    if state != OK:
        return _answer(doc(state, reason, **empty))
    opts = cfg["folder_search"]
    try:
        entries = [(root, POOL.get(store.index_dir() / scan["index_file"])) for root, scan in scanned]
        with ExitStack() as stack:
            for _, (_, lock) in entries:
                stack.enter_context(lock)
            found = folder_search.search([(root, ix) for root, (ix, _) in entries], q, opts["prune_people"], 0, limit,
                                         onedrive_prevails=opts["onedrive_prevails"], within=within)
    except (OSError, sqlite3.Error) as exc:
        logger.warning("⚠️ v1 folder search failed: %s", exc)
        return _answer(doc(search_api.ERROR, "a folder index could not be read: " + str(exc), **empty))
    return _answer(doc(OK, **{**empty, "results": [search_api.folder_hit(h) for h in found["results"]],
                              "total": found["total"], "truncated": found["truncated"],
                              "needs_rescan": found["needs_rescan"], "missing": found["missing"]}))


@folders_router.get("/resolve")
def resolve(path: str = Query(..., min_length=1, max_length=_MAX_PATH)) -> JSONResponse:
    """Where the folder a caller stored as ``path`` is now: ``found``, ``moved``, ``candidates`` or ``gone``."""
    empty = search_api.resolved_folder(path)
    if "\0" in path:
        raise HTTPException(status_code=422, detail="path holds a character no folder name can have")
    cfg = config.load()
    roots, scanned = _roots(cfg)
    state, reason = search_api.folders_state(len(roots), len(scanned), _scan() if not scanned else None)
    if state != OK:
        return _answer(doc(state, reason, **empty))
    try:
        entries = [(root, POOL.get(store.index_dir() / scan["index_file"])) for root, scan in scanned]
        with ExitStack() as stack:
            for _, (_, lock) in entries:
                stack.enter_context(lock)
            found = folder_resolve.resolve(path, [(root, ix) for root, (ix, _) in entries])
    except folder_resolve.OutsideRoots:
        known = "the root that holds this folder has no finished scan yet" if folder_resolve.inside(path, roots) else (
            "this folder is outside every folder set up to be scanned here")
        return _answer(doc(search_api.NOT_CONFIGURED, known, **empty))
    except (OSError, sqlite3.Error) as exc:
        logger.warning("⚠️ v1 folder resolve failed: %s", type(exc).__name__)
        return _answer(doc(search_api.ERROR, "could not tell where this folder is: " + str(exc), **empty))
    logger.info("ℹ️ v1 folder resolve: %s, %d candidate(s)", found.answer, len(found.candidates))
    return _answer(doc(OK, **search_api.resolved_folder(path, found)))


@router.get("/emails")
def emails(q: str = "", sort: str = Query("relevance", pattern=_SORT_PATTERN), offset: int = Query(0, ge=0),
           limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT), facets: bool = False) -> JSONResponse:
    """One page of archived mails for the query (newest first when it is empty), with the match marks."""
    empty: dict[str, Any] = {"query": q, "hits": [], "total": 0, "truncated": False, "notes": [], "facets": None,
                             "marks": search_api.MARKS, "page": search_api.page_link("emails", q)}
    cfg = config.load()
    part, (state, reason) = _emails(cfg, resolve_roots(cfg["roots"]))
    if state != OK or part.index_path is None:  # a ready part always names its index file
        return _answer(doc(state, reason, **empty))
    try:
        index = EMAILS.get(part.index_path)
        with index.lock:
            found = index.search(q, sort, offset, limit, facets=facets)
    except (OSError, ValueError, sqlite3.Error) as exc:
        logger.warning("⚠️ v1 email search failed: %s", exc)
        return _answer(doc(search_api.ERROR, "the email index could not be read: " + str(exc), **empty))
    return _answer(doc(OK, **{**empty, "hits": [search_api.email_hit(h) for h in found["hits"]],
                              "total": found["total"], "truncated": found["truncated"], "notes": found["notes"],
                              "facets": found["facets"]}))


@router.get("/live-emails")
def live_emails(q: str = "", sort: str = Query("relevance", pattern=_SORT_PATTERN), offset: int = Query(0, ge=0),
                limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)) -> JSONResponse:
    """One page of the mails in Outlook's Inbox and Sent Items now, with how fresh that is; answered from the index alone."""
    body: dict[str, Any] = {"query": q, "hits": [], "total": 0, "truncated": False, "notes": [], "marks": search_api.MARKS,
                            "fresh": False, "as_of": None, "pending": 0, "folders": []}
    try:
        seen = live_index.freshness(live_index.live_path())
        state, reason = search_api.live_state(live_pass.off_reason(config.load()), seen)
        body.update(as_of=seen.as_of, pending=seen.pending, folders=seen.folders)
        if state != OK:
            return _answer(doc(state, reason, **body))
        index = LIVE_EMAILS.get(live_index.live_path())
        with index.lock:
            found = index.search(q, sort, offset, limit, facets=False)
    except (OSError, ValueError, sqlite3.Error) as exc:
        logger.warning("⚠️ v1 live mail search failed: %s", exc)
        return _answer(doc(search_api.ERROR, "the live mail index could not be read: " + str(exc), **body))
    return _answer(doc(OK, **{**body, "fresh": seen.fresh, "hits": [search_api.live_hit(h) for h in found["hits"]],
                              "total": found["total"], "truncated": found["truncated"], "notes": found["notes"]}))


def _found(cfg: dict[str, Any], source: mail_lookup.Source, index: EmailIndex, query: str, sort: str,
           limit: int) -> mail_lookup.Source:
    """``source`` with what its index holds for the query, whole bodies included where ``email.full_body`` is on."""
    with index.lock:
        found = index.search(query, sort, 0, limit, facets=False, strict=True)
        if cfg["email"]["full_body"]:
            source.body_missing = bodies.missing(index.conn)
            if bodies.present(index.conn):
                found = index.with_bodies(found, query, sort, limit)
        previews = index.previews([h["id"] for h in found["hits"]])
    return mail_lookup.with_found(source, found, previews)


def _archive_lookup(cfg: dict[str, Any], query: str, sort: str, limit: int) -> mail_lookup.Source:
    try:
        part, (state, reason) = _emails(cfg, resolve_roots(cfg["roots"]))
        off = part.problem == features.OFF_SENTENCE or (not part.ready and part.own and not cfg["email"]["roots"])
        last_full = store.last_full_email_run() if state == OK and part.own else None
        source = mail_lookup.archive_source(state, reason, off, last_full, time.time())
        if source.state != OK or part.index_path is None:
            return source
        return _found(cfg, source, EMAILS.get(part.index_path), query, sort, limit)
    except (OSError, ValueError, sqlite3.Error) as exc:
        # The type alone: SQLite's message can quote the query.
        logger.warning("⚠️ v1 mail lookup: the archive index could not be read (%s)", type(exc).__name__)
        return mail_lookup.Source(mail_lookup.ARCHIVE, search_api.ERROR, "the email index could not be read: " + str(exc))


def _live_lookup(cfg: dict[str, Any], query: str, sort: str, limit: int) -> mail_lookup.Source:
    try:
        off = live_pass.off_reason(cfg)
        if off is not None:
            return mail_lookup.Source(mail_lookup.LIVE, search_api.NOT_CONFIGURED, off, off=True)
        seen = live_index.freshness(live_index.live_path())
        state, reason = search_api.live_state(None, seen)
        source = mail_lookup.live_source(state, reason, seen)
        return source if state != OK else _found(cfg, source, LIVE_EMAILS.get(live_index.live_path()), query, sort, limit)
    except (OSError, ValueError, sqlite3.Error) as exc:
        logger.warning("⚠️ v1 mail lookup: the live mail index could not be read (%s)", type(exc).__name__)
        return mail_lookup.Source(mail_lookup.LIVE, search_api.ERROR, "the live mail index could not be read: " + str(exc))


@mail_router.get("/lookup", dependencies=[Depends(require_this_pc)])
def lookup(sender: str = Query("", alias="from"), subject: str = "", after: str = "", before: str = "", q: str = "",
           sort: str = Query("newest", pattern=_SORT_PATTERN),
           limit: int = Query(DEFAULT_LIMIT, ge=1, le=MAX_LIMIT)) -> JSONResponse:
    """The mails matching every field given, from the archive, the Inbox and Sent Items; ``ok`` alone makes an empty list a "no"."""
    try:
        query = mail_lookup.query_text(sender, subject, after, before, q)
    except mail_lookup.BadQuery as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    cfg = config.load()
    began = time.perf_counter()
    body = mail_lookup.answer(query, [_archive_lookup(cfg, query, sort, limit), _live_lookup(cfg, query, sort, limit)],
                              sort, limit)
    logger.info("ℹ️ v1 mail lookup: %s, %d hit(s) in %.0f ms", body["state"], len(body["hits"]),
                (time.perf_counter() - began) * 1000)
    return JSONResponse(body, status_code=mail_lookup.HTTP_STATUS[body["state"]])


@mail_router.get("/flagged")
def flagged(offset: int = Query(0, ge=0), limit: int = Query(MAX_LIMIT, ge=1, le=MAX_LIMIT)) -> JSONResponse:
    """One page of the mails flagged in Outlook, oldest first, with how many are flagged in all.

    An index that cannot say which mails are flagged answers ``not-configured``, never an empty list.
    """
    empty: dict[str, Any] = {"mails": [], "total": 0}
    cfg = config.load()
    part, (state, reason) = _emails(cfg, resolve_roots(cfg["roots"]))
    if state != OK or part.index_path is None:  # a ready part always names its index file
        return _answer(doc(state, reason, **empty))
    try:
        index = EMAILS.get(part.index_path)
        with index.lock:
            if "flag_status" not in index.columns:
                return _answer(doc(search_api.NOT_CONFIGURED, "the email index has no flag_status column, so flagged "
                                   "mail can't be told apart; re-index the email folders", **empty))
            found = index.flagged(offset, limit)
    except (OSError, ValueError, sqlite3.Error) as exc:
        logger.warning("⚠️ v1 flagged mail failed: %s", exc)
        return _answer(doc(search_api.ERROR, "the email index could not be read: " + str(exc), **empty))
    return _answer(doc(OK, **found))


def _parse_day(name: str, text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="%s is not a day (YYYY-MM-DD): %s" % (name, text)) from exc


@mail_router.get("/filed")
def filed(first_day: str = Query(..., alias="from", pattern=_DAY_PATTERN),
          last_day: str = Query(..., alias="to", pattern=_DAY_PATTERN), offset: int = Query(0, ge=0),
          limit: int = Query(MAX_LIMIT, ge=1, le=MAX_LIMIT)) -> JSONResponse:
    """One page of the mails filed between two local days, both inclusive, oldest filing first.

    ``since`` is the first fully recorded day. A log that cannot answer for those days is an ``error``,
    never an empty or shorter list.
    """
    first, last = _parse_day("from", first_day), _parse_day("to", last_day)
    if first > last:
        raise HTTPException(status_code=422, detail="from is after to")
    try:
        found = filed_log.filed_between(first, last, offset, limit)
    except filed_log.FiledLogError as exc:
        logger.warning("⚠️ v1 filed mail: %s", exc)
        return _answer(doc(search_api.ERROR, str(exc), mails=[], total=0, since=filed_log.since()))
    return _answer(doc(OK, mails=found.mails, total=found.total, since=found.since))
