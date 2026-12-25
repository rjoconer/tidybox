from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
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
HASH_CACHE_DB_PATH = Path.home() / ".tidybox_hashcache.db"
_HASH_CACHE_SCHEMA_VERSION = 2
CHUNK_SIZE = 65536
LARGE_FILE_THRESHOLD = CHUNK_SIZE * 2
MAX_HASH_CACHE_ENTRIES = 50000
HASH_WORKERS = min(4, max(2, os.cpu_count() or 2))

_CASE_INSENSITIVE_FS = sys.platform in {"darwin", "win32"}
_RULES_CACHE: dict[Path, tuple[int, dict[str, str]]] = {}

IGNORED_TEMP_SUFFIXES = frozenset(
    {".crdownload", ".part", ".download", ".opdownload", ".tmp", ".temp"}
)


def is_temporary_name(name: str) -> bool:
    """Return True for active browser downloads, temp files, and Office ~$ lock files."""
    lowered = name.lower()
    if lowered.startswith("~$"):
        return True
    return Path(lowered).suffix in IGNORED_TEMP_SUFFIXES


def _protected_exact_paths() -> set[Path]:
    paths: set[Path] = {Path.home().resolve()}
    if sys.platform == "win32":
        system_drive = os.environ.get("SystemDrive", "C:")
        for raw in (
            f"{system_drive}\\",
            f"{system_drive}\\Users",
            f"{system_drive}\\Program Files",
            f"{system_drive}\\Program Files (x86)",
            f"{system_drive}\\ProgramData",
        ):
            paths.add(Path(raw).resolve())
    else:
        for raw in ("/", "/Applications", "/Library", "/Users", "/var", "/private", "/tmp"):
            paths.add(Path(raw).resolve())
    return paths


def _protected_tree_roots() -> tuple[Path, ...]:
    if sys.platform == "win32":
        win_dir = os.environ.get("SystemRoot", "C:\\Windows")
        return (Path(win_dir).resolve(),)
    return tuple(Path(raw).resolve() for raw in ("/System", "/bin", "/sbin", "/usr", "/etc"))


def validate_safe_directory(target_dir: Path) -> Path:
    """Resolve target_dir and reject filesystem roots, raw home, and OS system directories."""
    resolved = target_dir.resolve()
    if resolved == resolved.parent or resolved in _protected_exact_paths():
        raise ValueError(
            f"Refusing to run on protected directory '{resolved}'. Choose a subfolder instead."
        )
    for sys_root in _protected_tree_roots():
        if resolved == sys_root or resolved.is_relative_to(sys_root):
            raise ValueError(
                f"Refusing to run inside protected system directory '{resolved}'."
            )
    return resolved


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


def _atomic_write_text(path: Path, content: str) -> None:
    """Write text atomically via a temp file + os.replace() to prevent partial/corrupted files."""
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            handle.write(content)
            handle.flush()
            tmp_path = Path(handle.name)
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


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
    """Persist or remove .tidybox_log.json atomically."""
    if not transactions:
        if log_path.exists():
            log_path.unlink()
        return
    _atomic_write_text(log_path, json.dumps(transactions, indent=2))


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


def _safe_partial_sha256(item: tuple[Path, int, int]) -> tuple[Path, int, int, Optional[str]]:
    path, file_size, mtime_ns = item
    try:
        return path, file_size, mtime_ns, _partial_sha256(path, file_size)
    except OSError:
        return path, file_size, mtime_ns, None


def _safe_full_sha256(item: tuple[Path, int, int]) -> tuple[Path, int, int, Optional[str]]:
    path, file_size, mtime_ns = item
    try:
        return path, file_size, mtime_ns, compute_sha256(path)
    except OSError:
        return path, file_size, mtime_ns, None


