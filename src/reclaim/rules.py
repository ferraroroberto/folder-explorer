"""What Reclaimable offers and what it never does: the one rule table and the tests both readers share.

``find.py`` asks these of a scan index; ``verify.py`` asks them again of a fresh
listing just before a move. A path is a list of its names from the drive down
(``["C:", "Users", ...]``), compared case-folded.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Collection, Optional

from src.files import winfs
from src.runtime_data import WINDOWS_DEFAULT_ROOT, fleet_data_root, runtime_data_dir

# What a rule's matches allow: moved together (Clean all takes them), together only from their own group after a
# confirm that lists every folder, or nothing.
MOVE_ALL = "all"
MOVE_LISTED = "listed"
REPORT = "report"

PYTHON_CACHES = "python-caches"
NODE_MODULES = "node-modules"
PACKAGE_CACHES = "package-caches"
BUILD_OUTPUT = "build-output"
TEMP_AND_DUMPS = "temp-and-dumps"
OLD_DOWNLOADS = "old-downloads"
OLD_PLAYWRIGHT = "old-playwright"
RECYCLE_BIN = "recycle-bin"
MODEL_COPIES = "model-copies"


@dataclass(frozen=True)
class Rule:
    key: str
    title: str
    why: str
    action: str
    risk: str = ""  # what the confirm of a MOVE_LISTED rule says


RULES = (
    Rule(PYTHON_CACHES, "Python caches", "Python and its tools write these again the next time they run.", MOVE_ALL),
    Rule(NODE_MODULES, "node_modules", "Packages installed beside a package.json; installing them again brings them back.", MOVE_ALL),
    Rule(PACKAGE_CACHES, "pip and npm caches", "Downloaded packages, fetched again when needed.", MOVE_ALL),
    Rule(BUILD_OUTPUT, "build and dist",
         "Usually build output of the project beside it.", MOVE_LISTED,
         "A build folder can also hold source files: check every folder listed."),
    Rule(TEMP_AND_DUMPS, "Temp files and crash dumps",
         "Temp items nothing has written to for 7 days or more, and .dmp files, which only help to debug the crash that wrote them.",
         MOVE_ALL),
    Rule(OLD_DOWNLOADS, "Old installers and archives in Downloads",
         "Installers and archives in a Downloads folder, not changed for 90 days or more.", MOVE_ALL),
    Rule(OLD_PLAYWRIGHT, "Older Playwright browsers",
         "A newer build of the same browser sits beside it.", MOVE_LISTED,
         "A project may still pin an older browser: check every folder listed."),
    Rule(RECYCLE_BIN, "Recycle Bin", "Size only. Emptying it is what frees the space; do that in Windows.", REPORT),
    Rule(MODEL_COPIES, "Model files held twice",
         "The same name and size in more than one model cache. Size only: whether the contents are equal is not checked.", REPORT),
)
BY_KEY = {rule.key: rule for rule in RULES}

TEMP_AGE_DAYS = 7
DOWNLOAD_AGE_DAYS = 90
DOWNLOAD_EXTS = frozenset({"msi", "exe", "zip", "7z"})
DUMP_EXT = "dmp"
MODEL_EXTS = frozenset({"safetensors", "gguf", "bin", "pt", "pth", "onnx", "ckpt"})
# Smaller files in a model cache are configs and tokenizers, not the weight of it.
MODEL_MIN_BYTES = 50 * 1024 * 1024

CACHE_NAMES = frozenset({"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})
_PACKAGE_CACHE_PLACES = (("appdata", "local", "pip", "cache"), ("appdata", "local", "npm-cache"), ("appdata", "roaming", "npm-cache"))
MODEL_CACHE_PLACES = ((".cache", "huggingface"), (".cache", "torch"), (".cache", "whisper"), (".ollama", "models"),
                      (".lmstudio", "models"), (".cache", "lm-studio"), ("comfyui", "models"))
MANIFESTS = frozenset({"package.json", "pyproject.toml", "setup.py", "setup.cfg", "cargo.toml", "pom.xml", "build.gradle",
                       "build.gradle.kts", "cmakelists.txt"})
# The file a node_modules, build or dist folder must have beside it to match.
BESIDE = {NODE_MODULES: frozenset({"package.json"}), BUILD_OUTPUT: MANIFESTS}
# A node_modules, build or dist under one of these (or under a dot-folder) belongs to an installed program, not a project.
INSTALLED_UNDER = frozenset({"windows", "program files", "program files (x86)", "programdata", "appdata", "node_modules",
                              "site-packages"})
# What is already deleted, or Windows' own: no rule looks inside.
_NEVER_WITHIN = frozenset({"$recycle.bin", "system volume information"})
# Folder names nothing is offered under, or with one inside: the fleet's code roots and any Python environment.
FORBIDDEN_FOLDERS = frozenset({"automation", ".venv"})

# Every folder name a rule can start from, so the index is asked once.
CANDIDATE_NAMES = (CACHE_NAMES | {"node_modules", "build", "dist", "cache", "npm-cache", "temp", "downloads", "ms-playwright",
                                  "$recycle.bin"} | {place[-1] for place in MODEL_CACHE_PLACES})

_PINNING = winfs.FILE_ATTRIBUTE_PINNED | winfs.FILE_ATTRIBUTE_UNPINNED
# The attributes only a cloud-synced file carries.
CLOUD_ATTRS = winfs.ONLINE_ONLY_ATTRS | _PINNING

IN_ONEDRIVE = "In OneDrive: moving it would remove the cloud copy too"
ONLINE_ONLY = "Holds online-only files: deleting them would delete the cloud copy"
UNLISTED = "Part of it could not be listed, so what it holds is not confirmed"

_VERSIONED = re.compile(r"^(?P<stem>.+)-(?P<build>\d+)$")


def split(path: str) -> list[str]:
    """The names of an absolute path from the drive down."""
    return [p for p in re.split(r"[\\/]+", path) if p]


def _low(parts: Collection[str]) -> list[str]:
    return [p.casefold() for p in parts]


def _ends(low: list[str], place: tuple[str, ...]) -> bool:
    return tuple(low[-len(place):]) == place


def _starts(parts: list[str], head: list[str]) -> bool:
    return parts[: len(head)] == head


def never_within(parts: list[str]) -> bool:
    return bool(_NEVER_WITHIN & set(_low(parts)))


def folder_rule(parts: list[str]) -> Optional[str]:
    """The rule the folder at ``parts`` matches by name and place alone, or None; see ``BESIDE`` for what else it needs."""
    low = _low(parts)
    if not low or never_within(parts):
        return None
    name = low[-1]
    if name in CACHE_NAMES:
        return PYTHON_CACHES
    if any(_ends(low, place) for place in _PACKAGE_CACHE_PLACES):
        return PACKAGE_CACHES
    if name not in ("node_modules", "build", "dist"):
        return None
    if any(p in INSTALLED_UNDER or p.startswith(".") for p in low[1:-1]):
        return None
    return NODE_MODULES if name == "node_modules" else BUILD_OUTPUT


def is_temp_folder(parts: list[str]) -> bool:
    low = _low(parts)
    return not never_within(parts) and (_ends(low, ("appdata", "local", "temp")) or low[1:] == ["windows", "temp"])


def is_downloads_folder(parts: list[str]) -> bool:
    low = _low(parts)
    return bool(low) and low[-1] == "downloads" and not never_within(parts) and not ({"windows", "program files", "programdata"} & set(low))


def is_model_cache(parts: list[str]) -> bool:
    low = _low(parts)
    return not never_within(parts) and any(_ends(low, place) for place in MODEL_CACHE_PLACES)


def superseded(name: str, siblings: Collection[str]) -> bool:
    """Whether ``name`` (``chromium-1100``) has a higher build of the same browser among ``siblings``."""
    mine = _VERSIONED.match(name.casefold())
    if mine is None:
        return False
    others = (_VERSIONED.match(s.casefold()) for s in siblings)
    return any(m is not None and m["stem"] == mine["stem"] and int(m["build"]) > int(mine["build"]) for m in others)


def older_than(mtime: float, days: int, now: float) -> bool:
    """Whether ``mtime`` is ``days`` or more before ``now``; a missing time (0) is never old."""
    return mtime > 0 and now - mtime >= days * 86400


# ------------------------------------------------------------------- never offered


def is_lock_file(name: str) -> bool:
    """``*.lock``, ``index.lock`` and Chrome's ``Singleton*``: a sign something holds the folder."""
    low = name.casefold()
    return low.endswith(".lock") or low.startswith("singleton")


def is_worktree_mark(name: str) -> bool:
    """A ``.git`` that is a *file*: the folder holding it is a linked git worktree (or a submodule)."""
    return name.casefold() == ".git"


def protected_folders() -> list[list[str]]:
    """The app-data folders the fleet writes, as paths: nothing inside them, or holding them, is offered."""
    folders = (WINDOWS_DEFAULT_ROOT, fleet_data_root(), runtime_data_dir("folder-explorer"))
    return [_low(split(str(folder))) for folder in folders]


def never_offered(parts: list[str], protected: list[list[str]]) -> bool:
    """Whether the path alone rules it out: a code root, a ``.venv``, or an app-data folder the fleet writes."""
    low = _low(parts)
    return bool(FORBIDDEN_FOLDERS & set(low)) or any(_starts(low, folder) or _starts(folder, low) for folder in protected)


def in_onedrive(parts: list[str], onedrive: Collection[str]) -> bool:
    """Whether the path is in a OneDrive folder: one the sync client declares, or one named like it."""
    low = _low(parts)
    return any(p.startswith("onedrive") for p in low[1:]) or any(_starts(low, _low(split(folder))) for folder in onedrive)
