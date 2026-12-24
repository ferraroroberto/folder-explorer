"""``python -m app.outlook``: the Outlook bridge, each verb in its own process with its own COM apartment.

    pythonw -m app.outlook archive --entry-id <id> --store-id <id>
        the Outlook macro's entry, fire and forget: reads the mail, then shows the same
        suggestions in a small window (``macro.prefer_window``, on by default), or, with that
        off, hands it to the Archive sheet of an app open on this PC and opens the window
        only when no page is open
    python -m app.outlook prepare --current [--defer-ranking]
    python -m app.outlook prepare --entry-id <id> --store-id <id> [--defer-ranking]
        the Archive sheet's opening document for the open or selected mail, or for one mail;
        --defer-ranking answers before ranking, and the server ranks with its warm index
    python -m app.outlook file --entry-id <id> --store-id <id> --folder <folder> [--category <name>] [--duplicate]
            [--date-prefix auto|on|off]
        save that mail into an email folder and print that document at once; then tag it, start
        indexing the folder, and print the follow-up's document as a second line
    python -m app.outlook show --message-id <id>
        Find in mailbox: open the live copy of an archived mail in Outlook
    python -m app.outlook explorer
        the folder open in the foremost File Explorer window, when it is inside an email folder
        (no mail and no Outlook involved: it asks the Windows shell)

``prepare``, ``file``, ``show`` and ``explorer`` print one JSON document, ``{"ok": true, ...}`` or
``{"ok": false, "error": {"code", "message"}}``, and exit 0 or 2. No verb starts Outlook:
each attaches to the one the user has open. The web server runs them as children with a
timeout, so a COM modal hangs the child, never the server.
"""

from __future__ import annotations

import argparse
import json
import logging
import ssl
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, Optional

from app.webapp.bind import resolve_bind
from src import safe_outbound
from src.email.archiver import archive_sheet
from src.email.archiver.archive import DATE_PREFIX_CHOICES
from src.email.archiver.archive_settings import get_mailbox_archive_folder
from src.email.archiver.archive_sheet import (
    ERR_FAILED,
    ERR_GONE,
    ERR_NO_COM,
    ERR_NO_MAIL,
    ERR_NOT_IN_MAILBOX,
    ERR_OUTLOOK,
    SheetError,
    error_document,
)
from src.email.index.mailboxes import MailboxRegistryError, load_mailbox_registry
from src.outlook import bridge
from src.outlook.client import OutlookClient
from src.outlook.mapi import MailboxNotInOutlookError, OutlookUnavailableError
from src.scan import store
from src.scan.stage_timer import StageTimer, process_age_ms
from src.settings import config, features
from src.windows.com_apartment import com_apartment

logger = logging.getLogger("app.outlook")

EXIT_OK, EXIT_REFUSED = 0, 2
# How long the macro's entry waits for the app to take the mail before it opens its own window.
HANDOFF_TIMEOUT_S = 3.0


