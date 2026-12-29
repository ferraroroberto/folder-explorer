# Quick reference: how folder-explorer works

folder-explorer shows where the space on a Windows PC's drives goes, and finds folders, documents and archived mail. A tray keeps a local web app running; the browser on this PC, or on a phone over the tailnet, is the screen. Scans read folder listings and write an index; the screens query that index. Installing it: [start-here.md](start-here.md).

## Processes

| Process | Started by | Does |
|---|---|---|
| Tray (`pythonw -m app.tray`) | `tray.bat`, by hand or at sign-in | starts the web app, or adopts one already answering, and respawns it if it dies (**Restart web app** replaces an adopted one too, if it runs from this checkout's `.venv`, and otherwise says it restarted nothing); holds the menu (**Rescan now**, **Restart web app**), the Quick search window |
| Web app (`python -m app.webapp`) | the tray, or `scripts\start.bat` without one | serves the page and the API, runs **Rescan** and the in-app schedule |
| Disk scan (`python -m app.cli scan`) | a scheduler or you | walks the roots and writes their indexes; a scan started in the app or the tray runs inside that process instead |
| Email stage (`python -m app.cli email index`) | every scan, the Scans tab, or you | indexes new and changed mail |
| Live mail pass (`python -m app.cli email live`) | the web app, once a minute while Outlook runs | indexes what is in the Inbox and Sent Items now ([scanning.md](scanning.md#the-live-mail-index)) |
| Duplicates run (`python -m app.cli duplicates run`) | the Scans tab, or you | hashes files of the same size ([duplicates.md](duplicates.md)) |
| Per-request children | the web app | one mail read (**Show all**), one Outlook step (`python -m app.outlook`) or one archive verb (`python -m app.cli email batch`) each |
| Markdown launcher (`pythonw -m app.launcher`) | File Explorer's **Open with** | opens one file in a `/doc` window |

One lock lets only one scan run at a time, and the email stage and the duplicates run each have one of their own ([run-state.md](run-state.md)).

## Ports

| Port | Serves | Notes |
|---|---|---|
| 8453 | the page and the API | `port` in `config.json`. HTTPS or plain HTTP, as below. `server` picks hypercorn (HTTP/2) or uvicorn (HTTP/1.1) |

The app opens no other port.

## Remote access

`remote_access` in `config.json`, also a switch in Settings, decides who can reach the app:

| Setting | Listens on | Protocol | Sign-in |
|---|---|---|---|
| `true` (default), a password set | every interface | HTTPS (the tailnet certificate, else a self-signed one the app makes) | other devices sign in; this PC never does |
| `true`, no password yet | this PC only | HTTP | none |
| `false` | this PC only | HTTP | none |

The certificate, password rules and wrong-password alert: [README, Remote access](../README.md#remote-access-phone).

## Where state lives

The **runtime-data folder** is outside the repository, in a folder named `folder-explorer`; `FOLDER_EXPLORER_DATA_DIR` or `FLEET_DATA_ROOT` move it ([where it is by default](setup-and-migration.md#where-the-state-lives)).

| State | Location | Kept across an update |
|---|---|---|
| Settings | `config.json`, or the file `FOLDER_EXPLORER_CONFIG` names | yes, setup only adds missing keys, after a backup |
| Secrets | `.env`, `config\app_password.json` | yes, never committed |
| Certificate | `webapp\certificates\` | yes |
| Mailbox registry | `mailboxes.json`, only with more than one mailbox | yes |
| Passkeys another device moves with (public keys only) | `passkeys.json` in the runtime-data folder | no: add the phone again |
| Scan history, saved searches, recent documents, cleanup shortlist, filing log, duplicate hashes and runs, move map | `state.sqlite3` in the runtime-data folder (`filed-gaps.jsonl` beside it after a failed log write) | yes |
| Disk and folder-search indexes, one per finished scan | `index\` in the runtime-data folder | yes, rebuilt by a scan |
| Email index | `emails.sqlite3` in the runtime-data folder, unless `email.index_path` names another app's | yes, rebuilding reads every mail again |
| Live mail index | `live_mail.sqlite3` in the runtime-data folder | yes, refilled from Outlook by itself |
| Logs, locks, view log, page bundle, replaced document copies | the runtime-data folder | yes |

What to copy to another PC: [setup-and-migration.md](setup-and-migration.md#what-to-copy).

## Restart matrix

The one restart command restarts the tray and the web app, and fails unless a new process serves `HEAD`:

```powershell
& .\.venv\Scripts\python.exe -m src.restart_check restart --port 8453
```

| You changed | Restart |
|---|---|
| Code under `src\` or `app\webapp\`, including the static files | the restart command (asset versions and the page bundle are made at start) |
| Code under `app\tray\` or `src\search_window\` | the restart command; **Restart web app** does not reload the tray |
| `app\cli\`, `app\launcher.py` or `app\outlook.py` alone | nothing, each run is a new process |
| A `requirements*.txt` file | `.\setup.bat`, then the restart command |
| `remote_access` or `server` | **Restart web app** in the tray menu, or the restart command |
| `port` | the restart command, with the new port |
| The first password, on an app that started on this PC only for want of one | the restart command, or **Restart now** in the Password sheet |
| Other settings, a changed password or the token | nothing |

A restart ends a scan or email run that the app or the tray started, and it then shows as interrupted. A duplicates run is its own process and keeps going. One started by a scheduler or from a terminal keeps running on the code it started with.

The running build is at `GET /api/version` and in the page footer. Compare it with `git rev-parse --short HEAD` before calling a change live. The app also checks for updates when it starts ([Update](install.md#update)).

## Go deeper

- [scanning.md](scanning.md): how a scan reads sizes without downloading, the index, and every reader and writer of a file.
- [folder-search.md](folder-search.md) and [email-search.md](email-search.md): how results are ranked.
- [archive.md](archive.md): filing mail from the app, the Outlook macro and the archive verbs.
- [service-api.md](service-api.md): the API other apps call.
- [layout.md](layout.md): where code goes.
- [install.md](install.md): update, migrate, uninstall.
