"""The mail lookup's contract (``GET /api/v1/mail/lookup``): one question over the archive and the live Inbox and Sent Items.

The route in ``app/webapp/routers/search_v1.py`` reads the two indexes; this module turns the
caller's fields into one query, merges what each index found and decides what the answer says.

The verdict is about proof. A caller mostly asks "is there such a mail", so ``ok`` is the only
state in which an empty list means "no":

- ``ok``: every index in use was read, is up to date and has nothing left to read;
- ``stale``: every index was read, but one is behind, so a mail may be missing;
- ``partial``: mails were found, but one index could not be read;
- ``unknown``: an index could not be read and nothing was found, so nothing can be said;
- ``not-configured``: this PC keeps no mail index at all.

An index switched off by the owner is no part of the verdict; ``sources`` still names it.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any, Optional

from src.api import inbox_api
from src.api.search_api import NOT_CONFIGURED, OK
from src.email.live.live_index import Freshness
from src.email.search.query import compile_query, date_bounds, searchable, tokenize
from src.email.search.search import MARK_END, MARK_START
from src.search import search_tiers

STALE, PARTIAL, UNKNOWN = "stale", "partial", "unknown"
HTTP_STATUS = {OK: 200, STALE: 200, PARTIAL: 200, UNKNOWN: 503, NOT_CONFIGURED: 503}

ARCHIVE, LIVE = "archive", "live"
SENT = "sent"
SNIPPET_CHARS = 500
# The archive is indexed by a nightly run: a day, and half a day of slack for a late or long one.
ARCHIVE_FRESH_S = 36 * 3600.0
BODY_MISSING_NOTE = "some mails are searched in their first 500 characters only (sources.<name>.body_missing)"

# The hit fields of the contract, in the order docs/service-api.md lists them.
FIELDS = ("id", "message_id", "places", "mailbox", "subject", "from_name", "from_addr", "recipients", "date", "snippet",
          "folder", "path", "flagged", "attachments", "size", "tier", "score", "open")

_NO_MARKS = str.maketrans("", "", MARK_START + MARK_END)


class BadQuery(ValueError):
    """A field of the question can't be searched for; the message says which."""


@dataclass
class Source:
    """One index's part of the answer: whether it was read, how old it is and the mails it found."""

    name: str
    state: str
    reason: Optional[str] = None
    # Switched off or never set up by the owner, so its silence says nothing about the answer.
    off: bool = False
    fresh: bool = False
    # When its last complete look at the mail was, in epoch seconds; None when that isn't known.
    as_of: Optional[float] = None
    # Mails seen but not read into the index yet.
    pending: int = 0
    total: int = 0
    # With the full-body index on, the mails searched by their first characters only; None when it is off.
    body_missing: Optional[int] = None
    hits: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def as_dict(self, now: float) -> dict[str, Any]:
        as_of = None if self.as_of is None else datetime.fromtimestamp(self.as_of).astimezone().isoformat(timespec="seconds")
        return {"state": self.state, "reason": self.reason, "fresh": self.fresh, "as_of": as_of,
                "age_s": None if self.as_of is None else max(0, round(now - self.as_of)), "pending": self.pending,
                "total": self.total, "body_missing": self.body_missing}


def _day(name: str, value: str) -> Optional[str]:
    value = value.strip()
    if value and date_bounds(value) is None:
        raise BadQuery(name + " takes a date like 2025, 2025-06 or 2025-06-30")
    return value or None


def _words(name: str, value: str) -> list[str]:
    """The words of a field, each to be found on its own, so ``Lopez Ana`` finds ``Ana Lopez``."""
    words = [w for w in value.replace('"', " ").split() if searchable(w)]
    if value.strip() and not words:
        raise BadQuery(name + " holds no letter or digit to search for")
    return words


def query_text(sender: str = "", subject: str = "", after: str = "", before: str = "", text: str = "") -> str:
    """The fields as one query of the Search tab; ``BadQuery`` rather than a filter that is quietly left out."""
    since, until = _day("after", after), _day("before", before)
    first, last = date_bounds(since or ""), date_bounds(until or "")
    if first and last and first[0] > last[1]:
        raise BadQuery("after is later than before")
    if text.strip() and not any(searchable(t.value) for t in tokenize(text)):
        raise BadQuery("q holds no letter or digit to search for")
    parts = ['from:"%s"' % w for w in _words("from", sender)] + ['subject:"%s"' % w for w in _words("subject", subject)]
    parts += ["after:" + since] if since else []
    parts += ["before:" + until] if until else []
    # The free text goes last: a quote left open in it must not swallow a field.
    return " ".join(parts + ([text.strip()] if text.strip() else []))


def archive_source(state: str, reason: Optional[str], off: bool, last_full: Optional[dict[str, Any]], now: float) -> Source:
    """The archive index as a source; ``last_full`` is the newest finished run over every email folder."""
    if state != OK:
        return Source(ARCHIVE, state, reason, off)
    if last_full is None:
        return Source(ARCHIVE, OK, "when the archive index was last brought up to date isn't known")
    as_of = float(last_full["started_at"])
    pending = int(last_full["counts"].get("waiting", 0))
    fresh = 0 <= now - as_of <= ARCHIVE_FRESH_S
    return Source(ARCHIVE, OK, _behind("archive", fresh, pending), fresh=fresh, as_of=as_of, pending=pending)


