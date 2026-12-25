from __future__ import annotations

import os
import shutil
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

from tidybox.hashcache import (
    HASH_WORKERS,
    LARGE_FILE_THRESHOLD,
    compute_sha256,
    fetch_cached_hashes,
    open_hash_cache_db,
    safe_full_sha256,
    safe_partial_sha256,
    store_cached_hashes,
)
from tidybox.safety import (
    LOG_FILENAME,
    is_temporary_name,
    read_transactions,
    resolve_collision,
    validate_safe_directory,
    write_transactions,
)


def find_duplicates(
    target_dir: Path,
    recursive: bool = True,
    cache_db_path: Optional[Path] = None,
) -> dict[str, list[Path]]:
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

    conn = open_hash_cache_db(cache_db_path)
    try:
        # Check SQLite FIRST so unchanged large files skip Stage 2 & Stage 3 disk reads entirely
        cached_map = fetch_cached_hashes(conn, [path for path, _, _ in large_candidates])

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
                    partial_results = list(pool.map(safe_partial_sha256, need_partial))
            else:
                partial_results = [safe_partial_sha256(need_partial[0])]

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
                    full_results = list(pool.map(safe_full_sha256, need_full))
            else:
                full_results = [safe_full_sha256(need_full[0])]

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
            store_cached_hashes(conn, new_rows)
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
            destination = resolve_collision(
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
    transactions = read_transactions(log_path)
    transactions.append(
        {
            "action": "dedupe",
            "dest_root": str(root),
            "moves": moves,
        }
    )
    write_transactions(log_path, transactions)
    return completed
