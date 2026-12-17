from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from collections import defaultdict
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Optional

import yaml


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
LOG_FILENAME = ".tidybox_log.json"
HASH_CACHE_PATH = Path.home() / ".tidybox_hashcache.json"
CHUNK_SIZE = 65536
LARGE_FILE_THRESHOLD = CHUNK_SIZE * 2
MAX_HASH_CACHE_ENTRIES = 2000

_CASE_INSENSITIVE_FS = sys.platform in {"darwin", "win32"}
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
    """Collect candidate (file_path, mtime) pairs via os.scandir while pruning managed/hidden trees."""
    candidates: list[tuple[Path, float]] = []
    stack: list[tuple[Path, bool]] = [(source, True)]

    while stack:
        current_dir, is_root = stack.pop()
        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith("."):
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


def _norm_name(name: str) -> str:
    return name.lower() if _CASE_INSENSITIVE_FS else name


def _get_existing_names(folder: Path, dir_cache: dict[Path, set[str]]) -> set[str]:
    names = dir_cache.get(folder)
    if names is None:
        names = set()
        if folder.is_dir():
            try:
                with os.scandir(folder) as it:
                    for entry in it:
                        names.add(_norm_name(entry.name))
            except OSError:
                pass
        dir_cache[folder] = names
    return names


def _resolve_collision(
    target_path: Path,
    claimed: set[Path],
    dir_cache: Optional[dict[Path, set[str]]] = None,
) -> Path:
    """Append ' (1)', ' (2)', etc. if target_path already exists or is claimed."""
    if dir_cache is None:
        candidate = target_path
        counter = 1
        while candidate.exists() or candidate in claimed:
            candidate = target_path.with_name(
                f"{target_path.stem} ({counter}){target_path.suffix}"
            )
            counter += 1
        return candidate

    existing = _get_existing_names(target_path.parent, dir_cache)
    candidate = target_path
    counter = 1
    while _norm_name(candidate.name) in existing or candidate in claimed:
        candidate = target_path.with_name(
            f"{target_path.stem} ({counter}){target_path.suffix}"
        )
        counter += 1
    existing.add(_norm_name(candidate.name))
    return candidate