def _emit(document: dict[str, Any]) -> None:
    """Print the one JSON document, as UTF-8 whatever the console code page."""
    if sys.stdout is None:
        return
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    json.dump(document, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    sys.stdout.flush()


@contextmanager
def _apartment() -> Iterator[None]:
    """A single-threaded COM apartment on this thread, or nothing when pywin32 isn't installed."""
    if not bridge.pywin32_installed():
        yield
        return
    with com_apartment():
        yield


def _guarded(work: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run one step; every failure comes back as its own error document, never a traceback."""
    try:
        if not bridge.pywin32_installed():
            raise SheetError(ERR_NO_COM)
        return work()
    except OutlookUnavailableError:
        logger.warning("⚠️ Outlook isn't reachable")
        return error_document(ERR_OUTLOOK)
    except SheetError as exc:
        logger.warning("⚠️ %s: %s", exc.code, exc)
        return error_document(exc.code, str(exc))
    except Exception as exc:
        logger.exception("❌ the Outlook step failed")
        return error_document(ERR_FAILED, "%s: %s" % (type(exc).__name__, exc))


def prepare(cfg: dict[str, Any], entry_id: Optional[str], store_id: str, defer_ranking: bool = False,
            timer: Optional[StageTimer] = None) -> dict[str, Any]:
    """The sheet's document; ``entry_id`` None means the mail open or selected in Outlook.

    ``defer_ranking`` returns it before ranking (``ranking`` true) with ``rank_input``, for a
    caller that ranks itself: the server, whose index is warm, or the window, after it shows.
    """
    app = bridge.attach()
    if timer:
        timer.mark("attach")
    item = bridge.mail_at_hand(app) if entry_id is None else bridge.mail_by_ids(app, entry_id, store_id)
    if item is None:
        raise SheetError(ERR_NO_MAIL if entry_id is None else ERR_GONE)
    if timer:
        timer.mark("get_item")
    client = OutlookClient()
    doc, data = archive_sheet.opening(client, cfg, item, bridge.folder_name(item), timer)
    if defer_ranking:
        doc["rank_input"] = archive_sheet.rank_input(data)
    else:
        doc = archive_sheet.ranked(cfg, doc, data)
    entry, store_id = client.item_ids(item)
    doc["ids"] = {"entry_id": entry, "store_id": store_id}
    return doc


def save_one(cfg: dict[str, Any], entry_id: str, store_id: str, folder: str, category: Optional[str],
             duplicate: bool = False, date_prefix: str = "auto",
             timer: Optional[StageTimer] = None) -> tuple[dict[str, Any], Callable[[], dict[str, Any]]]:
    """Save the mail the ids name; the save's document, and the follow-up to run once the user stopped waiting.

    The follow-up (tag, index the folder) runs on this same thread, so it reaches the mail through the
    apartment that read it; it logs the whole filing's timings when it ends.
    """
    timer = timer or StageTimer("file")
    app = bridge.attach()
    timer.mark("attach")
    item = bridge.mail_by_ids(app, entry_id, store_id)
    if item is None:
        raise SheetError(ERR_GONE)
    timer.mark("get_item")
    client = OutlookClient()
    doc, saved = archive_sheet.save_mail(client, cfg, item, folder, category, duplicate, date_prefix, timer)

    def finish() -> dict[str, Any]:
        try:
            return archive_sheet.follow_up(client, saved, timer=timer)
        finally:
            timer.log(logger)

    return doc, finish


def _file_verb(cfg: dict[str, Any], args: argparse.Namespace, timer: StageTimer) -> dict[str, Any]:
    """``file``: print the save's document the moment the mail is on disk, then the follow-up's as a second line.

    The server answers the page on the first line; it hears the second while the page already shows the result.
    """
    finish: list[Callable[[], dict[str, Any]]] = []

    def save() -> dict[str, Any]:
        doc, then = save_one(cfg, args.entry_id, args.store_id, args.folder, args.category or None, args.duplicate,
                             args.date_prefix, timer)
        finish.append(then)
        return doc

    with _apartment():
        doc = _guarded(save)
        _emit(doc)
        if not finish:
            timer.log(logger)
            return doc
        timer.mark("answered")
        _emit(_guarded(finish[0]))
    return doc


def show(cfg: dict[str, Any], message_id: str) -> dict[str, Any]:
    """Open the live copy of the mail with this Message-ID, looking in every registry mailbox."""
    try:
        registry = load_mailbox_registry()
    except MailboxRegistryError as exc:
        raise SheetError(ERR_FAILED, str(exc)) from exc
    bridge.attach()
    missing: list[str] = []
    for mailbox in registry.mailboxes.values():
        client = OutlookClient(mailbox)
        folder = get_mailbox_archive_folder(cfg, mailbox)
        try:
            item = client.find_live_copy(message_id, folder)
            if item is None and folder not in missing and not client.has_folder(folder):
                missing.append(folder)
        except MailboxNotInOutlookError:
            continue
        if item is not None:
            bridge.display(item)
            where = bridge.folder_name(item)
            logger.info("ℹ️ find in mailbox: opened the live copy from %s", where or "a folder")
            return {"ok": True, "folder": where, "mailbox": mailbox.alias}
    detail = "".join(' A mailbox has no "%s" folder, so none was searched there.' % name for name in missing)
    raise SheetError(ERR_NOT_IN_MAILBOX, archive_sheet.MESSAGES[ERR_NOT_IN_MAILBOX] + detail)


def hand_to_page(doc: dict[str, Any], cfg: dict[str, Any]) -> bool:
    """Give the prepared mail to the app; True when a page on this PC is open to show it.

    The app answers on loopback over its own scheme; 127.0.0.1 is not the name
    the tailnet certificate carries, so the certificate is not verified here.
    """
    port = resolve_bind(cfg).port
    for scheme in ("https", "http"):
        try:
            status, answer = _post_json("%s://127.0.0.1:%d/api/archive/handoff" % (scheme, port), doc, HANDOFF_TIMEOUT_S)
        except OSError:
            continue
        if status < 400:
            shown = bool(answer.get("shown"))
            logger.info("ℹ️ archive: handed to the app, %s", "a page shows it" if shown else "no page is open")
            return shown
        logger.warning("⚠️ archive: the app refused the hand-off: HTTP %s", status)
        return False
    logger.info("ℹ️ archive: the app isn't running, so the fallback window opens")
    return False


def _post_json(url: str, doc: dict[str, Any], timeout: float) -> tuple[int, dict[str, Any]]:
    """POST ``doc`` to the app on loopback; the status and the JSON answer. ``OSError`` when nothing answers.

    The standard library's client, not ``requests``: the macro's entry is a new process per
    click, and importing ``requests`` costs it more than this one call does.
    """
    unverified = ssl.create_default_context()
    unverified.check_hostname = False
    # security-exempt: this app's own server on 127.0.0.1, whose certificate names the tailnet host
    unverified.verify_mode = ssl.CERT_NONE
    try:
        resp = safe_outbound.fetch(url, method="POST", body=json.dumps(doc).encode("utf-8"),
                                   headers={"Content-Type": "application/json"}, timeout=timeout,
                                   allow_loopback=True, tls_context=unverified)
    except safe_outbound.OutboundRefused as exc:
        raise OSError("the app's address was refused: %s" % exc) from exc
    if resp.status >= 400:
        return resp.status, {}
    try:
        return resp.status, json.loads(resp.body or b"{}")
    except ValueError as exc:
        raise OSError("the app's answer isn't JSON") from exc


def archive(cfg: dict[str, Any], entry_id: str, store_id: str, timer: Optional[StageTimer] = None) -> int:
    """The macro's entry: the window when ``macro.prefer_window`` is on, else the sheet in an open page, else the window.

    The mail goes out before any ranking: the app's page shows it at once and the server ranks
    it with its warm index; the window shows it at once and ranks in the background.
    """
    timer = timer or StageTimer("archive")
    with _apartment():
        doc = _guarded(lambda: prepare(cfg, entry_id, store_id, defer_ranking=True, timer=timer))
        if cfg["macro"]["prefer_window"]:
            # No hand-off: a page never sees the mail, and the entry skips the wait for the app's answer.
            logger.info("ℹ️ archive: the window opens because macro.prefer_window is on")
        else:
            shown = hand_to_page(dict(doc, from_macro=True), cfg)
            timer.mark("handoff")
            if shown:
                timer.log(logger)
                return EXIT_OK
        from app.webapp.state import LocalFolders  # noqa: PLC0415 - only the window searches here
        from src.archive_window import show_notice, show_window  # noqa: PLC0415 - tkinter only when no page is open

        data = archive_sheet.rank_data(doc.pop("rank_input", None))
        doc.pop("ids", None)
        rank = (lambda: archive_sheet.rank(cfg, data, doc["roots"])) if doc.get("ok") and data is not None else None
        if rank is None:
            doc.pop("ranking", None)
        timer.mark("window_imports")

        def progress(stage: str) -> None:
            timer.mark(stage)
            if stage == "suggestions_shown" or rank is None:
                timer.log(logger)

        # Each save the window made: its timings, and the follow-up that runs once the window is gone.
        filed: list[tuple[StageTimer, Callable[[], dict[str, Any]], str]] = []

        def on_file(folder: str, category: Optional[str], duplicate: bool, date_prefix: str) -> dict[str, Any]:
            clock = StageTimer("file")

            def save() -> dict[str, Any]:
                saved, finish = save_one(cfg, entry_id, store_id, folder, category, duplicate, date_prefix, clock)
                filed.append((clock, finish, saved["folder_path"]))
                return saved

            return _guarded(save)

        show_window(doc, on_file, LocalFolders(cfg),
                    current_explorer=lambda: _guarded(lambda: archive_sheet.explorer_folder(cfg)),
                    rank=rank, progress=progress)
        for clock, finish, folder_path in filed:
            clock.mark("window_closed")
            after = _guarded(finish)
            if not after.get("ok"):
                # The window is gone, so a failure after the save gets its own notice rather than a log line alone.
                show_notice("Archived, with a problem",
                            "The mail is saved in %s.\n\n%s" % (folder_path, (after.get("error") or {}).get("message", "")))
    return EXIT_OK


def _setup_logging() -> None:
    """Log to ``outlook.log`` in the runtime-data folder, and to stderr when there is one (pythonw has none)."""
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)] if sys.stderr is not None else []
    try:
        handlers.append(logging.FileHandler(store.data_dir() / "outlook.log", encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s – %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S", handlers=handlers)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.outlook", description="The Outlook bridge.")
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in ("archive", "prepare", "file"):
        p = sub.add_parser(verb)
        p.add_argument("--entry-id", required=verb != "prepare")
        p.add_argument("--store-id", default="")
        if verb == "prepare":
            p.add_argument("--current", action="store_true", help="the mail open or selected in Outlook")
            p.add_argument("--defer-ranking", action="store_true",
                           help="answer before ranking, with what ranking reads, for a caller that ranks itself")
        if verb == "file":
            p.add_argument("--folder", required=True)
            p.add_argument("--category", default="")
            p.add_argument("--duplicate", action="store_true", help="file another copy of a mail that is already archived")
            p.add_argument("--date-prefix", choices=sorted(DATE_PREFIX_CHOICES), default="auto",
                           help="date the file name: auto (the folder's own form), on or off")
    sub.add_parser("show").add_argument("--message-id", required=True)
    sub.add_parser("explorer")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    # The interpreter's start-up and this module's imports, before any code of ours ran.
    startup = process_age_ms()
    timer = StageTimer("outlook")
    if startup is not None and argv is None:
        timer.add("startup", startup)
    args = _parser().parse_args(argv)
    timer.name = args.verb
    _setup_logging()
    cfg = config.load()
    timer.mark("config")
    if not features.enabled(cfg, "archive"):
        # No Outlook call of any kind: the block is off on this machine.
        _emit(error_document(ERR_FAILED, features.OFF_SENTENCE))
        return EXIT_REFUSED
    if args.verb == "archive":
        return archive(cfg, args.entry_id, args.store_id, timer)
    if args.verb == "prepare":
        if args.current == bool(args.entry_id):
            doc = error_document(ERR_FAILED, "prepare needs --current or --entry-id, not both")
        else:
            with _apartment():
                doc = _guarded(lambda: prepare(cfg, None if args.current else args.entry_id, args.store_id,
                                               args.defer_ranking, timer))
            timer.log(logger)
    elif args.verb == "file":
        doc = _file_verb(cfg, args, timer)
        return EXIT_OK if doc.get("ok") else EXIT_REFUSED
    elif args.verb == "explorer":
        with _apartment():
            doc = _guarded(lambda: archive_sheet.explorer_folder(cfg))
    else:
        with _apartment():
            doc = _guarded(lambda: show(cfg, args.message_id))
    _emit(doc)
    return EXIT_OK if doc.get("ok") else EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
