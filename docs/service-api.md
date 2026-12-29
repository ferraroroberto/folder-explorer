# Service API (v1)

folder-explorer is the fleet's one folder and email search and its one archive. Another app on this PC calls it over HTTP instead of keeping its own index or spawning its CLI. Search comes first, then finding a moved folder, the mail lookup, the flagged-mail and filed-mail lists and the front File Explorer folder; the archive verbs follow, under [Archive](#archive). The contract below is version 1: a field is only ever added to it, never renamed or removed, while `schema_version` stays 1. `src/api/search_api.py` owns the states and hit shapes; `tests/api/search/test_search_api_v1.py` pins them, flagged and filed mail included.

## Calling it

- Base: `http(s)://127.0.0.1:8453` (HTTPS when remote access is on; the certificate names the tailnet host, so a loopback caller skips verification or calls the tailnet name).
- A caller on this PC (loopback, or this PC's own tailnet or LAN address) needs no sign-in, as long as its request names this PC: an address, `localhost`, the computer's name or the certificate's name. A request over loopback that names any other host, or that carries a header a proxy or tunnel sets (`X-Forwarded-For`, `Forwarded`, `X-Real-IP` and the like), signs in like another device. Any other device sends `Authorization: Bearer <token>` from `/api/login`, like the page.
- The mail lookup answers a caller on this PC only.
- The search and mail routes are reads: none writes the index, the email database or a user file. The archive routes write, and answer a caller on this PC only.
- folder-explorer down shows as a failed request (connection refused, timeout). A search answer always says which case it is through `state`; an empty list with `state: "ok"` really is "no match".

## The search envelope

Every answer is one JSON object that starts with:

| Field | Meaning |
| --- | --- |
| `schema_version` | `1` |
| `state` | `ok`, `not-configured`, `indexing` or `error` |
| `reason` | why the state isn't `ok` (plain text for a person), else `null` |

| `state` | HTTP | When |
| --- | --- | --- |
| `ok` | 200 | the part searched; no match is still `ok`, with an empty list |
| `not-configured` | 503 | this PC can't search that part: no roots, no finished scan yet, no email folders set, no email index |
| `indexing` | 503 | the part has nothing to search yet and its first scan or email index is being built |
| `error` | 500 | the index is there but couldn't be read; `reason` carries the error |

A query parameter out of range answers 422 (FastAPI's validation body, no envelope). A non-`ok` answer still carries the route's own fields, empty.

## `GET /api/v1/search/status`

Each part's state, for a settings card or a health line. Always `state: "ok"` (the route itself answered).

```json
{"schema_version": 1, "state": "ok", "reason": null,
 "folders": {"state": "ok", "reason": null, "roots": 3, "scanned": 3, "scanning": false, "run": "ok"},
 "emails": {"state": "ok", "reason": null, "count": 1234, "run": "ok"},
 "live_emails": {"state": "ok", "reason": null, "count": 210, "fresh": true, "as_of": "2025-10-14T09:14:05+02:00", "pending": 0}}
```

`roots` is the roots set up, `scanned` those with a finished scan, `scanning` whether a scan runs now (a scan in progress still answers from the last finished index). `count` is the mails in the email index. `run` is the part's run state (`idle`, `running`, `ok`, `failed`, `interrupted` or `unknown`, [run-state.md](run-state.md)): a caller reads it instead of matching the `reason` text.

A part with nothing to search yet says why in `reason`, and `run` tells the cases apart:

| `state` | `run` | `reason` starts |
| --- | --- | --- |
| `indexing` | `running` | `the first scan is running`, or `the first email index is being built` (email stays `indexing` until a run has finished `ok`, though the index file exists from the run's start) |
| `not-configured` | `failed` | `the first scan failed: ...`, `the first email index run failed: ...` |
| `not-configured` | `interrupted` | `the first scan did not finish: ...`, `the first email index run did not finish: ...` (the process died) |
| `not-configured` | `unknown` | `can't tell whether the first scan is still going: ...` (the lock could not be read) |
| `not-configured` | `idle` | `no root has a finished scan yet`: nothing has been scanned |

An email index no run built (imported) or one owned by another app (`email.index_path`) is `ok` as it is.

## `GET /api/v1/search/folders`

| Parameter | Default | |
| --- | --- | --- |
| `q` | `""` | words, split on spaces or `;`. Folders holding every word come first, then the other tiers (below). No words answers `ok` with no results. |
| `limit` | 30 | 1 to 200 |
| `within` | none | a folder path; repeat it for several. Only those folders and everything below them are searched (a root's own path keeps the whole root). It is also the fast path: a scoped search reads an id range, not every folder on every drive. |

Matching is the Search tab's (docs/folder-search.md): case and accents never matter, and results come in tiers that never interleave, `exact` (every word), `partial` (at least half), `similar` (at least half counting a near spelling) and, only when nothing else matched, up to 20 `closest` folders by name. A folder of people (subfolders named like email addresses) folds into one result (`folder_search.prune_people`), and a folder two roots reach is listed once (docs/folder-search.md#one-row-per-folder; `folder_search.onedrive_prevails` off also lists a OneDrive folder under its drive).

```json
{"schema_version": 1, "state": "ok", "reason": null, "query": "alpha budget",
 "results": [{"root": "d", "root_name": "D:", "kind": "local", "id": 812, "name": "Budget",
              "path": "D:\\Clients\\Alpha\\Budget", "depth": 3, "tier": "exact", "score": 1.0, "size": 48000, "files": 4, "people": 0}],
 "total": 1, "truncated": false, "needs_rescan": [], "missing": [], "page": "/#search?mode=folders&q=alpha%20budget"}
```

| Result field | |
| --- | --- |
| `root`, `root_name`, `kind` | the scan root's key, display name and kind (`local` or `synced`) |
| `id` | the folder's id in that root's current index (changes with each scan) |
| `name`, `path` | the folder's own name and its full path on disk; a caller folds `path` onto its own placeholders |
| `depth` | levels below the root (the root is 0) |
| `tier` | `exact`, `partial`, `similar` or `closest`; results are sorted tier first |
| `score` | 0 to 1: the mean of the words' scores, 1 for an exact word, lower for a near one, 0 for a missing one; for `closest`, how alike the names are |
| `size`, `files` | bytes and file count under the folder at the last scan |
| `people` | for a folder of people, how many people folders it holds, else 0 |

`total` counts every match before `limit`; `truncated` says a cap cut the list. `needs_rescan` names roots whose index predates folder search. `missing` lists the `within` paths no scanned root holds. `page` is this app's Search tab for the same words, relative to its address.

## `GET /api/v1/folders/resolve`

Where the folder behind a stored path is now, for an app that keeps links to folders. `path` is the absolute path as the caller has it; without one the answer is 422. It answers in the [search envelope](#the-search-envelope); `answer` says which case it is, and is `null` when `state` isn't `ok`. It reads no file and writes nothing.

```json
{"schema_version": 1, "state": "ok", "reason": null, "query": "D:\\Clients\\Alpha\\Budget", "answer": "moved",
 "path": "D:\\Clients\\Alpha 2025\\Budget", "moved_at": "2026-02-03T01:42:10+01:00", "candidates": [],
 "truncated": false, "nearest_existing": null}
```

| `answer` | Means | Carries |
| --- | --- | --- |
| `found` | the path exists | `path`, spelled as on disk |
| `moved` | proven to be the same folder elsewhere: a scan saw its file ID leave the old path, an index lists the ID at the new one, and the disk confirms it there | `path`, and `moved_at`, when the scan that noticed ran |
| `candidates` | not proven, but some folders may be it; a person picks | `candidates`, `nearest_existing` |
| `gone` | no such folder and none that looks like it | `nearest_existing` |

A path below a moved folder resolves through it, and moves chain over any number of scans. Each candidate is `{path, name, match}`, at most 10, best first (`truncated` says there were more), and each exists on disk:

| `match` | |
| --- | --- |
| `moved` | a folder that was once at this path, but not the only one that was |
| `name` | the same name (case and accents aside) under `nearest_existing`; more of the old path's other names first, then the closest |
| `words` | a sibling whose name holds every word of the old name |

`nearest_existing` is the deepest folder on the way to the path that still exists, followed to its new place when that part of the path moved.

A move shows once a scan has run after it, and only for a folder an earlier scan listed with its ID: until then the answer is `candidates` or `gone`. A move to another volume is a new folder, and a folder in the Recycle Bin is `gone`. A path outside every root, or in a root with no finished scan, is `not-configured` with that in `reason`, never `gone`. When the disk can't say (the drive is missing, access denied) the state is `error`. How moves are recorded: [scanning.md](scanning.md#the-move-map).

## `GET /api/v1/search/emails`

| Parameter | Default | |
| --- | --- | --- |
| `q` | `""` | the Search tab's query: words (prefix matches from two letters, a single letter matches only itself), `"phrases"`, `-word`, `OR`, and the operators in the README. Empty lists the newest mails. |
| `sort` | `relevance` | or `newest` |
| `offset` | 0 | for the next page |
| `limit` | 30 | 1 to 200 |
| `facets` | `false` | `true` adds the sender, folder and year counts on the first page; they cost most of a broad query's time |

Relevance is `bm25(emails_fts, 10, 3, 3, 1)` (subject, sender, recipients, preview); ties go to the newest mail. A query with fewer exact mails than `limit` also lists the lower tiers, `partial`, `similar` and, only when nothing else matched, `closest`, never interleaved; operators, `-word` and phrases are required in all of them ([email-search.md](email-search.md)).

```json
{"schema_version": 1, "state": "ok", "reason": null, "query": "budget",
 "hits": [{"id": 17, "subject": "Q4 \ue000budget\ue001 draft", "from_name": "Ana Lopez", "from_addr": "ana@example.com",
           "recipients": "leo@example.org", "date": "2025-10-14T09:12:00+02:00", "folder": "D:\\Mail\\Clients\\Northwind",
           "path": "D:\\Mail\\Clients\\Northwind\\001 - Q4 budget draft.msg", "filename": "001 - Q4 budget draft.msg",
           "snippet": "Here is the revised \ue000budget\ue001 for…", "flagged": true, "attachments": 2, "size": 412000,
           "tier": "exact", "score": 1.0}],
 "total": 3, "truncated": false, "notes": [], "facets": null, "marks": {"start": "\ue000", "end": "\ue001"},
 "page": "/#search?mode=emails&q=budget"}
```

| Hit field | |
| --- | --- |
| `id` | the mail's row in the email index |
| `subject`, `snippet` | with each match wrapped in `marks.start` / `marks.end` (private-use characters no mail contains): escape the text first, then turn the marks into highlights |
| `from_name`, `from_addr`, `recipients`, `date` | as indexed; `date` is ISO 8601 |
| `folder`, `path`, `filename` | where the `.msg` sits on disk |
| `flagged` | the mail was flagged in Outlook |
| `attachments`, `size` | the attachment count and bytes, or `null` on an index without those fields |
| `tier`, `score` | `exact`, `partial`, `similar` or `closest`, and 0 to 1, as for folders |

`total` counts every exact match, or, once lower tiers are listed, every mail listed; `truncated` says their cap (200) cut it. `notes` lists operators the index has no field for (left out, never faked) and a query the index refused. A caller wanting a mail's full text or an Outlook action uses this app's page, through `page`.


## `GET /api/v1/search/live-emails`

The mail in Outlook's Inbox and Sent Items now, answered from the live mail index alone, so a lookup takes milliseconds and no Outlook call. It is separate from the archive search: a mail that is filed leaves this answer and shows in `/api/v1/search/emails`. How it is kept: [scanning.md](scanning.md#the-live-mail-index).

`q`, `sort`, `offset` and `limit` are those of `/api/v1/search/emails`, with the same matching and tiers. `in:inbox`, `in:sent` and `in:<mailbox alias>` narrow it. There are no facets.

```json
{"schema_version": 1, "state": "ok", "reason": null, "query": "budget",
 "hits": [{"id": 5, "message_id": "a1@example.com", "mailbox": "default", "in": "inbox", "subject": "Q4 \ue000budget\ue001 draft",
           "from_name": "Ana Lopez", "from_addr": "ana@example.com", "recipients": "Leo <leo@example.org>",
           "date": "2025-10-14T09:12:00+02:00", "snippet": "Here is the revised \ue000budget\ue001 for…", "flagged": false,
           "attachments": 1, "size": 412000, "tier": "exact", "score": 1.0}],
 "total": 1, "truncated": false, "notes": [], "marks": {"start": "\ue000", "end": "\ue001"},
 "fresh": true, "as_of": "2025-10-14T09:14:05+02:00", "pending": 0,
 "folders": [{"mailbox": "default", "folder": "inbox", "state": "ok", "reason": null, "as_of": "2025-10-14T09:14:05+02:00",
              "fresh": true, "pending": 0}]}
```

| Field | |
| --- | --- |
| `message_id` | the Internet Message-ID without brackets, which the archive verbs take; the row `id` lasts only while the mail stays in the folder |
| `mailbox`, `in` | the mailbox's alias (`default` without a registry) and `inbox` or `sent` |
| `fresh` | every folder was listed in full within the last two minutes; `false` means mail may have arrived or left since `as_of` |
| `as_of` | the oldest folder's last full listing, `null` while a folder was never listed |
| `pending` | mails seen in Outlook and not read into the index yet, so a miss is not proof while it is above 0 |
| `folders` | the same per folder; `state` is `ok`, `failed` or `outlook-off` (Outlook isn't running), with the `reason` |

An index that is out of date still answers `ok`, with `fresh: false`. Before any folder has been listed the answer is `indexing`, or `not-configured` with the reason (switched off, no email folders set, Outlook not running). `GET /api/v1/search/status` carries the same under `live_emails`.

## `GET /api/v1/mail/lookup`

The one way to find a mail from another app or an agent skill: it asks the archive and Outlook's Inbox and Sent Items together, from the two indexes alone (no Outlook call, no file opened), and answers in well under a second. Use it instead of scanning mail. `/api/v1/search/emails` and `/api/v1/search/live-emails` stay for paging through one of them. It answers a caller on this PC only (403 elsewhere). `src/api/mail_lookup.py` owns the contract; `tests/api/search/test_mail_lookup_v1.py` pins it.

| Parameter | Default | |
| --- | --- | --- |
| `from` | none | words of the sender's name or address, in any order; every one must match |
| `subject` | none | words of the subject; every one must match |
| `after`, `before` | none | first and last day, both included: `2025`, `2025-06` or `2025-06-30` |
| `q` | none | free text over subject, sender, recipients and the first 500 characters (the whole mail with [`email.full_body`](scanning.md#the-full-body-index)); the operators of `/api/v1/search/emails` work too |
| `sort` | `newest` | or `relevance` |
| `limit` | 30 | 1 to 200; there is no paging, narrow the question instead |

The fields combine: a mail must match them all. None given lists the newest mail. A date that is no date, `after` later than `before`, or a field with no letter or digit answers 422 with the reason in `detail`, never a list with that filter left out.

```json
{"schema_version": 1, "state": "ok", "reason": null, "query": "from:\"ana\" subject:\"budget\"",
 "hits": [{"id": "YTFAZXhhbXBsZS5jb20", "message_id": "a1@example.com", "places": ["archive", "inbox"], "mailbox": null,
           "subject": "Q4 budget draft", "from_name": "Ana Lopez", "from_addr": "ana@example.com",
           "recipients": "leo@example.org", "date": "2025-10-14T09:12:00+02:00", "snippet": "Here is the revised budget for…",
           "folder": "D:\\Mail\\Clients\\Northwind", "path": "D:\\Mail\\Clients\\Northwind\\001 - Q4 budget draft.msg",
           "flagged": false, "attachments": 2, "size": 412000, "tier": "exact", "score": 1.0, "open": "/api/emails/17/body"}],
 "truncated": false, "notes": [],
 "sources": {"archive": {"state": "ok", "reason": null, "fresh": true, "as_of": "2025-10-14T03:00:00+02:00", "age_s": 22445,
                         "pending": 0, "total": 1, "body_missing": null},
             "live": {"state": "ok", "reason": null, "fresh": true, "as_of": "2025-10-14T09:14:05+02:00", "age_s": 20,
                      "pending": 0, "total": 1, "body_missing": null}}}
```

`body_missing` is `null` unless `email.full_body` is on; then it counts the mails of that index searched by their first 500 characters only, and `notes` says so when the question has free words. A mail found only by words deep in it is an `exact` hit like any other; its `snippet` is still the first 500 characters.

**Read `state` before an empty list.** Only `ok` makes it a "no such mail":

| `state` | HTTP | Means |
| --- | --- | --- |
| `ok` | 200 | every index in use was read and is up to date |
| `stale` | 200 | every index was read, but one is behind (`fresh` false) or still has mails to read (`pending`): the hits are good, a miss is no proof |
| `partial` | 200 | mails were found, but one index could not be read, so there may be more |
| `unknown` | 503 | an index could not be read and nothing was found |
| `not-configured` | 503 | this PC keeps no mail index |

`reason` says which index and why. An index the owner switched off does not hold the verdict back; `sources` still shows it as `not-configured`.

| Hit field | |
| --- | --- |
| `id` | the mail's stable id: its Message-ID in the form the [Inbox routes](#the-id) take. It survives filing and re-indexing; `null` for a mail that carries no Message-ID |
| `message_id` | the plain form, which the archive verbs take |
| `places` | where this answer found it: `archive`, `inbox`, `sent`. A mail filed and still in Outlook is one hit; one filed in two folders is two, with the same `id` |
| `mailbox` | the mailbox's alias for a mail found only in Outlook, else `null` |
| `subject`, `snippet` | plain text with no match marks; `snippet` is the first 500 characters of the mail |
| `folder`, `path` | the `.msg` on disk, `null` for a mail found only in Outlook |
| `open` | the route that returns the full text, relative to this app's address: follow it as it is, never build it. `null` for a mail only in Sent Items, or one in the Inbox with no Message-ID, which no route reads |
| `tier`, `score` | as in the search: `partial` and `similar` hits hold only some of the words of `q`. The `closest` look-alikes a search offers when nothing matched are never listed here |

| Source field | |
| --- | --- |
| `as_of`, `age_s` | when that index was last complete and how many seconds ago; `null` when that isn't known (an index another app owns), which counts as not fresh |
| `fresh` | the archive's last full run is under 36 hours old; the live folders were listed within two minutes |
| `pending` | mails seen but not read into the index yet |
| `total` | that index's matches, before `limit` |

### From the command line

From this app's folder, for an agent skill:

```
.\.venv\Scripts\python.exe -m app.cli email lookup --from "ana lopez" --subject budget --after 2025-06 --json
```

`--from`, `--subject`, `--after`, `--before`, `--text` (the `q` above), `--sort` and `--limit` are the parameters above. It asks the running app and prints the same document, so with the app down it says `unknown`. Exit codes: 0 answered, 1 the question can't be searched for (`error.message` says why), 2 bad flags, 3 nothing found but the index is behind (`stale`), 4 no mail index here, 5 `unknown`.

## `GET /api/v1/mail/flagged`

The mails flagged in Outlook (`flag_status` 2, the "follow up" flag; a mail marked done is not in the list), for an app that turns them into tasks. It reads the same email index as the search and writes nothing. It answers in the [search envelope](#the-search-envelope) with the same states; a caller tells "nothing is flagged" (`ok`, `total` 0) from "can't tell" by `state`.

| Parameter | Default | |
| --- | --- | --- |
| `offset` | 0 | for the next page |
| `limit` | 200 | 1 to 200 |

Mails come oldest first (`date_sent`, then `id`), so a backlog drains in arrival order and a new flag lands at the end. Offset paging can shift if a mail is unflagged between two calls; a caller that repeats its pass picks up what moved. `total` counts every flagged mail, before paging.

```json
{"schema_version": 1, "state": "ok", "reason": null, "total": 1,
 "mails": [{"id": 17, "path": "D:\Mail\Clients\Northwind\001 - Q4 budget draft.msg", "filename": "001 - Q4 budget draft.msg",
            "folder": "D:\Mail\Clients\Northwind", "subject": "Q4 budget draft",
            "sender": "Ana Lopez <ana@example.com>", "from_name": "Ana Lopez", "from_addr": "ana@example.com",
            "date": "2025-10-14T09:12:00+02:00", "preview": "Here is the revised budget for the fourth quarter."}]}
```

| Mail field | |
| --- | --- |
| `id` | the mail's row in the email index |
| `path`, `filename`, `folder` | where the `.msg` sits on disk |
| `subject` | as indexed, not trimmed |
| `sender` | the raw sender as indexed; `from_name` and `from_addr` are its two halves |
| `date` | as indexed, ISO 8601 |
| `preview` | the full indexed text preview, not the 200-character snippet the search hits carry |

An index with no `flag_status` column (one built before flags were read) answers `not-configured` with that in `reason`, never an empty list; re-indexing the email folders adds the column.

## `GET /api/v1/mail/filed`

The mails filed between two days, for an app that reports on a period. A filing is a `.msg` this app saved: from the Archive sheet, window or macro, or by `apply`. A mail copied into an email folder by hand is not one. It answers in the [search envelope](#the-search-envelope) with only two states, `ok` and `error`: it reads this app's own filing log (`src/email/archiver/filed_log.py`, in `state.sqlite3`), never the email index, so an index owned by another app or being rebuilt changes nothing. Sign-in is the flagged list's: none on this PC, the token elsewhere.

| Parameter | Default | |
| --- | --- | --- |
| `from` | required | first day, `YYYY-MM-DD`, local |
| `to` | required | last day, `YYYY-MM-DD`, local, included |
| `offset` | 0 | for the next page |
| `limit` | 200 | 1 to 200 |

A `from` or `to` that is missing or not a day, or `from` after `to`, answers 422.

```json
{"schema_version": 1, "state": "ok", "reason": null, "total": 1, "since": "2026-02-01",
 "mails": [{"path": "D:\\Mail\\Clients\\Northwind\\001 - Q4 budget draft.msg", "filename": "001 - Q4 budget draft.msg",
            "folder": "D:\\Mail\\Clients\\Northwind", "message_id": "q4-draft@example.com",
            "subject": "Q4 budget draft", "filed_at": "2026-02-03T09:12:00+01:00"}]}
```

| Field | |
| --- | --- |
| `since` | the first fully recorded day, `YYYY-MM-DD`; `null` only on an `error` where the log can't be read |
| `total` | every mail filed in the window, before paging |
| `mails` | oldest filing first |
| `path`, `filename`, `folder` | where the `.msg` is. `path` is spelled as `apply`'s result spells it in `files` |
| `message_id` | the Internet Message-ID without angle brackets, as `apply` spells it; `""` for a mail that carries none |
| `subject` | the mail's subject when it was filed |
| `filed_at` | when it was filed, ISO 8601 with the local offset |

**A window that starts before `since` is incomplete.** Mail filed before the log started has no record, and nothing is backfilled, so `ok` with `total` 0 there means "not recorded", never "nothing was filed". `since` is the day after the log's first use, because that first day was recorded only in part; its mails are still listed.

A listed mail follows what this app does to its file: `revert` removes it, and `renumber` and `email subjects fix-cut-names` (with its undo) give it the new path. `filed_at` never changes, and the email stage never touches the log. A file moved or deleted outside this app stays listed where it was filed.

`error` (500, `reason` says which) means the list can't be trusted for those days, so it is empty and must not be counted. Either the log can't be read, or a write to it failed. A failed write never fails the filing, revert or rename that caused it; it is noted in `filed-gaps.jsonl` in the runtime-data folder. A filing that could not be recorded puts its own day in doubt; a removal or rename that could not be recorded puts that day and every earlier one in doubt. The note stays until its line is deleted from that file.

## `GET /api/v1/explorer/folder`

The folder shown in the foremost File Explorer window (its shown tab, never a hidden one), for an app that wants "the folder I have open" (a task's Folder field). It answers a caller on this PC only, reads no file and writes nothing; the one read of the windows lives in `src/windows/explorer_window.py`, which the Archive sheet's own route also uses, and `tests/webapp/test_explorer_api_v1.py` pins the answers with the read faked. Unlike the sheet's route it does not keep to the email folders: any folder answers. It is not the search envelope: there is no `reason` on success, and every failure is `state: "error"` with its own `code`.

```json
{"schema_version": 1, "state": "ok", "folder_path": "D:\\Clients\\Alpha"}
```

| `code` | HTTP | When |
| --- | --- | --- |
| none (`state: "ok"`) | 200 | `folder_path` is the absolute path of the front folder window |
| `no_explorer_folder` | 404 | the shell answered and no File Explorer window shows a folder; a window with no filesystem path (This PC, Network, Control Panel, Recycle Bin) does not count, so a made-up path is never answered |
| `explorer_unavailable` | 502 | Windows could not be asked which folders are open; try again, it is not "nothing is open" |
| `not_this_pc` | 403 | the caller is not on this PC; no window is read |

An error carries `reason` in plain text for a person.

## Archive

`src/api/archive_api.py` owns the outcomes and the envelope; `tests/archive/api/test_archive_api_v1.py` pins them.

Each route runs the CLI's own verb (`python -m app.cli email batch <verb>`, or `email index`) as a windowless child with a timeout, so the semantics are the CLI's (`app/cli/email_batch.py`) and an Outlook dialog hangs that child, never the server. One Outlook verb runs at a time; a second call while one runs answers `busy`. The routes answer a caller on this PC only (anything else is `not_this_pc`, 403), and an instance started with `FOLDER_EXPLORER_OUTLOOK=off` refuses them (`outlook_off`, 503). Bodies are JSON; an unknown field or a value out of range answers 422 (FastAPI's validation body, no envelope) before any child runs.

### The answer

Every route answers one object:

| Field | Meaning |
| --- | --- |
| `schema_version` | `1` |
| `verb` | `plan`, `apply`, `revert` or `index` |
| `outcome` | `done`, `not-found`, `refused` or `error` |
| `code` | why the outcome is not `done`, else `null`: the archiver's own error code (`bad_input`, `mailbox_unknown`, `outlook_unavailable`, `run_failed`, a mail's `not_in_inbox`, …) or this API's (below) |
| `reason` | the same in plain text, else `null` |
| `acknowledged` | the archiver answered with its document, so the call was received and ran to its end |
| `confirmed` | `apply` / `revert`: the `message_id` of every mail whose own result is `ok` |
| `failed` | `apply` / `revert`: `{message_id, code}` of every mail that is not |
| `result` | the archiver's own document, unchanged (`mails`, `results`, `renumbered`, …), or `null` when it gave none |

Acknowledged and confirmed are separate on purpose. `acknowledged: true` says the verb ran; a mail is filed only when it is in `confirmed`. `acknowledged: false` (`timeout`, `no_answer`, `spawn_failed`, `schema_mismatch`) says nobody can tell what was written: `plan` again before retrying, never assume either way. After an `apply`, `POST /api/v1/archive/index` for each folder filed into is what confirms the email index holds the new mails.

| `outcome` | HTTP | When |
| --- | --- | --- |
| `done` | 200 | the verb ran and every mail in it is confirmed (a `plan` is `done` when it listed) |
| `not-found` | 404 | what the call named is not there: an unknown mailbox (`mailbox_unknown`, `mailbox_not_in_outlook`), a `plan` that named only mails the folder does not hold, an `apply` / `revert` whose every mail is not where the verb looks (`not_in_inbox`, `not_in_sent`, `not_in_archive_folder`) |
| `refused` | 422 / 503 / 409 / 403 | declined before anything was touched: `bad_input` (422), the archiver cannot start (`config_missing`, `mailbox_registry_invalid`, `outlook_unavailable`, `com_unavailable`, `outlook_off`: 503), `busy` (409), `not_this_pc` (403) |
| `error` | 207 / 502 / 504 / 500 | it ran and did not end well: `partial` (207, some mails confirmed, the rest in `failed`), `failed` (502, none confirmed), `timeout` (504), `no_answer` / `spawn_failed` / `schema_mismatch` (502), `run_failed` or an unknown code (500, the walk broke part-way: mails may be filed, plan again) |

### `POST /api/v1/archive/plan`

Ranks archive folders for the mails of the Inbox, or of Sent Items. `result` is the CLI's plan document.

| Field | Default | |
| --- | --- | --- |
| `candidates` | 10 | ranked folders per mail, 0 to 100; 0 lists the mails with no ranking |
| `message_ids` | `[]` | plan only these mails, looked up by Internet Message-ID |
| `since` | none | local time, `YYYY-MM-DD` or `YYYY-MM-DDTHH:MM` |
| `search` | `[]` | text the subject, sender, recipients or preview must hold; all must match |
| `ref` | none | only the mail stamped with this `X-Archive-Ref` |
| `folder` | `inbox` | or `sent` |
| `mailbox` | registry default | an alias of `mailboxes.json` |

### `POST /api/v1/archive/apply`

Files each decided mail: writes its `.msg` into the folder, moves it out of the Inbox and tags it. Body: `decisions` (the CLI's list of `{message_id, folder_path, date_prefix: true|false|"auto", source?}`; a `folder_path` outside the email folders fails that mail as `bad_decision` and writes nothing), `renumber` (default `false`: renumber each folder written into and report the old-to-new map under `result.renumbered`), `category`, `mailbox`.

### `POST /api/v1/archive/revert`

Undoes an apply: deletes the files and puts each mail back in the Inbox. Body: `items` (`[{message_id, files}]`; an `apply` result's `results` works as is), `renumber`, `category` (the one the apply used), `mailbox`.

### `POST /api/v1/archive/index`

Re-indexes one folder inside the email folders (`email index --root`), so the email index confirms what an `apply` filed there. It takes the email lock only, never waiting behind a disk scan. Body: `root` (a folder path), `wait` (seconds to wait for another email run, default 60, at most 600). `result` is `null`: the outcome is the answer. `done` means indexed; `busy` (409) another email run held the lock past `wait`; `not_in_email_folder` (422) the folder is outside the email folders; `email_index_not_set_up` (503); `failed` (500) the re-index broke.

## Inbox

`src/api/inbox_api.py` owns the states and the ids; `tests/archive/api/test_inbox_api_v1.py` pins them. For an app that works the owner's Outlook Inbox (a mail the owner sent himself from the phone, a screenshot) instead of rebuilding Outlook access. Each route runs the CLI's own verb (`email batch inbox-list`, `inbox-read`, `dismiss` or `apply`) as a windowless child through the one-Outlook-call lock the archive routes share, so a second call while one runs answers `busy`.

The three reads change nothing in Outlook: no mail is marked read, moved or tagged, and an attachment is written only to a scratch file that is removed when the call ends. No mail text, subject or attachment name is logged. They sign in like the search routes (none on this PC, the token elsewhere). An instance started with `FOLDER_EXPLORER_OUTLOOK=off` answers `not-configured` and runs nothing.

A read answers in the [search envelope](#the-search-envelope) with its own states, and `ok` is the only one that carries mail:

| `state` | HTTP | When |
| --- | --- | --- |
| `ok` | 200 | the Inbox was read; an empty `mails` list really is an empty Inbox |
| `not-found` | 404 | no mail with that id is in the Inbox (moved or filed since the list, or not an id this API issued), or the mail has no such attachment |
| `outlook-unavailable` | 503 | Outlook is not running or does not answer, the mailbox has no store in it, or pywin32 is missing; open Outlook and call again |
| `not-configured` | 503 | this PC can't read the Inbox: no `config.json`, an invalid `mailboxes.json`, or Outlook actions switched off for the instance |
| `busy` | 409 | another Outlook call is running |
| `too-large` | 413 | an attachment over the 20 MB cap; `size` says how large |
| `error` | 500 / 502 / 504 | the call ran and failed, or the archiver gave no answer (`reason` says which) |

### The id

A mail is named by `id`: its Internet Message-ID as unpadded URL-safe base64, so one containing `/` still fits a path. Each listed mail also carries `message_id`, the plain form the archive verbs (`/api/v1/archive/plan`, `apply`) take. An id outlives the mail's place in the Inbox but not its stay in it: once the mail is archived the id is `not-found`.

## `GET /api/v1/mail/inbox`

| Parameter | Default | |
| --- | --- | --- |
| `limit` | 30 | 1 to 200 |

The newest mails first (by the time they were received), read off the Outlook store without walking the rest of the Inbox.

```json
{"schema_version": 1, "state": "ok", "reason": null, "skipped_no_message_id": 0,
 "mails": [{"id": "YUBleGFtcGxlLmludmFsaWQ", "message_id": "a@example.invalid", "date": "2026-03-03T08:00:00+01:00",
            "sender": "ana@example.com", "subject": "Screenshot", "attachments": 1}]}
```

| Mail field | |
| --- | --- |
| `date` | when it was received, ISO 8601 with the local offset |
| `sender` | the sender's SMTP address |
| `subject` | as Outlook holds it, `Re:` and `Fwd:` kept |
| `attachments` | the count Outlook reports, inline images included |

A mail with no Message-ID has no identity to name it by, so it is left out and counted in `skipped_no_message_id`.

## `GET /api/v1/mail/inbox/{id}`

One mail, with its text. The body is the plain text Outlook renders, with `\n` line ends, cut to 20,000 characters (`body_truncated` says it was).

```json
{"schema_version": 1, "state": "ok", "reason": null,
 "mail": {"id": "YUBleGFtcGxlLmludmFsaWQ", "message_id": "a@example.invalid", "date": "2026-03-03T08:00:00+01:00",
          "sender": "ana@example.com", "recipients": "leo@example.org", "subject": "Screenshot",
          "body": "Here it is.", "body_truncated": false, "attachments": [
            {"n": 1, "name": "screenshot.png", "type": "image/png", "size": 184320, "inline": false}]}}
```

| Attachment field | |
| --- | --- |
| `n` | its place, counting from 1; the number the next route takes |
| `name`, `type` | its file name, and its content type (the mail's own, else guessed from the name, else `application/octet-stream`) |
| `size` | bytes, or `null` when Outlook does not report one |
| `inline` | embedded in the HTML body (a signature logo); the same test the archiver uses to leave it out of a filing |

## `GET /api/v1/mail/inbox/{id}/attachments/{n}`

The attachment's bytes, as the response body: `Content-Type` is its `type` and `Content-Disposition` carries its name (`filename*`, UTF-8). Over 20 MB it answers `too-large` (413) without writing anything; a size Outlook did not report is checked on the saved copy. A missing mail or attachment is `not-found`; the same states as the read apply, as the JSON envelope.

## `POST /api/v1/mail/inbox/{id}/archive`

Takes the mail out of the Inbox. It writes, so it answers a caller on this PC only (`not_this_pc`, 403), and it answers in the [archive envelope](#the-answer), not the read states above.

| Field | Default | |
| --- | --- | --- |
| `keep_copy` | `false` | `false` runs `dismiss`: the mail moves to the mailbox's archive folder in Outlook, is tagged apart from filed mail and leaves nothing on disk. `true` runs `apply`: its `.msg` (and attachments) is saved first, then the mail moves and is tagged. |
| `folder_path` | none | where the copy goes; required with `keep_copy: true`, refused without it (422). A folder outside the email folders fails the mail as `bad_decision` and writes nothing. |

An id that is not in the Inbox is `not-found` (404, `code` `not_in_inbox`). Nothing is confirmed unless the mail's `message_id` is in `confirmed`; after a copy, `POST /api/v1/archive/index` for `folder_path` is what confirms the email index holds it.
