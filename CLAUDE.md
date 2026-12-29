# Project Instructions

## This repository

folder-explorer: a public disk-space explorer, read-only apart from mail filing, the document editor and the moves to the Recycle Bin of Reclaimable and Duplicates. FastAPI + a static PWA on port 8453, a Windows tray, metadata-only scans of every fixed drive plus OneDrive into a per-scan SQLite index in the runtime-data folder. `README.md` carries remote access, scans and the feature list; `docs/start-here.md` the first install; `docs/quick-reference.md` processes, state and restarts; `docs/scanning.md` the scan method; `docs/layout.md` where code goes. Derived from project-scaffolding; its `CLAUDE.md` conventions apply.

**Hard rules for the scan (do not relax):**

- Metadata only. Never open, read or stat a file one by one; the directory-handle listing in `src/files/winfs.py` is the only reader, apart from the scoped exceptions below (mail, the document viewer and Duplicates).
- The one scoped exception, and only through `src/email/reader.py` (the only module that imports `extract_msg`; a test holds it), only for a `.msg` inside `email.roots`: the email stage reads new or changed mail (a child process, a per-run download budget, a failed file not retried until it changes; with `email.full_body` it also reads each mail already on this PC once more, never downloading one for that), "Show all" reads one mail by row id in a child process with a timeout, `email batch renumber` reads a mail's date, or its attachment names when mails share a number, only when the index has none, and `email subjects` (a dry run that renames nothing) and `email batch fix-cut-names` (the rename from it, with an undo log) read each mail's subject under the stage's download budget and lock. `email batch draft` with `reply_to.msg_path` has Outlook open that one `.msg` to build the reply, refused unless it resolves inside `email.roots` (a test holds it). Mail is opened by nothing else; the document viewer and Duplicates below are the only other readers.
- The archive verbs (`python -m app.cli email batch`, run by other local apps) and the Outlook bridge's `file` (`python -m app.outlook`, from the Archive sheet and the macro) are the only writers of mail files: they save, rename and delete only inside `email.roots` (`src/email/archiver/archive_paths.py` refuses anything else), make every COM call in their own process, never start a hidden Outlook (the bridge never starts one at all), and the verbs keep the JSON contract `tests/archive/test_consumer_contract.py` replays. The v1 archive API (`/api/v1/archive/*`, `app/webapp/routers/archive_v1.py`) is those same verbs run as the CLI's own child process for a caller on this PC, never an in-server Outlook call; its tests fake the child. The Inbox routes (`/api/v1/mail/inbox/*`, `app/webapp/routers/inbox_v1.py`) run the read-only `inbox-list` and `inbox-read` verbs the same way, on the same one-call lock, and their archive route is `dismiss` or `apply`. Never run either against a live mailbox in a test; the e2e instance runs with `FOLDER_EXPLORER_OUTLOOK=off`.
- The live mail index (`src/email/live/`, docs/scanning.md "The live mail index") reads the Inbox and Sent Items through Outlook only, in its own child process, attaching and never starting one; it stores at most 500 characters of text (with `email.full_body` also a word index of the body, no readable copy), drops a mail when a full listing no longer holds it, and logs no mail text. Its rows stay in `live_mail.sqlite3`, never in `emails.sqlite3`, whose readers take a row for a file. Tests use invented mail and never start its timer.
- The document viewer reads only through `src/docs/reader.py` (a test holds it): a `.md`/`.markdown`/`.html`/`.htm` up to 2 MB, the images beside it up to 10 MB, and for an HTML page the `.css`/`.js` beside it up to 2 MB each (never downloaded), looked up by root, scan id and item id, checked against a fresh listing of its folder before any byte is read. A cloud-only file is refused ("Only in OneDrive") and opened without recall; **Download and open** is the one hydrating path, one file per tap. Relative links and images resolve on the server and never leave their root. The render reads nothing from disk. An HTML page draws only in a frame sandboxed without `allow-same-origin`, and the sign-in gate refuses every API request from an opaque origin (`Origin: null`, or a cross-site no-cors fetch), loopback included (a test holds both). A document dropped on the window is matched to its indexed copy by name, size and modified time (`POST /api/doc/dropped/match`, index only); for a caller on this PC with the page's SHA-256 of the bytes it is otherwise found by reading, through the reader only, the indexed files of that name and a fresh listing of scanned folders (`src/docs/dropmatch.py`, one budget of 4 s and 3,000 folders, a cloud-only candidate never read, exactly one equal file opens, a test holds it); else it is rendered from the text the page read (`POST /api/doc/dropped/render`, no disk), read-only unless the browser gave the drop a file handle (the next rule); the page never sends a path. Tests use fixture files in a temp root and fake the listing and open seams, never a real placeholder.
- The document editor writes only through `src/docs/writer.py` (a test holds it), the only writer of a user file outside `email.roots`: the one Markdown or HTML file it opened, looked up by id, after the version check that refuses any change on disk since it opened; only the confirmed **Overwrite theirs…** replaces a newer copy, and backs it up first. Scope, caps and the round trip: docs/scanning.md "What opens a file". Tests save fixture files in a temp root; the e2e changes only the fixture's `journal.md` and `sketch.htm`.
- The one other writer of a user file is the page, never the server: a dropped Markdown or HTML file no scan covers is saved through the browser's own file handle for that drop (`app/webapp/static/doc/local-doc.js`, the only module that writes it, a test holds it), only after the version check and the browser's Save permission prompt on the reader's tap. The server gains no endpoint that takes or returns a client path and only renders the text the page sends. Tests and the e2e use a handle from the origin's private file system (the stand-in for a dropped one) and never edit a real document; the real Save prompt is checked by hand on a desktop Chromium with temp files.
- The open actions of Explore and Largest (`POST /api/open`) hand a path to Windows and read nothing: File Explorer for a folder, or the shell's `open` or `edit` verb, or File Explorer with the file selected. They run only for a caller on this PC (checked on the server), look the item up by root, scan id and item id (never a client path), and launch only through `src/windows/desktop.py`, the one module that may (a test holds it). Tests launch nothing: the unit tests replace its launch seams, and the e2e instance runs with `FOLDER_EXPLORER_DESKTOP=off` and fakes the route.
- The Markdown "Open with" launcher (`app/launcher.py`) never sends a path: it names the file by root, scan id, scanned folder id and name (`src/docs/launch.py`, the index read in its own process), and `POST /api/doc/find` answers this PC only, finding a file newer than the scan in one listing of that folder. Its window opens through `src/windows/desktop.py`. The association behind it is written only by `src/windows/file_assoc.py`, under `HKCU\Software\Classes` only (never HKLM, never admin), removed exactly by the off switch, and never touched by a test (a fake registry) or the e2e instance (`FOLDER_EXPLORER_DESKTOP=off`).
- Reclaimable (`src/reclaim/`, docs/reclaim.md) moves only to the Recycle Bin, only through `src/reclaim/recycle.py` (the only module that does, a test holds it), and never deletes for good: keep both guards (the bin's own settings and room read first; a progress sink that **raises**, since a returned failure code is ignored). A match is named by rule, root, scan id and item id, checked again on a fresh listing before the move, and never offered under an `automation` folder, a `.venv`, a linked worktree, a folder holding a lock file, the fleet's app-data folders or OneDrive (a OneDrive match moves only with the user's confirmed per-item override; online-only never). This PC moves at once; any other caller needs a passkey bound to the exact items. Tests fake the mover and use invented trees: never move a real file in a test.
- Duplicates (`src/duplicates/`, docs/duplicates.md) reads bytes only through `src/duplicates/hasher.py` (a test holds it), only to hash them, only in a run or a move the user asks for, without recall and after a fresh listing that refuses an online-only file, a link and every excluded place. Its moves go through Reclaimable's `run_checked`, with the kept copy held open against delete and each other copy re-read and proven identical first; never widen either guard. Tests hash invented or temp files and fake the mover.
- Never hydrate a OneDrive placeholder: no call that reads file data, no `GetCompressedFileSizeW` per file, no thumbnail or content sniffing.
- Junctions, symlinks and mount points are counted, never followed; the one exception is a configured root that is itself one, listed at its target (`winfs.name_root`).
- Scan output lives in the runtime-data folder (`src/runtime_data.py`), never in the repo.
- Public repo: tests and docs use invented names only. No real paths, file names or screenshots in the repo, issues or PRs.

## Run / restart

- **Restart recipe:** run the one command `.\.venv\Scripts\python.exe -m src.restart_check restart --port 8453` (`./.venv/Scripts/python.exe` in Git Bash; same in every shell), in the foreground. It runs this checkout's `tray.bat --restart` by absolute path, then polls `GET /api/version` (http or https) until a different process serves a `git_sha` matching `HEAD`, and exits non-zero otherwise. The bat runs the shared `tray_lifecycle.ps1` (kills this repo's tray subtree, reclaims port 8453 by command line, starts the tray; on a PC without that helper, `scripts/standalone_restart.py` does the same for this checkout). Never type the bare `tray.bat --restart`: it is not found from any shell here (by hand only `.\tray.bat` in PowerShell, `./tray.bat` in Git Bash), and Git Bash `cmd.exe /c "tray.bat --restart"` exits 0 having restarted nothing. A `/healthz` 200 alone proves nothing about the build. Agents may run this recipe without asking; it touches only this app.
- **Console:** `scripts\start.bat` / `python -m app.webapp` (no tray).
- **Scans:** `python -m app.cli scan` (disk walk, then the email stage); a nightly job in an external scheduler runs exactly that, so the in-app schedule stays `off` on this PC. `python -m app.cli email index [--root FOLDER]` runs the email stage alone under its own lock.
- The live signal is the Explore tree rendering the root's folders with sizes, not a health check.

**Not covered by the restart:** a scan the external scheduler or the CLI started keeps running in its own process and finishes on the code it started with. A scan started from the tray or the page runs inside that process and ends with it, shown as interrupted. The served build identity is in `/api/version` and the page footer.

## Verification gate

```
powershell -File scripts/verify-before-ship.ps1
```

Byte-compile, the unit tests, the e2e suite (`tests/e2e`, Chromium desktop + WebKit iPhone, four xdist workers in the gate, each with a disposable instance on a free port; set `FOLDER_EXPLORER_E2E_AUTOBOOT=1` to run it alone; it includes the runtime request check on the main page, its visible-minute budget in `.fleet.toml` `[request_budget]`), the runtime-write probe, the gate ratchets below and `scripts/dev/readme_index_ratchet.py` (README.md feature-bullet word count), owned by this repo.

## Gate ratchets

Each is a gate stage running a vendored script, configured in its `.fleet.toml` table; the rule, its exit codes and how to fix a hit are in `docs/<name>-ratchet.md`. Never raise a baseline to get green.

- `[static_ratchet]`: `docs/ratchets/code/static-ratchet.md`.
- `[test_value_ratchet]`: `docs/ratchets/testing/test-value-ratchet.md`. Runs after the unit tests, `new-test-value` only.
- `[comment_ratchet]`: `docs/ratchets/code/comment-ratchet.md`.
- `[docs_ratchet]`: `docs/ratchets/writing/docs-ratchet.md`.
- `[structure_ratchet]`: `docs/ratchets/code/structure-ratchet.md`.
- `[instruction_ratchet]`: `docs/ratchets/writing/instruction-ratchet.md`.
- `[doc_refs_ratchet]`: `docs/ratchets/writing/doc-refs-ratchet.md`.
- `[dead_code_ratchet]`: `docs/ratchets/code/dead-code-ratchet.md`.
- `[conventions_ratchet]`: `docs/ratchets/code/conventions-ratchet.md`.
- `[runtime_write_ratchet]`: `docs/ratchets/safety/runtime-write-ratchet.md`.
- `[usage_track_ratchet]`: `docs/ratchets/web/usage-track-ratchet.md`.
- `[ux_surface_ratchet]`: `docs/ratchets/web/ux-surface-ratchet.md`.
- `[design_lint_ratchet]`: `docs/ratchets/web/design-lint-ratchet.md`.
- `[request_budget_ratchet]`: `docs/ratchets/web/request-budget-ratchet.md`. Carries recorded debt, which only shrinks; the other baselines are empty.
- `[install_standard_ratchet]`: `docs/ratchets/machine/install-standard-ratchet.md`.
- `[port_host_ratchet]`: `docs/ratchets/machine/port-host-ratchet.md`.
- `[clean_tree_ratchet]`: `docs/ratchets/machine/clean-tree-ratchet.md`.
- `[personal_data_ratchet]`: `docs/ratchets/safety/personal-data-ratchet.md`.
- `[glossary_ratchet]`: `docs/ratchets/writing/glossary-ratchet.md`.
- `[security_ratchet]`: `docs/ratchets/safety/security-ratchet.md`. semgrep, pip-audit and gitleaks are isolated tools on `PATH`.

## CI expectations

No `.github/workflows/`: the local gate is the contract. Report CI as **unknown**, never green.

## UX surface

- design spec applies: yes
- paths:
  - app/webapp/static/**/*.css
  - app/webapp/static/**/*.{js,html}
- key views:
  - /          (Search, Explore, Largest, Types and Scans tabs, the bottom nav, the Settings sheet)

Each tab leads with its own vendored `home-head` (tab title + context line + theme toggle + Settings gear); the shared toolbar moves into the active tab after its header and is absent on Search and Scans. Search and Explore are declared wide views (`.fleet.toml` `[design] wide_views`). Tokens in `app/webapp/static/styles/tokens.css` follow `~/.claude/design.md` + `design.dark.md`; `/design-sync` reports drift. Every control carries a constant `data-track`, every `<dialog>` a `data-track-view`.

- **Surface map.** A visible change updates its entry in `docs/ux-surfaces.yaml` in the same PR.

## Vendored components

`.fleet.toml` `[vendored]` lists every file copied from project-scaffolding with its scaffold commit. Re-vendor with `/propagate-vendored`; never edit a vendored copy here. `scripts/gen_tailscale_cert.py` is copy-to-adapt, not vendored. App icons come from the scaffold's `brand/folder-tree.svg` via `scripts/dev/gen_icons.py` (needs a project-scaffolding checkout beside this repo); the outputs are committed.

## Naming

Before naming anything, read the fleet glossary (`docs/fleet-glossary.md`) and this repo's `GLOSSARY.md`. The glossary ratchet (`fleet_ratchets.glossary_ratchet`) in the gate fails a new use of a word either lists under _Avoid_.