def live_source(state: str, reason: Optional[str], seen: Freshness) -> Source:
    """The live mail index as a source."""
    as_of = datetime.fromisoformat(seen.as_of).timestamp() if seen.as_of else None
    if state != OK:
        return Source(LIVE, state, reason, as_of=as_of, pending=seen.pending)
    why = next((f["reason"] for f in seen.folders if f["reason"]), None) or _behind("live mail", seen.fresh, seen.pending)
    return Source(LIVE, OK, why, fresh=seen.fresh, as_of=as_of, pending=seen.pending)


def _behind(what: str, fresh: bool, pending: int) -> Optional[str]:
    if not fresh:
        return "the %s index is out of date" % what
    return "%d mail(s) are not in the %s index yet" % (pending, what) if pending else None


def verdict(sources: list[Source], found: bool) -> tuple[str, Optional[str]]:
    """The answer's state and why it isn't ``ok``."""
    used = [s for s in sources if not s.off]
    if not used:
        return NOT_CONFIGURED, "; ".join(s.name + ": " + str(s.reason) for s in sources)
    unread = [s for s in used if s.state != OK]
    if unread:
        return PARTIAL if found else UNKNOWN, "; ".join(s.name + ": " + str(s.reason) for s in unread)
    behind = [s for s in used if not s.fresh or s.pending]
    return (STALE, "; ".join(s.name + ": " + str(s.reason) for s in behind)) if behind else (OK, None)


def _open_link(name: str, hit: dict[str, Any], place: str) -> Optional[str]:
    """Where the full mail is read, relative to the app's address; nothing reads one in Sent Items."""
    if name == ARCHIVE:
        return "/api/emails/%d/body" % hit["id"]
    return None if place == SENT or not hit["message_id"] else "/api/v1/mail/inbox/" + inbox_api.encode_id(hit["message_id"])


def _shape(name: str, hit: dict[str, Any], preview: str) -> dict[str, Any]:
    """One mail in the contract's shape, its text free of match marks."""
    mailbox, _, folder = hit["folder"].rpartition("/") if name == LIVE else (None, "", ARCHIVE)
    out = {**hit, "id": inbox_api.encode_id(hit["message_id"]) if hit["message_id"] else None,
           "message_id": hit["message_id"] or None, "places": [folder], "mailbox": mailbox,
           "subject": hit["subject"].translate(_NO_MARKS), "snippet": preview[:SNIPPET_CHARS],
           "open": _open_link(name, hit, folder)}
    if name == LIVE:
        out.update(folder=None, path=None)
    return {k: out.get(k) for k in FIELDS}


def with_found(source: Source, found: dict[str, Any], previews: dict[int, str]) -> Source:
    """``source`` with what its search ``found``.

    The ``closest`` tier is what a search shows when nothing matched. A lookup answers whether the mail is
    there, so those mails would read as a yes and are left out.
    """
    source.notes = found["notes"]
    if not any(h["tier"] == search_tiers.CLOSEST for h in found["hits"]):
        source.total = found["total"]
        source.hits = [_shape(source.name, h, previews.get(h["id"], "")) for h in found["hits"]]
    return source


def _instant(value: str) -> float:
    """A mail's date as an instant, so two offsets compare; a mail with no readable date sorts as the oldest."""
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return float("-inf")
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()


def merge(sources: list[Source], sort: str, limit: int) -> tuple[list[dict[str, Any]], bool]:
    """One list out of every source's hits, and whether more mails matched than it holds.

    A live mail also found elsewhere (filed, or sent to oneself) is listed once with both ``places``.
    Tiers never interleave. ``relevance`` keeps each index's own order, which two indexes can't be
    compared by, and puts the newer mail first where they tie.
    """
    listed: list[tuple[int, int, float, dict[str, Any]]] = []
    by_message: dict[str, dict[str, Any]] = {}
    twice = 0
    for source in sources:
        for place, hit in enumerate(source.hits):
            known = by_message.get(hit["message_id"] or "")
            if known is not None and source.name == LIVE:
                known["places"] += [p for p in hit["places"] if p not in known["places"]]
                twice += 1
                continue
            if hit["message_id"]:
                by_message.setdefault(hit["message_id"], hit)
            listed.append((search_tiers.rank(hit["tier"]), place if sort == "relevance" else 0, -_instant(hit["date"]), hit))
    listed.sort(key=lambda row: row[:3])
    return [row[3] for row in listed[:limit]], sum(s.total for s in sources) - twice > min(limit, len(listed))


def answer(query: str, sources: list[Source], sort: str, limit: int, now: Optional[float] = None) -> dict[str, Any]:
    """The whole document."""
    hits, truncated = merge(sources, sort, limit)
    state, reason = verdict(sources, bool(hits))
    notes = [n for s in sources for n in s.notes]
    if any(s.body_missing for s in sources) and compile_query(query, set(), date.today()).free:
        notes.append(BODY_MISSING_NOTE)
    return {**empty(state, reason), "query": query, "hits": hits, "truncated": truncated,
            "notes": list(dict.fromkeys(notes)),
            "sources": {s.name: s.as_dict(time.time() if now is None else now) for s in sources}}


def empty(state: str, reason: Optional[str]) -> dict[str, Any]:
    """An answer with nothing in it, for a state that carries no mail."""
    return inbox_api.doc(state, reason, query="", hits=[], truncated=False, notes=[], sources={})