def _open_hash_cache_db() -> Optional[sqlite3.Connection]:
    """Open the SQLite WAL hash cache (v2: stores both partial and full SHA-256)."""
    try:
        HASH_CACHE_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(HASH_CACHE_DB_PATH), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")

        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != _HASH_CACHE_SCHEMA_VERSION:
            conn.execute("DROP TABLE IF EXISTS file_hashes")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS file_hashes (
                path TEXT PRIMARY KEY,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                partial_sha256 TEXT NOT NULL,
                sha256 TEXT,
                updated_at INTEGER NOT NULL
            )
            """
        )

        if version != _HASH_CACHE_SCHEMA_VERSION:
            conn.execute(f"PRAGMA user_version = {_HASH_CACHE_SCHEMA_VERSION}")
            conn.commit()
        return conn
    except (sqlite3.Error, OSError):
        return None


def _fetch_cached_hashes(
    conn: Optional[sqlite3.Connection],
    paths: list[Path],
) -> dict[str, tuple[int, int, str, Optional[str]]]:
    """Fetch cached (size, mtime_ns, partial_sha256, sha256) rows in 500-path SQLite batches."""
    if conn is None or not paths:
        return {}
    results: dict[str, tuple[int, int, str, Optional[str]]] = {}
    keys = [str(p) for p in paths]
    try:
        for i in range(0, len(keys), 500):
            batch = keys[i : i + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"SELECT path, size, mtime_ns, partial_sha256, sha256 FROM file_hashes WHERE path IN ({placeholders})",
                batch,
            ).fetchall()
            for path_str, size, mtime_ns, partial_digest, full_digest in rows:
                results[path_str] = (size, mtime_ns, partial_digest, full_digest)
    except sqlite3.Error:
        return {}
    return results


def _store_cached_hashes(
    conn: Optional[sqlite3.Connection],
    rows: list[tuple[str, int, int, str, Optional[str], int]],
) -> None:
    """Batch-upsert newly computed large-file partial/full hashes in a single SQLite transaction."""
    if conn is None or not rows:
        return
    try:
        with conn:
            conn.executemany(
                """
                INSERT INTO file_hashes (path, size, mtime_ns, partial_sha256, sha256, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(path) DO UPDATE SET
                    size = excluded.size,
                    mtime_ns = excluded.mtime_ns,
                    partial_sha256 = excluded.partial_sha256,
                    sha256 = excluded.sha256,
                    updated_at = excluded.updated_at
                """,
                rows,
            )
            count = conn.execute("SELECT COUNT(*) FROM file_hashes").fetchone()[0]
            if count > MAX_HASH_CACHE_ENTRIES:
                excess = count - MAX_HASH_CACHE_ENTRIES
                conn.execute(
                    """
                    DELETE FROM file_hashes WHERE path IN (
                        SELECT path FROM file_hashes ORDER BY updated_at ASC LIMIT ?
                    )
                    """,
                    (excess,),
                )
    except sqlite3.Error:
        pass


def find_duplicates(target_dir: Path, recursive: bool = True) -> dict[str, list[Path]]:
    """Identify exact duplicate files via size bucketing, SQLite-first partial/full hash cache, and parallel hashing."""
    root = validate_safe_directory(target_dir)
    by_size: dict[int, list[tuple[Path, int]]] = defaultdict(list)
    stack: list[Path] = [root]

    while stack:
        current_dir = stack.pop()
        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith(".") or is_temporary_name(name):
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

    duplicates: dict[str, list[Path]] = {}
    large_candidates: list[tuple[Path, int, int]] = []

    for file_size, entries in by_size.items():
        if len(entries) < 2:
            continue
        sorted_entries = sorted(entries, key=lambda pair: str(pair[0]))

        if file_size > LARGE_FILE_THRESHOLD:
            for path, mtime_ns in sorted_entries:
                large_candidates.append((path, file_size, mtime_ns))
        else:
            by_hash: dict[str, list[Path]] = defaultdict(list)
            for path, _ in sorted_entries:
                try:
                    by_hash[compute_sha256(path)].append(path)
                except OSError:
                    continue
            for digest, matching in by_hash.items():
                if len(matching) > 1:
                    duplicates[digest] = matching

    if not large_candidates:
        return duplicates

    conn = _open_hash_cache_db()
    try:
        # Check SQLite FIRST so unchanged large files skip Stage 2 & Stage 3 disk reads entirely
        cached_map = _fetch_cached_hashes(conn, [path for path, _, _ in large_candidates])

        meta_map: dict[Path, tuple[int, int]] = {}
        partial_map: dict[Path, str] = {}
        cached_full: dict[Path, str] = {}
        need_partial: list[tuple[Path, int, int]] = []
        dirty_paths: set[Path] = set()

        for path, file_size, mtime_ns in large_candidates:
            meta_map[path] = (file_size, mtime_ns)
            cached = cached_map.get(str(path))
            if cached is not None and cached[0] == file_size and cached[1] == mtime_ns:
                partial_map[path] = cached[2]
                if cached[3] is not None:
                    cached_full[path] = cached[3]
            else:
                need_partial.append((path, file_size, mtime_ns))

        # Stage 2: Parallel partial head+tail pre-hash ONLY for cache misses
        if need_partial:
            if len(need_partial) >= 2:
                with ThreadPoolExecutor(max_workers=HASH_WORKERS) as pool:
                    partial_results = list(pool.map(_safe_partial_sha256, need_partial))
            else:
                partial_results = [_safe_partial_sha256(need_partial[0])]

            for path, _, _, partial_digest in partial_results:
                if partial_digest is not None:
                    partial_map[path] = partial_digest
                    dirty_paths.add(path)

        by_partial: dict[tuple[int, str], list[tuple[Path, int, int]]] = defaultdict(list)
        for path, file_size, mtime_ns in large_candidates:
            partial_digest = partial_map.get(path)
            if partial_digest is not None:
                by_partial[(file_size, partial_digest)].append((path, file_size, mtime_ns))

        surviving_groups = [group for group in by_partial.values() if len(group) > 1]

        # Stage 3: Parallel full SHA-256 ONLY for surviving candidates lacking a cached full hash
        resolved_full: dict[Path, str] = {}
        need_full: list[tuple[Path, int, int]] = []

        for group in surviving_groups:
            for path, file_size, mtime_ns in group:
                if path in cached_full:
                    resolved_full[path] = cached_full[path]
                else:
                    need_full.append((path, file_size, mtime_ns))

        if need_full:
            if len(need_full) >= 2:
                with ThreadPoolExecutor(max_workers=HASH_WORKERS) as pool:
                    full_results = list(pool.map(_safe_full_sha256, need_full))
            else:
                full_results = [_safe_full_sha256(need_full[0])]

            for path, _, _, digest in full_results:
                if digest is not None:
                    resolved_full[path] = digest
                    dirty_paths.add(path)

        if dirty_paths:
            now_ts = int(time.time())
            new_rows: list[tuple[str, int, int, str, Optional[str], int]] = []
            for path in dirty_paths:
                partial_digest = partial_map.get(path)
                if partial_digest is None:
                    continue
                file_size, mtime_ns = meta_map[path]
                full_digest = resolved_full.get(path) or cached_full.get(path)
                new_rows.append((str(path), file_size, mtime_ns, partial_digest, full_digest, now_ts))
            _store_cached_hashes(conn, new_rows)
    finally:
        if conn is not None:
            conn.close()

    for group in surviving_groups:
        by_hash = defaultdict(list)
        for path, _, _ in group:
            digest = resolved_full.get(path)
            if digest is not None:
                by_hash[digest].append(path)
        for digest, matching in by_hash.items():
            if len(matching) > 1:
                duplicates[digest] = sorted(matching, key=str)

    return duplicates


def quarantine_duplicates(
    target_dir: Path,
    duplicates: dict[str, list[Path]],
    dry_run: bool = False,
) -> list[tuple[Path, Path]]:
    """Move duplicate copies (keeping the first path per hash) into _duplicates/."""
    root = validate_safe_directory(target_dir)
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

    moves: list[dict[str, str]] = []
    completed: list[tuple[Path, Path]] = []
    for src, dst in planned:
        try:
            quarantine_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
        except (PermissionError, FileNotFoundError):
            continue
        moves.append({"src": str(src), "dst": str(dst)})
        completed.append((src, dst))

    if not moves:
        try:
            quarantine_dir.rmdir()
        except OSError:
            pass
        return completed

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
    return completed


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
