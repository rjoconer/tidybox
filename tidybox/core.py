from __future__ import annotations

import os
import shutil
import sys
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Optional

import yaml

from tidybox.dedupe import find_duplicates as _find_duplicates
from tidybox.dedupe import quarantine_duplicates
from tidybox.hashcache import (
    CHUNK_SIZE,
    HASH_CACHE_DB_PATH as _DEFAULT_HASH_CACHE_DB_PATH,
    HASH_WORKERS,
    LARGE_FILE_THRESHOLD,
    MAX_HASH_CACHE_ENTRIES,
    compute_sha256,
)
from tidybox.safety import (
    IGNORED_TEMP_SUFFIXES,
    LOG_FILENAME,
    atomic_write_text as _atomic_write_text,
    cleanup_empty_parents as _cleanup_empty_parents,
    is_temporary_name,
    read_transactions as _read_transactions,
    resolve_collision as _resolve_collision,
    validate_safe_directory,
    write_transactions as _write_transactions,
)


def _default_rules_path() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "rules.yaml"
    repo_rules = Path(__file__).resolve().parent.parent / "rules.yaml"
    if repo_rules.exists():
        return repo_rules
    cwd_rules = Path.cwd() / "rules.yaml"
    if cwd_rules.exists():
        return cwd_rules
    return repo_rules


DEFAULT_RULES_PATH = _default_rules_path()
HASH_CACHE_DB_PATH = _DEFAULT_HASH_CACHE_DB_PATH
_RULES_CACHE: dict[Path, tuple[int, dict[str, str]]] = {}


def parse_date_bound(value: str, is_end: bool = False) -> datetime:
    """Parse 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM' into a datetime bound."""
    cleaned = value.strip()
    if len(cleaned) == 10:
        try:
            parsed = datetime.strptime(cleaned, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(
                f"Invalid date '{value}'. Use YYYY-MM-DD (e.g., 2026-11-01)."
            ) from exc
        if is_end:
            return parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
        return parsed.replace(hour=0, minute=0, second=0, microsecond=0)

    try:
        return datetime.fromisoformat(cleaned)
    except ValueError as exc:
        raise ValueError(
            f"Invalid date/time '{value}'. Use YYYY-MM-DD or YYYY-MM-DD HH:MM."
        ) from exc


def load_extension_map(config_path: Optional[Path] = None) -> dict[str, str]:
    """Load rules.yaml (cached by mtime) and return '.ext' -> 'Category/Subcategory'."""
    path = config_path.resolve() if config_path else DEFAULT_RULES_PATH
    try:
        mtime_ns = path.stat().st_mtime_ns
        cached = _RULES_CACHE.get(path)
        if cached is not None and cached[0] == mtime_ns:
            return dict(cached[1])
    except OSError:
        mtime_ns = -1

    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}

    ext_map: dict[str, str] = {}
    for category, extensions in (data.get("categories") or {}).items():
        for ext in extensions or []:
            normalized = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
            ext_map[normalized] = category

    if mtime_ns >= 0:
        _RULES_CACHE[path] = (mtime_ns, dict(ext_map))
    return ext_map


@lru_cache(maxsize=256)
def _is_month_year_folder(name: str) -> bool:
    try:
        datetime.strptime(name, "%B %Y")
        return True
    except ValueError:
        return False


def _is_managed_or_hidden(
    path: Path,
    source: Path,
    ext_map: dict[str, str],
    top_roots: Optional[set[str]] = None,
) -> bool:
    """Skip hidden files/folders, _duplicates, and already-organized category or Month-Year trees."""
    rel_parts = path.relative_to(source).parts
    if any(part.startswith(".") for part in rel_parts):
        return True
    if len(rel_parts) > 1:
        top_folder = rel_parts[0]
        roots = (
            top_roots
            if top_roots is not None
            else ({cat.split("/")[0] for cat in ext_map.values()} | {"Other", "_duplicates"})
        )
        if top_folder in roots or _is_month_year_folder(top_folder):
            return True
    return False


def _iter_candidate_files(
    source: Path,
    top_roots: set[str],
    recursive: bool,
) -> list[tuple[Path, float]]:
    """Collect candidate (file_path, mtime) pairs via os.scandir while pruning managed/hidden/temp trees."""
    candidates: list[tuple[Path, float]] = []
    stack: list[tuple[Path, bool]] = [(source, True)]

    while stack:
        current_dir, is_root = stack.pop()
        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith(".") or is_temporary_name(name):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if not recursive:
                                continue
                            if is_root and (name in top_roots or _is_month_year_folder(name)):
                                continue
                            stack.append((Path(entry.path), False))
                        elif entry.is_file(follow_symlinks=False):
                            mtime = entry.stat(follow_symlinks=False).st_mtime
                            candidates.append((Path(entry.path), mtime))
                    except OSError:
                        continue
        except OSError:
            continue

    candidates.sort(key=lambda pair: str(pair[0]).lower())
    return candidates


