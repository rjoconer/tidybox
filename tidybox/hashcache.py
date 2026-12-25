from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path
from typing import Optional

HASH_CACHE_DB_PATH = Path.home() / ".tidybox_hashcache.db"
HASH_CACHE_SCHEMA_VERSION = 2
CHUNK_SIZE = 65536
LARGE_FILE_THRESHOLD = CHUNK_SIZE * 2
MAX_HASH_CACHE_ENTRIES = 50000
HASH_WORKERS = min(4, max(2, os.cpu_count() or 2))


def compute_sha256(file_path: Path) -> str:
    """Compute a streaming SHA-256 hex digest without loading the file into memory."""
    with file_path.open("rb") as handle:
        if hasattr(hashlib, "file_digest"):
            return hashlib.file_digest(handle, "sha256").hexdigest()
        hasher = hashlib.sha256()
        while chunk := handle.read(CHUNK_SIZE):
            hasher.update(chunk)
        return hasher.hexdigest()


def partial_sha256(file_path: Path, file_size: int) -> str:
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


def safe_partial_sha256(item: tuple[Path, int, int]) -> tuple[Path, int, int, Optional[str]]:
    path, file_size, mtime_ns = item
    try:
        return path, file_size, mtime_ns, partial_sha256(path, file_size)
    except OSError:
        return path, file_size, mtime_ns, None


def safe_full_sha256(item: tuple[Path, int, int]) -> tuple[Path, int, int, Optional[str]]:
    path, file_size, mtime_ns = item
    try:
        return path, file_size, mtime_ns, compute_sha256(path)
    except OSError:
        return path, file_size, mtime_ns, None


def open_hash_cache_db(db_path: Optional[Path] = None) -> Optional[sqlite3.Connection]:
    """Open the SQLite WAL hash cache (v2: stores both partial and full SHA-256)."""
    target_path = db_path if db_path is not None else HASH_CACHE_DB_PATH
    try:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(target_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")

        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version != HASH_CACHE_SCHEMA_VERSION:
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

        if version != HASH_CACHE_SCHEMA_VERSION:
            conn.execute(f"PRAGMA user_version = {HASH_CACHE_SCHEMA_VERSION}")
            conn.commit()
        return conn
    except (sqlite3.Error, OSError):
        return None


def fetch_cached_hashes(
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


def store_cached_hashes(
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