def _read_transactions(log_path: Path) -> list[dict]:
    """Read the transaction stack from .tidybox_log.json."""
    if not log_path.exists():
        return []
    try:
        data = json.loads(log_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
        if isinstance(data, dict) and "action" in data:
            return [data]
    except Exception:
        return []
    return []


def _write_transactions(log_path: Path, transactions: list[dict]) -> None:
    """Persist or remove .tidybox_log.json."""
    if not transactions:
        if log_path.exists():
            log_path.unlink()
        return
    log_path.write_text(json.dumps(transactions, indent=2), encoding="utf-8")


def _cleanup_empty_parents(start_dir: Path, stop_roots: set[Path]) -> None:
    """Remove empty directories upward until reaching a protected root folder."""
    current = start_dir
    while current not in stop_roots and current != current.parent:
        try:
            current.rmdir()
            current = current.parent
        except OSError:
            break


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
    source = target_dir.resolve()
    dest_root = dest_dir.resolve() if dest_dir is not None else source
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
    for src, dst, _ in planned:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        moves.append({"src": str(src), "dst": str(dst)})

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
    return planned


def compute_sha256(file_path: Path) -> str:
    """Compute a streaming SHA-256 hex digest without loading the file into memory."""
    with file_path.open("rb") as handle:
        if hasattr(hashlib, "file_digest"):
            return hashlib.file_digest(handle, "sha256").hexdigest()
        hasher = hashlib.sha256()
        while chunk := handle.read(CHUNK_SIZE):
            hasher.update(chunk)
        return hasher.hexdigest()


def _partial_sha256(file_path: Path, file_size: int) -> str:
    """Hash the size plus first and last CHUNK_SIZE bytes to filter non-matching files fast."""
    hasher = hashlib.sha256()
    hasher.update(file_size.to_bytes(8, "big", signed=False))
    with file_path.open("rb") as handle:
        head = handle.read(CHUNK_SIZE)
        hasher.update(head)
        if file_size > CHUNK_SIZE:
            offset = max(CHUNK_SIZE, file_size - CHUNK_SIZE)
            handle.seek(offset)
            tail = handle.read(CHUNK_SIZE)
            hasher.update(tail)
    return hasher.hexdigest()


def _load_hash_cache() -> dict[str, list]:
    if not HASH_CACHE_PATH.exists():
        return {}
    try:
        data = json.loads(HASH_CACHE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        return {}
    return {}


def _save_hash_cache(cache: dict[str, list]) -> None:
    if len(cache) > MAX_HASH_CACHE_ENTRIES:
        excess = len(cache) - MAX_HASH_CACHE_ENTRIES
        for key in list(cache.keys())[:excess]:
            cache.pop(key, None)
    try:
        HASH_CACHE_PATH.write_text(json.dumps(cache), encoding="utf-8")
    except OSError:
        pass


def find_duplicates(target_dir: Path, recursive: bool = True) -> dict[str, list[Path]]:
    """Identify exact duplicate files using size + partial pre-hash + cached SHA-256 hashing."""
    root = target_dir.resolve()
    by_size: dict[int, list[tuple[Path, int]]] = defaultdict(list)
    stack: list[Path] = [root]

    while stack:
        current_dir = stack.pop()
        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith("."):
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if recursive and name != "_duplicates":
                                stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            by_size[st.st_size].append((Path(entry.path), st.st_mtime_ns))
                    except OSError:
                        continue
        except OSError:
            continue

    hash_cache: Optional[dict[str, list]] = None
    cache_dirty = False
    duplicates: dict[str, list[Path]] = {}

    for file_size, entries in by_size.items():
        if len(entries) < 2:
            continue

        sorted_entries = sorted(entries, key=lambda pair: str(pair[0]))
        is_large = file_size > LARGE_FILE_THRESHOLD

        if is_large:
            by_partial: dict[str, list[tuple[Path, int]]] = defaultdict(list)
            for path, mtime_ns in sorted_entries:
                try:
                    by_partial[_partial_sha256(path, file_size)].append((path, mtime_ns))
                except OSError:
                    continue
            candidate_groups = [group for group in by_partial.values() if len(group) > 1]
        else:
            candidate_groups = [sorted_entries]

        for group in candidate_groups:
            by_hash: dict[str, list[Path]] = defaultdict(list)
            for path, mtime_ns in group:
                digest: Optional[str] = None
                cache_key = str(path)

                if is_large:
                    if hash_cache is None:
                        hash_cache = _load_hash_cache()
                    cached = hash_cache.get(cache_key)
                    if (
                        isinstance(cached, list)
                        and len(cached) == 3
                        and cached[0] == file_size
                        and cached[1] == mtime_ns
                        and isinstance(cached[2], str)
                    ):
                        digest = cached[2]

                if digest is None:
                    try:
                        digest = compute_sha256(path)
                    except OSError:
                        continue
                    if is_large and hash_cache is not None:
                        hash_cache[cache_key] = [file_size, mtime_ns, digest]
                        cache_dirty = True

                by_hash[digest].append(path)

            for digest, matching in by_hash.items():
                if len(matching) > 1:
                    duplicates[digest] = matching

    if cache_dirty and hash_cache is not None:
        _save_hash_cache(hash_cache)

    return duplicates


def quarantine_duplicates(
    target_dir: Path,
    duplicates: dict[str, list[Path]],
    dry_run: bool = False,
) -> list[tuple[Path, Path]]:
    """Move duplicate copies (keeping the first path per hash) into _duplicates/."""
    root = target_dir.resolve()
    quarantine_dir = root / "_duplicates"
    planned: list[tuple[Path, Path]] = []
    claimed: set[Path] = set()
    dir_cache: dict[Path, set[str]] = {}

    for paths in duplicates.values():
        for copy_path in paths[1:]:
            destination = _resolve_collision(
                quarantine_dir / copy_path.name, claimed, dir_cache
            )
            claimed.add(destination)
            planned.append((copy_path, destination))

    if dry_run or not planned:
        return planned

    quarantine_dir.mkdir(parents=True, exist_ok=True)
    moves: list[dict[str, str]] = []
    for src, dst in planned:
        shutil.move(str(src), str(dst))
        moves.append({"src": str(src), "dst": str(dst)})

    log_path = root / LOG_FILENAME
    transactions = _read_transactions(log_path)
    transactions.append(
        {
            "action": "dedupe",
            "dest_root": str(root),
            "moves": moves,
        }
    )
    _write_transactions(log_path, transactions)
    return planned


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
