# Duplicates

**Largest → Duplicates** lists files that are byte for byte the same, and reduces a group to the copy you keep: the others go to the Recycle Bin of the PC. Nothing is deleted for good.

Finding them reads files, which the scan never does. It is one of the few places the app reads a file's bytes, and it happens only when you ask: **Scans → Duplicate files → Find duplicates**, or `python -m app.cli duplicates run` (exit 0 done, 1 failed, 2 another run is going).

## What is compared

Files of the same size, **50 MB or more**, across every root with a finished scan. The threshold is `duplicates.min_mb` in `config.json`.

Never read or listed:

- an online-only file, so nothing is ever downloaded;
- everything [Reclaimable never offers](reclaim.md#never-offered): `automation` folders, `.venv`, linked git worktrees, the fleet's app-data folders, the Recycle Bin;
- installed programs and their data: Windows, Program Files, ProgramData, AppData, `node_modules`, `site-packages`, and anything in a dot-folder;
- hidden and system items, and what is inside a hidden folder;
- a file whose own folder holds a lock file (`*.lock`, `Singleton*`): something is using it. A lock file further up does not count.

A copy in OneDrive that is on this PC is read and can be the one you keep, but is never moved: moving it would remove the cloud copy too. A file Windows holds under more than one name (a hard link) is listed but not moved, since moving one name frees nothing.

## A run

It runs in its own windowless process under its own lock, so one run goes at a time, and writes its progress to the run history in `state.sqlite3`.

1. **Both ends:** the first and last 1 MB of every file that shares its size with another.
2. **In full:** every byte of the files whose size and ends agree, as SHA-256.

Before a file is opened, a fresh listing of its folders checks that it is where and as the scan saw it and that no exclusion applies now. The open asks Windows not to recall data, so a placeholder the listing missed fails instead of downloading.

Hashes are kept in `state.sqlite3` by path, size and modified time. A file that has not changed is not opened again, and an interrupted run loses nothing. The log is `duplicates.log` in the runtime-data folder.

## The list

Built from the current indexes and the stored hashes, with no file opened. Groups are the files whose full hashes agree, the largest reclaim first; the 100 groups that free most are listed. Two paths that reach one file (a hard link, or a folder two roots reach) are one copy, never a group.

A copy whose size or modified time changes leaves its group at the next scan. A new file joins one at the next run.

## Keeping one copy

Tap the copy to keep, then confirm. A move names every file by root, scan id and item id; no path comes from the page. It holds the scan lock, so it waits while a scan runs. Then:

1. The kept file is checked on a fresh listing, **held open** so that nothing can delete, rename or write it, and read in full. If any of that fails, nothing in the group moves.
2. Each other file is checked the same way and read in full. It moves only if it is a different file with the same bytes.
3. What passed goes through Reclaimable's mover and its bin guards ([a move](reclaim.md#a-move)), while the kept file is still held. The indexes are then corrected ([totals](reclaim.md#totals-after-a-move)).

Reading the copies again takes as long as reading them: seconds for hundreds of MB, longer for tens of GB. A phone that gives up waiting does not stop the move; open the list again to see what it did.

This PC moves with no passkey. Any other device needs the sign-in and a [passkey](reclaim.md#from-another-device) for each move, bound to which copy is kept and which move.

## Tests

No test moves a real file or reads one of yours: the runs and moves use an invented drive whose files hold bytes in memory, with the mover replaced (`tests/duplicates/`). The reader itself is tested on temp files, including that a held file cannot be deleted, renamed or written.
