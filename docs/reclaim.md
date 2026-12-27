# Reclaimable

**Largest → Reclaimable** lists space that is safe to take back, found by fixed rules on names and paths, and moves what you confirm to the Recycle Bin of the PC. It never deletes anything for good. Space is freed only when you empty the Recycle Bin.

The list is read from the scan indexes alone, across every root with a finished scan, when the sheet opens. A whole drive takes several seconds.

## Rules

The table is `RULES` in `src/reclaim/rules.py`. Sizes are on disk; each rule lists its 200 heaviest matches, and its total counts every match. A match inside another matched folder counts once, in the outer one.

| Rule | What matches | Moves |
| --- | --- | --- |
| Python caches | `__pycache__`, `.pytest_cache`, `.ruff_cache`, `.mypy_cache` | together |
| node_modules | beside a `package.json` | together |
| pip and npm caches | `AppData\Local\pip\cache`, `AppData\Local\npm-cache`, `AppData\Roaming\npm-cache` | together |
| build and dist | beside a project manifest (`package.json`, `pyproject.toml`, `Cargo.toml` and the like) | together, with every folder listed |
| Temp files and crash dumps | items of a temp folder (`AppData\Local\Temp`, `Windows\Temp`) with no write for 7 days, and `*.dmp` files | together |
| Old installers and archives | `.msi`, `.exe`, `.zip`, `.7z` directly in a `Downloads` folder, not changed for 90 days | together |
| Older Playwright browsers | in `ms-playwright`, a browser build with a newer build of the same one beside it | together, with every folder listed |
| Recycle Bin | its size | report only |
| Model files held twice | the same name and size (50 MB or more) in two model caches; contents are not compared | report only |

Every match that can move has its own button, and every rule with one has **Move all** (the listed matches). For build and dist and older Playwright browsers the confirm names every folder and states the risk: a build folder can hold source files, and a project may pin an older browser.

`node_modules`, `build` and `dist` are never matched inside Windows, Program Files, ProgramData, AppData, a dot-folder (an editor's extensions) or another `node_modules` or `site-packages`: those belong to installed programs.

## Never offered

- anything under a folder named `automation`, or under or holding a `.venv`;
- anything in or holding a linked git worktree (a folder with a `.git` **file**; an ordinary checkout's `.git` folder does not count);
- a folder holding a `*.lock`, `index.lock` or `Singleton*` file anywhere below it, and such a file itself. Many `node_modules` ship a `yarn.lock`, so they are held back;
- `C:\sqlite`, the fleet data root and this app's runtime-data folder;
- anything already in the Recycle Bin.

Listed but with no move, with the reason:

- an online-only file, or a folder holding one: deleting a placeholder deletes the cloud copy;
- anything in OneDrive, also when it is on this PC too: moving it removes the cloud copy (see the override below);
- a folder the scan could not read all of.

### Moving something in OneDrive anyway

A match held only for being in OneDrive has **Move anyway**, and a rule with several has one button for all of them. Its confirm names every item and says the cloud copy is removed too. The override is part of each confirmed item in that one request (and of what a passkey answers); it lifts the OneDrive refusal and nothing else, so an online-only file, the never-offered list and both bin guards still refuse. Without it, nothing in OneDrive moves.

### Trying again

A line about an item that did not move has **Try again** when the cause can pass: the move failed (usually something had it open), it could not be listed, or it did not fit in the bin; a request turned down because a scan is running has it too. It asks through the same confirm. A move that is not confirmed, and what Windows would delete for good, are never offered again.

[Duplicates](duplicates.md) moves through the same lock, guards and mover, with its own checks in place of the rules, and has no OneDrive override.

## A move

A move names each item by rule, root, scan id, kind and item id; no path comes from the page. It holds the scan lock, so it waits while a scan runs. Then, for each item:

1. **Checked again on disk** (`src/reclaim/verify.py`), by directory listings only: it is still there, reached through no junction or link, none of the exclusions applies now (OneDrive aside, for a confirmed override), and the rule still matches (the manifest is still beside it, nothing wrote to the temp item since, a newer browser build still exists). Anything that cannot be listed is a refusal.
2. **Guarded** (`src/reclaim/recycle.py`, in a windowless child process): refused when the drive has no Recycle Bin, when the bin is switched off for it (its setting or a policy), when its size limit cannot be read, or when the item does not fit beside what the bin already holds.
3. **Moved** with the shell's `IFileOperation`, whose progress sink stops anything about to be deleted instead.

Both guards are needed. Probed on Windows 11:

- On a drive with no Recycle Bin the sink sees an item without the "will recycle" flag. Returning a failure code from the sink does **not** stop the delete; raising an exception does.
- A file too big for the bin still reaches the sink **with** the flag, and is then destroyed. Only reading the bin's limit first prevents that.
- A bin near its limit drops its older items for good to make room, so an item must fit beside them.
- A junction inside a moved folder goes with it; its target is untouched.

Each item answers `moved`, `refused`, `failed` (it is still there: usually something has it open) or `not_confirmed` (no answer, or it went without the bin naming it; nothing after it is attempted).

## Clean all

**Clean all** at the top of the sheet moves every rule that moves together (Python caches, node_modules, pip and npm caches, temp files and crash dumps, old installers and archives) after one confirm that gives the item count, the size on disk and one line per rule. It sends one move request per rule, in the sheet's order, each of the rule's listed matches that can move, so every request is checked, guarded and corrected as a move on its own. A progress line names the rule being moved, and the result lists each rule with how many moved and every item that did not.

- It never sends the Recycle Bin or model files (report only), nor build and dist or older Playwright browsers, which move from their own group after their folders are listed; the confirm says how many are left. Nothing in OneDrive is in it.
- A rule with more than 200 matches moves its 200 listed ones; the confirm counts the rest as following in a later run.
- A refused or failed item, or a request the server turns down (a scan is running), is reported under its rule and the next rule still runs.
- A move that is **not confirmed**, or a request with no answer or a server error, stops the run: nothing after it is attempted, as the mover itself stops after an item that vanished without reaching the bin. The unattempted rules are listed as such.
- From another device each rule asks its own passkey, after a tap on **Continue**, so an answer always follows a tap. Cancelling a passkey, or closing the sheet at a Continue, stops the run.
- On this PC the run continues if the sheet is closed; a reload ends it after the rule being moved.

## Totals after a move

The current index is never changed in place. A corrected copy without the moved items is written (`<root>-<scan id>.r1.sqlite3`), and the scan's row is pointed at it, so Explore, Largest, Types and search are right at once. The scan id and every item id stay the same. On a large drive the copy takes a few seconds. The next scan replaces it as usual.

The moved bytes are still on the disk, in the Recycle Bin, until it is emptied.

## From another device

This PC moves with no passkey. Any other device needs the sign-in and, for each move, a passkey (Face ID, a fingerprint or a PIN) answering a one-time challenge bound to exactly the items shown.

To add a device:

1. On the PC: **Settings → Passkeys → Allow a new device for 5 minutes**.
2. On the device, signed in at the certificate's HTTPS name: **Settings → Passkeys → Add a passkey for this device**.

One device per window. Removing one is done on the PC. Passkeys need `remote_access` with its certificate; the public keys are kept in `passkeys.json` in the runtime-data folder, and the `webauthn` package comes from `requirements.txt` (`setup.bat` installs it).

## Tests

No test moves a real file: the mover, the Windows facts it reads and the pre-move listing are all replaced, over an invented tree (`tests/unit/reclaim/`). The passkey is exercised with real keys and signatures against the server's own verification, and in the browser with Chromium's virtual authenticator.
