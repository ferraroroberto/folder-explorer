# Start here: install and run folder-explorer

This page takes folder-explorer from nothing to a running app on a Windows PC, one step at a time. Each step has a command, a check that it worked and what to do if it did not. Every command is for PowerShell, run in the cloned folder from step 2 on. How the app works once it runs: [quick-reference.md](quick-reference.md). Updating, migrating and uninstalling: [install.md](install.md).

A PC that already has an install is not a first install: use [Update](install.md#update) or [Migrate](install.md#migrate).

## 1. Check the prerequisites

You need Windows 10 or 11, Git, and Python 3.11 or newer with Tk (the tray's screenshot needs it). Node is optional (the page loads faster with it), and so are Tailscale (phone access, steps 10 and 11) and Outlook (classic) (the archive features).

```powershell
git --version
py -3 --version
py -3 -c "import tkinter; print(tkinter.TkVersion)"
```

- **Check:** all three print a version, and Python is 3.11 or newer. Without the `py` launcher, use `python` in place of `py -3`.
- **If it fails:** install Git for Windows or Python from python.org (with its Tcl/Tk option), open a new terminal and run the check again.

## 2. Clone the repository

```powershell
git clone https://github.com/ferraroroberto/folder-explorer.git
cd folder-explorer
```

- **Check:** `Test-Path .\setup.bat` prints `True`.
- **If it fails:** the message from `git` names the cause, usually the network or a `folder-explorer` folder that is already there. Leave an existing folder as it is and see [Migrate](install.md#migrate).

## 3. Preview setup

```powershell
.\setup.bat -WhatIf
```

- **Check:** it lists `would create` and `would install` lines, ends with exit code 0 and creates nothing. Items read `missing` or `unknown` at this point, which is expected.
- **If it fails:** no Python was found, or it is older than 3.11. Go back to step 1.

## 4. Run setup

```powershell
.\setup.bat
```

It creates `.venv`, installs the requirements, and creates `config.json` and `.env` from their samples when they are missing ([what it does](install.md#install)).

- **Check:** the output ends with `Setup complete: every required item is ok.` and the exit code is 0. An optional feature that is `off` is not a failure.
- **If it fails:** a `failed` line or a required item that is not `ok` names the problem. Fix it and run `.\setup.bat` again; a second run reports `unchanged` for what is already done.

## 5. Start the app

```powershell
.\tray.bat
```

It starts the tray icon, which starts the web app. Then ask the app which build it runs:

```powershell
curl.exe http://127.0.0.1:8453/api/version
git rev-parse --short HEAD
```

- **Check:** the first command answers JSON whose `git_sha` is what the second prints. The first start can take a few seconds.
- **If it fails:** run `.\scripts\start.bat` to start the app in a console and read the error. The tray's own logs are `tray.log`, `watchdog.log` and `webapp.log` in the [runtime-data folder](setup-and-migration.md#where-the-state-lives). A different `git_sha` means another copy of the app holds port 8453: stop here and ask the owner which one should run.

## 6. Choose what this PC runs

```powershell
Start-Process http://127.0.0.1:8453/
```

Press the gear for Settings. Under **Available features**, switch off every block this PC cannot run. Under **Folders to scan**, keep the default (every fixed drive and each OneDrive folder) or name your own. With the Email block on, add the email folders.

- **Check:** the page opens with the Search, Explore, Largest, Types and Scans tabs, and each Settings row shows the value you chose.
- **If it fails:** the page does not open when the app is not running, so repeat the check of step 5. A folder is refused when it does not exist, or is already covered by another entry.

## 7. Run the first scan

```powershell
& .\.venv\Scripts\python.exe -m app.cli scan
```

**Rescan** in the Scans tab does the same. A scan reads folder listings only, so it downloads nothing from OneDrive, apart from the email step that follows when email folders are set ([scanning.md](scanning.md#running-the-email-index)).

- **Check:** it exits 0 with a `✅` line naming each root, and the Explore tab shows each root's folders with sizes.
- **If it fails:** exit 1 means a root failed (the line above says why), 2 means another scan is already running, 3 means an unknown root.

## 8. Optional: start the tray at sign-in

```powershell
.\setup.bat -Startup
```

- **Check:** `& .\.venv\Scripts\python.exe -m src.install.startup status` exits 0 (`$LASTEXITCODE` prints `0`).
- **If it fails:** the `failed` line says why the shortcut was not written. Fix that and run the command again.

## 9. Optional: set the sign-in password and token (human)

Needed only to open the app from a phone. This PC never asks for either. The first command is also available in the app, as Settings → Security → Password; the second is run here once.

```powershell
& .\.venv\Scripts\python.exe -m src.password set
& .\.venv\Scripts\python.exe scripts\gen_token.py
```

The first asks the owner for a password twice and stores only its salted hash. The second writes a token into `.env` without printing it.

- **Check:** the first ends with `Password set`, the second with `new token saved to .env` or `a token is already set`.
- **If it fails:** the two entries differed or the password was empty, and nothing changed. Run it again.

## 10. Optional: issue the tailnet certificate for remote access (human)

With a password set (step 9) the app already serves the phone over HTTPS by this PC's IP with a self-signed certificate it makes on the first start; the browser asks to Proceed once. This step is for a tailnet, where the certificate is trusted without a warning and the app can be installed on the phone. Tailscale must be installed and signed in on this PC, with **HTTPS Certificates** switched on in the Tailscale admin console. `remote_access` is on by default ([what it changes](quick-reference.md#remote-access)).

```powershell
& .\.venv\Scripts\python.exe scripts\gen_tailscale_cert.py
.\tray.bat --restart
```

- **Check:** the restart exits 0 and `curl.exe -k https://127.0.0.1:8453/api/version` answers with the same `git_sha` as in step 5. From now on the app serves HTTPS only, with the tailnet certificate in place of the self-signed one.
- **If it fails:** `tailscale status failed` means Tailscale is not running or not signed in; a certificate refusal means HTTPS Certificates is still off. Until a password is set the app stays on this PC over plain HTTP and Settings says so.

## 11. Optional: sign in from the phone (human)

Install Tailscale on the phone and sign in to the same tailnet. Read this PC's tailnet name:

```powershell
tailscale status
```

On the phone, open `https://<this-pc>.<tailnet>.ts.net:8453/`, sign in with the password from step 9, then use **Share → Add to Home Screen**.

- **Check:** the phone shows the tabs, and the app opens from its home-screen icon.
- **If it fails:** no page means the phone is off the tailnet or step 10 is not done. A refused password slows down after five tries ([Remote access](../README.md#remote-access-phone)).

## Next

- How the app works behind the screens: [quick-reference.md](quick-reference.md).
- The Outlook macro and a nightly scan from a scheduler: [install.md](install.md#install).
- Update, migrate, uninstall: [install.md](install.md).

## For an agent

Work steps 1 to 7 in order, then step 8 if the owner wants it, and run each success check before the next step. Stop at the first check that does not hold, read its "If it fails" line and never repeat a failing command unchanged.

Stop and ask the owner at every step that only a person can do:

- **Step 6:** which feature blocks and folders this PC uses.
- **Step 9 (human):** the first sign-in secrets. The owner types the password; never invent one and never print `.env`.
- **Step 10 (human):** Tailscale sign-in, the HTTPS Certificates switch and the certificate.
- **Step 11 (human):** everything on the phone, including the first sign-in.

Never overwrite or delete an existing `config.json`, `.env`, `.venv` or `webapp\certificates\` to get past a failed step.
