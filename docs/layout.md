# Layout

Shape `webapp-tray` (see `.fleet.toml`).

```
folder-explorer/
├── app/                        # entry points and the web layer
│   ├── cli/__main__.py         # `python -m app.cli scan|roots|email|folders|duplicates`: scans, the email index and duplicate finding with no app running
│   ├── cli/email_batch.py      # `email batch <verb>`: the archive verbs' flags, JSON document and exit codes
│   ├── cli/archive_gate.py     # `email batch` with the Outlook archive block off: one JSON refusal, exit 2, before any Outlook code loads
│   ├── cli/folders.py          # `folders search --json`: folder search for another app, one JSON document
│   ├── cli/mail_lookup.py      # `email lookup --json`: the mail lookup for an agent skill, asked of the running app over loopback
│   ├── launcher.py             # `pythonw -m app.launcher <file>`: the Markdown "Open with" handler (names the file by its
│   │                           #   scanned folder, asks the app for its id, opens the /doc window)
│   ├── outlook.py              # `python -m app.outlook`: the Outlook bridge (the macro's entry, the Archive
│   │                           #   sheet's prepare and file, Find in mailbox), each verb in its own process
│   ├── tray/                   # `pythonw -m app.tray`: the tray that owns the web app
│   │   ├── tray.py             # menu (left click: Quick search or Open), adopt-or-spawn, watchdog, breadcrumbs
│   │   ├── respawn.py          # adopt-or-spawn, the menu restart and the watchdog's on_wedge, every spawn through the one RespawnGuard
│   │   ├── single_instance.py  # vendored: named-mutex single instance + start lock
│   │   └── watchdog.py         # vendored: retry-with-backoff, health watchdog, breadcrumb log
│   └── webapp/
│       ├── __main__.py         # `python -m app.webapp`: the fleet bind rule, tailnet cert renewal, serve.run
│       ├── server.py           # FastAPI app: routers, sign-in gate, gzip, cache-busted static mount
│       ├── bind.py             # feeds the vendored remote_bind this app's port and password; page_base, cert_host
│       ├── feature_gate.py     # `require(block)`: the router dependency that answers 404 while a feature block is switched off
│       ├── auth.py             # loopback-exempt bearer gate and /api/login, with the login lock-out; `require_this_pc`, the dependency of a PC-only route
│       ├── manager.py          # the tray's webapp process: spawn, probe, stop
│       ├── build.py            # the process's build identity (git SHA, start time, asset hash)
│       ├── state.py            # the open-index pool, its housekeeping, the one path-to-scan place lookup, and the folder search the route, the sheet and the window share
│       ├── serve.py            # vendored HTTP/2 launch module (hypercorn, uvicorn fallback)
│       ├── routers/            # browse (tree, folder, top, percentile, types, summary), docs (the document viewer), search, emails, scans, settings,
│       │                       #   archive (the Archive sheet and the macro's hand-off), search_v1 (the
│       │                       #   versioned search, moved-folder, mail lookup, flagged-mail and filed-mail API other apps call, docs/service-api.md), archive_v1 (the archive
│       │                       #   verbs over HTTP, each run as the CLI's child), inbox_v1 (the Inbox's list, one mail with its attachments, and archiving it, on archive_v1's one-Outlook-call lock), explorer_v1 (the front File Explorer folder, for a caller on this PC), shortlist (the cleanup shortlist: files marked in Largest, in state.sqlite3), reclaim (Reclaimable's list and move, and the passkey routes), duplicates (the identical files' list, the run button and keeping one copy), data_structure (Settings > Data structure's GET /api/schema)
│       └── static/             # the PWA: index.html, one ES module per view, app.css, tokens.css, icons;
│                           #   state.js also holds the page's view of the feature blocks (`isOn`, and `data-features-off` on `<html>`, which app.css reads to hide a block's `[data-feature]` parts);
                          #   parts/icon-sprite.html is the inline icon sprite and parts/settings-dialogs.html the Settings page and its setting sheet, each spliced into index.html where its include line stands;
│                           #   body-state.js is the Search preview's "Show all" load state (docs/body-state.md);
│                           #   doc.html + doc-page.js the /doc window, doc-view.js the viewer body it shares with doc-sheet.js (an HTML page in a sandboxed frame)
│                           #   doc-edit.js the editor both share (doc-conflict.js its conflict screen, doc-confirm.js the app's confirm
│                           #   sheets, md-source.js its DOM-free text helpers); doc-answer.js names a failed API answer for both;
│                           #   doc-drop.js takes a Markdown or HTML file dropped on the window (drop-files.js its DOM-free request builders,
│                           #   doc-handoff.js hands a rendered one, and its file handle, to the /doc window it opens in)
│           ├── shared/         # api, state, fmt and theme: what every view imports
│           ├── styles/         # the app's tokens and view stylesheets
│           ├── icons/          # favicon and the installed-app icons
│           ├── search/         # the Search tab: the box, preview, side parts, query words and the Archive card
│           ├── explore/        # the folder tree and its item actions
│           ├── largest/        # the largest files and the cleanup shortlist
│           ├── types/          # bytes and share per extension
│           ├── scans/          # scan cards, the email index card among them
│           ├── settings/       # Settings, its folder lists and its defaults
│           ├── doc/            # the /doc window and the document sheet: viewer, editor, the shared View/Edit controller
│           │                   #   (doc-host.js) and a dropped file no scan covers (local-doc.js, local-text.js)
│           ├── duplicates/     # duplicates.js (the sheet and keeping one copy) and duplicates-scans.js (the Scans card)
│           ├── filters/        # filter-trigger.js: the Filters & sort button's count badge and accessible name, shared by the Explore and Search sheets
│           └── _vendored/      # fleet UI components, byte-for-byte from project-scaffolding
├── src/                        # logic, never imports app/
│   ├── archive_window/         # the macro's Archive window (Tk), shown by default or when no page is open on this PC: model (what each
│   │                           #   control shows and does, no Tk), finder (Find a folder: Quick search's folder search, browsing,
│   │                           #   which folders can take the mail; no Tk), theme (the app's tokens.css), work_area (the monitor's work area), view (the widgets; keeps the window and its buttons inside the work area)
│   ├── search_window/          # the tray's Quick search window (Tk): model (rows and states, no Tk), client (the web app's
│   │                           #   local API, its only source), view (the widgets, the archive window's theme)
│   ├── docs/                   # the document viewer: reader (the only reader of a document's bytes, with the size,
│   │                           #   link and cloud-only checks), locate (a relative link fenced to its root, then its
│   │                           #   id in the index), render (markdown-it + Pygments to HTML and an outline; no disk), html_frame (an HTML page's
│   │                           #   sandboxed srcdoc: the files beside it inlined, links by id; no disk)
│   │                           #   and writer (the editor's only writer: the opened file only, after its version check);
│   │                           #   launch (the launcher's path to root, scan, folder id and name, read from the index);
│   │                           #   listing (Search's Documents mode: every indexed Markdown and HTML file across the roots, and the match of a dropped file by name, size and time, from the index; no disk),
│   │                           #   dropmatch (the file a dropped one is when the scan lacks it exactly: edited or new, found by its SHA-256 through the reader, one time and folder budget)
│   ├── duplicates/             # byte-identical files (docs/duplicates.md): candidates (from the index, with the exclusions), check (the fresh
│   │                           #   listing before a read or a move), hasher (the only reader), stage (the run, its lock and history), repository
│   │                           #   (hashes and runs in state.sqlite3), groups (the view's list), move (keep one, through reclaim/move.py)
│   ├── email/                  # the email part: settings, query parser, search, relaxed (the tiers below an exact
│   │   │                       #   match, docs/email-search.md), sanitize, body, schema (emails.sqlite3), bodies (the opt-in full-body word index), manifest, stage, indexer (lock + history),
│   │   │                       #   and the archive: naming, archive (the .msg writer), archive_paths
│   │   │                       #   (the email-folder guard), archive_settings, mailboxes, repository,
│   │   │                       #   suggester, renumber, archive_sheet (the Archive sheet's suggest and file),
│   │   │                       #   filed_log (which mails were filed on which day, in state.sqlite3)
│   │   ├── archiver/subject_audit.py # `email subjects`: the read-only dry run for names cut by the old reply-prefix rule (`fix-cut-names` renames from it)
│   │   ├── batch/              # the archive verbs: verbs (plan, apply, mailboxes, renumber), fix_cut_names, revert,
│   │   │                       #   dismiss, inbox_read (the Inbox's list, one mail, one attachment), draft, send, find, sync, move, common (the envelope)
│   │   ├── live/               # the live mail index (Inbox and Sent Items now): live_index (its own file, live_mail.sqlite3, and how fresh it is), live_pass
│   │   │                       #   (one pass: drop what left, read what arrived), live_schedule (the web app's minute timer, one child per pass)
│   │   └── reader.py           # the only module that opens a file (a .msg; its callers: scanning.md, "What opens a file")
│   ├── outlook/                # every COM call: client, drafts, sending (the one Send), syncing, stores, process,
│   │                           #   live (the live folders' listing and one mail's facts, for the live mail index),
│   │                           #   attachments (one mail's text and attachment bytes),
│   │                           #   bridge (attach, the mail at hand, a mail by its ids, Display)
│   ├── installer.py            # vendored: what `setup.bat` runs (docs/install.md); the app's own inputs are the `[install]` table of .fleet.toml
│   ├── installer_migrate.py  # vendored: `setup.bat -MigrateFrom` (docs/install.md#migrate), loaded by path, never imported by the app
│   ├── installer_declaration.py  # vendored: parses [install.migrate] / [install.endpoint]; installer_migrate.py loads it by path
│   ├── installer_inplace.py  # vendored: `setup.bat -Replace` and `-InPlace`, run from a temporary copy beside installer_migrate.py and installer_declaration.py
│   ├── ports_scan.py           # vendored from project-scaffolding, never edited here: which TCP ports have a listener, a refused, timed-out or partial scan being unknown, never free (the installer reads it through installer_migrate.py)
│   ├── install/                # the entries that table declares, standard library only: startup (the opt-in Startup shortcut to tray.bat),
│   │                           #   probes (sign-in token and password, app answering: the checklist's app-specific rows)
│   ├── (vendored)              # build_info, compression, login_alert, login_lockout, no_window, notify/, password, pooled_http, remote_bind, runtime_data, schema_routes, security_routes, shell_etag, subject_text, usage_log, js_bundle
│   ├── failures.py             # what a failed run says to the page: the kind of error, never its text
│   ├── api/
│   │   ├── archive_api.py          # the v1 archive contract: outcomes, acknowledged vs confirmed, the envelope
│   │   ├── inbox_api.py            # the v1 Inbox contract: the read states, and the path-safe id of a mail
│   │   ├── local_session.py        # the HTTP session every process here uses to call this app's own server over loopback
│   │   ├── mail_lookup.py          # the v1 mail lookup contract: the fields as one query, the merge of both mail indexes, the verdict
│   │   ├── search_api.py           # the v1 search contract: its states, hit shapes and the page link
│   │   ├── static_versioning.py    # the fleet hash stamped on every asset URL; splices a page's `<!--include x.html-->` fragments
│   │   ├── secret_compare.py       # the one constant-time secret comparison
│   │   ├── secrets_env.py          # the sign-in secrets in .env
│   │   └── this_pc.py              # is a client address one of this machine's own addresses (the PC through its tailnet name)
│   ├── files/
│   │   ├── atomic_write.py         # the one atomic writer: text (config.json, .env) and bytes (a saved Markdown file); unique temp, cleanup on failure; swap_in renames a built file
│   │   ├── runtime_files.py        # mkdir, lock-file open and SQLite connects for a path a caller names; raises on a path under a code folder
│   │   └── winfs.py                # metadata-only directory listing and the cloud-state classifier
│   ├── windows/
│   │   ├── child.py                # runs one of this app's own modules as a windowless, UTF-8 child (an archive verb, a mail read, the email stage)
│   │   ├── com_apartment.py        # the one COM apartment set-up (com_apartment()), used by every module that starts COM
│   │   ├── desktop.py              # PC-only: open a mail in Outlook, a folder in File Explorer, a /doc app window
│   │   ├── explorer_window.py      # PC-only: the open File Explorer windows' shown tabs and the foremost one (its folder, for the Archive sheet and window; desktop.py reuses it)
│   │   ├── window_front.py         # PC-only: wait for the opened Explorer window, bring it to the front, log the timings
│   │   ├── file_assoc.py           # PC-only: the per-user Markdown "Open with" registration (HKCU only) and its state
│   │   └── macro_home.py           # the macro sheet's setup: the primary checkout and the user's FOLDER_EXPLORER_HOME (read-only)
│   ├── settings/
│   │   ├── config.py               # config.json with defaults and validation
│   │   ├── features.py             # the feature blocks (email, archive, documents): their keys, which are on, and whether each can run on this machine
│   │   ├── roots.py                # default roots (fixed drives + OneDrive), deduplicated; the path-inside-a-folder tests, by spelling and by volume serial and file ID
│   │   └── data_structure.py       # Settings > Data structure: which of the app's own SQLite files are shown (read by the vendored schema_routes.py)
│   ├── search/
│   │   ├── folder_match.py         # how a search word matches: accent folding, one-edit spellings, near-match score
│   │   ├── folder_search.py        # folder search over every root's index: the tiers from the words' subtrees, folders of people
│   │   └── search_tiers.py         # the exact / partial / similar / closest tiers folder and email search rank by, and word similarity
│   └── scan/
│       ├── folder_moves.py         # the move map: folders that left their path between two scans, by file ID (docs/scanning.md, "The move map")
│       ├── folder_resolve.py       # where a stored folder path is now: found, moved, candidates or gone
│       ├── index.py                # every query over an index, and the open-index pool
│       ├── scanner.py              # the walk and the index writer
│       ├── scan_lock.py            # the cross-process scan lock and its free / held / unreadable probe
│       ├── scan_runner.py          # one-at-a-time scan runs, the background worker and the schedule
│       ├── store.py                # scan history and current index per root (state.sqlite3)
│       ├── run_state.py            # the run state: one derive function over a run row and its lock (docs/run-state.md)
│       └── stage_timer.py          # per-stage millisecond breadcrumbs (the macro's entry, the ranking) and the process's age
├── tests/                      # unit tests on invented fixture trees; tests/e2e is the browser suite (one browser context per projection and worker shared by its cases, reset between cases, so the run
│                               #   leaves few loopback sockets in TIME_WAIT; a case that jumps the page's timers takes `clock_page`, and one whose helper installs the clock itself takes `own_page`, each a context of its own, since a clock belongs to the whole context and the reset fails a case that leaves one on the shared context;
│                               #   `_port_pool.py` heads a failure on `ERR_ADDRESS_IN_USE` with PORT POOL EXHAUSTED; `_progress_log.py` appends the gate's per-test timings to the primary checkout's log),
│                               #   tests/archive the archive verbs over a fake Outlook (and the consumer contract),
│                               #   tests/unit/tray the tray's respawn path over a fake clock and process table,
│                               #   tests/unit/install the installer on temp checkouts, the standalone restart, and the clean-pull and AllSigned checks,
│                               #   tests/unit/scan what a scan logs: the progress heartbeat over a fake clock, each root's result as it ends,
│                               #   tests/unit/harness the e2e harness's own checks (the port-pool failure naming),
│                               #   tests/unit/search folder search: matching, accents and near words, the tiers and their timing on a large synthetic index,
│                               #   tests/unit/repo checks over the repo's own source (each shared rule spelled in one module),
│                               #   tests/duplicates runs and moves over an invented drive whose files hold bytes in memory, and the reader on temp files,
│                               #   tests/e2e/_surface.py (vendored) is the `surface(page, id)` hook: a no-op in the gate, and under the design review's capture a test that calls it records that open surface in light and dark,
│                               #   tests/unit/js the front-end state tables under Node (run by tests/unit/core/test_body_state_js.py)
├── scripts/                    # the gate, the vendored ratchets (the UX surface one with its map generator), this
│                               #   repo's own readme_index_ratchet.py (README feature-bullet word count), gen_icons,
│                               #   gen_tailscale_cert, gen_token, the vendored test value run ledger and weekly burst (unit_ledger, spawn_probe, weekly_burst, run-weekly-burst.bat), standalone_restart (tray.bat --restart on a PC without the shared
│                               #   tray helper, and the owned ports tray.bat reads from the config; the tray's restart of a server it did not start uses its ownership rule), disposable_webapp (the throwaway
│                               #   scanned instance on a free port that the e2e suite and the design review's synthetic run both boot) and
│                               #   design_review_synthetic (prints that instance's URL for `/design-review --synthetic` and `measure --e2e`)
├── assets/                     # tray icon and Stream Deck tile from scripts/dev/gen_icons.py, and ArchiveMacro.bas
│                               #   (the Outlook macro template, no paths)
└── docs/                       # this file, start-here.md (the first install, numbered steps), quick-reference.md (processes, ports, state, restart matrix), install.md (what setup does, update, migrate, uninstall), setup-and-migration.md (reference: the machine-local settings and state files, what to copy and edit on a move, the retired tools, the feature blocks), scanning.md, service-api.md (the v1 search and archive API), folder-search.md, email-search.md, desktop-open.md, ux-surfaces.yaml (the UX surface map, the one source) with the ux-surface-map.md page generated from it
```

## Where new code goes

- Anything that reads the disk, the index or the scan history goes in `src/`, testable without FastAPI. `src/` never imports `app/`.
- A route is a thin wrapper in `app/webapp/routers/` over a `src/` call.
- A front-end view is its own module in `app/webapp/static/`, imported by `main.js` with a relative path (the cache-busting stamp only rewrites relative imports).
- A shared UI component comes from project-scaffolding's `_vendored/`, copied verbatim and declared in `.fleet.toml` `[vendored]`; never edit a vendored file here.
- A test goes in `tests/` on an invented tree (`tests/fixture_tree.py`), never real paths or names.

The structure ratchet holds files to 1,000 lines, functions to 100, directories to 40 modules and the root folders to the shape.