def organize_directory(
    target_dir: Path,
    config_path: Optional[Path] = None,
    dry_run: bool = False,
    dest_dir: Optional[Path] = None,
    dated: bool = False,
    date_by: str = "modified",
    file_from: Optional[datetime | str] = None,
    file_to: Optional[datetime | str] = None,
    recursive: bool = False,
) -> list[tuple[Path, Path, str]]:
    """Sort files into nested category folders, with optional recursion, date filters, and Month-Year grouping."""
    source = validate_safe_directory(target_dir)
    dest_root = validate_safe_directory(dest_dir) if dest_dir is not None else source
    ext_map = load_extension_map(config_path)
    top_roots = {cat.split("/")[0] for cat in ext_map.values()} | {"Other", "_duplicates"}

    start_dt = parse_date_bound(file_from, is_end=False) if isinstance(file_from, str) else file_from
    end_dt = parse_date_bound(file_to, is_end=True) if isinstance(file_to, str) else file_to
    if start_dt is not None and end_dt is not None and start_dt > end_dt:
        raise ValueError("Start date (--from) cannot be after end date (--to).")

    planned: list[tuple[Path, Path, str]] = []
    claimed: set[Path] = set()
    dir_cache: dict[Path, set[str]] = {}
    now_dt = datetime.now()

    for item, mtime_ts in _iter_candidate_files(source, top_roots, recursive):
        mtime_dt = datetime.fromtimestamp(mtime_ts)
        if start_dt is not None and mtime_dt < start_dt:
            continue
        if end_dt is not None and mtime_dt > end_dt:
            continue

        category = ext_map.get(item.suffix.lower(), "Other")
        if dated:
            dt = now_dt if date_by == "now" else mtime_dt
            folder_label = dt.strftime("%B %Y")
            target_folder = dest_root / folder_label / Path(category)
        else:
            target_folder = dest_root / Path(category)

        if item.parent == target_folder:
            continue

        destination = _resolve_collision(target_folder / item.name, claimed, dir_cache)
        claimed.add(destination)
        planned.append((item, destination, category))

    if dry_run or not planned:
        return planned

    moves: list[dict[str, str]] = []
    completed: list[tuple[Path, Path, str]] = []
    for src, dst, category in planned:
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
        except (PermissionError, FileNotFoundError):
            continue
        moves.append({"src": str(src), "dst": str(dst)})
        completed.append((src, dst, category))

    if not moves:
        return completed

    log_path = source / LOG_FILENAME
    transactions = _read_transactions(log_path)
    transactions.append(
        {
            "action": "organize",
            "dest_root": str(dest_root),
            "moves": moves,
        }
    )
    _write_transactions(log_path, transactions)
    return completed


def find_duplicates(target_dir: Path, recursive: bool = True) -> dict[str, list[Path]]:
    """Facade forwarding to tidybox.dedupe.find_duplicates while honoring core.HASH_CACHE_DB_PATH."""
    return _find_duplicates(target_dir, recursive=recursive, cache_db_path=HASH_CACHE_DB_PATH)


def undo_last_transaction(target_dir: Path) -> tuple[Optional[str], int]:
    """Revert the most recent organize or dedupe transaction in target_dir."""
    source = target_dir.resolve()
    log_path = source / LOG_FILENAME
    transactions = _read_transactions(log_path)
    if not transactions:
        return None, 0

    last = transactions.pop()
    action = last.get("action", "organize")
    dest_root = Path(last.get("dest_root", str(source))).resolve()
    stop_roots = {source, dest_root}

    restored = 0
    for move in reversed(last.get("moves", [])):
        src = Path(move["src"])
        dst = Path(move["dst"])
        if dst.exists():
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            _cleanup_empty_parents(dst.parent, stop_roots)
            restored += 1

    _write_transactions(log_path, transactions)
    return action, restored


__all__ = [
    "CHUNK_SIZE",
    "DEFAULT_RULES_PATH",
    "HASH_CACHE_DB_PATH",
    "HASH_WORKERS",
    "IGNORED_TEMP_SUFFIXES",
    "LARGE_FILE_THRESHOLD",
    "LOG_FILENAME",
    "MAX_HASH_CACHE_ENTRIES",
    "_atomic_write_text",
    "_cleanup_empty_parents",
    "_is_managed_or_hidden",
    "_is_month_year_folder",
    "_read_transactions",
    "_resolve_collision",
    "_write_transactions",
    "compute_sha256",
    "find_duplicates",
    "is_temporary_name",
    "load_extension_map",
    "organize_directory",
    "parse_date_bound",
    "quarantine_duplicates",
    "undo_last_transaction",
    "validate_safe_directory",
]
