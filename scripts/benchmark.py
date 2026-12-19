from __future__ import annotations

import os
import tempfile
import time
import tracemalloc
from pathlib import Path

from tidybox import core


def _build_workload(root: Path, small_count: int = 1000, large_pairs: int = 10, large_mb: int = 2) -> None:
    """Create a realistic mixed directory: small unsorted files + large duplicate & non-duplicate pairs."""
    exts = [".pdf", ".jpg", ".png", ".docx", ".xlsx", ".mp4", ".zip", ".py", ".csv", ".txt"]
    for i in range(small_count):
        ext = exts[i % len(exts)]
        (root / f"sample_{i:04d}{ext}").write_bytes(f"small payload {i}\n".encode())

    # Large files: exact duplicate pairs + same-size non-duplicate pairs (tests partial pre-hash + full SHA-256)
    size_bytes = large_mb * 1024 * 1024
    large_dir = root / "media_dump"
    large_dir.mkdir(exist_ok=True)

    for i in range(large_pairs):
        payload = os.urandom(size_bytes)
        (large_dir / f"video_dup_{i:02d}_a.bin").write_bytes(payload)
        (large_dir / f"video_dup_{i:02d}_b.bin").write_bytes(payload)

        # Same exact byte size, different content (should be rejected cheaply by Stage 2 partial hash)
        (large_dir / f"video_unique_{i:02d}_a.bin").write_bytes(os.urandom(size_bytes))
        (large_dir / f"video_unique_{i:02d}_b.bin").write_bytes(os.urandom(size_bytes))


def main() -> None:
    small_count = 1000
    large_pairs = 10
    large_mb = 2
    total_large_mb = large_pairs * 4 * large_mb  # 2 dup + 2 unique per pair

    with tempfile.TemporaryDirectory(prefix="tidybox_bench_") as tmp:
        bench_root = Path(tmp)
        work_dir = bench_root / "messy_folder"
        work_dir.mkdir()

        # Isolate hash cache so benchmark runs are repeatable and don't pollute ~/.tidybox_*
        orig_json_cache = getattr(core, "HASH_CACHE_PATH", None)
        orig_db_cache = getattr(core, "HASH_CACHE_DB_PATH", None)
        if orig_json_cache is not None:
            core.HASH_CACHE_PATH = bench_root / "bench_hashcache.json"
        if orig_db_cache is not None:
            core.HASH_CACHE_DB_PATH = bench_root / "bench_hashcache.db"

        try:
            print(f"Generating {small_count} small files + {large_pairs * 4} x {large_mb} MB files ({total_large_mb} MB)...")
            _build_workload(work_dir, small_count=small_count, large_pairs=large_pairs, large_mb=large_mb)

            # 1. Dry-run organize
            tracemalloc.start()
            t0 = time.perf_counter()
            planned = core.organize_directory(work_dir, dry_run=True, recursive=False)
            t_dry = (time.perf_counter() - t0) * 1000
            _, peak_dry = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            # 2. Actual organize
            t0 = time.perf_counter()
            moved = core.organize_directory(work_dir, dry_run=False, recursive=False)
            t_org = (time.perf_counter() - t0) * 1000

            # 3. Undo
            t0 = time.perf_counter()
            _, restored = core.undo_last_transaction(work_dir)
            t_undo = (time.perf_counter() - t0) * 1000

            # 4. Duplicate scan — Cold (empty cache)
            tracemalloc.start()
            t0 = time.perf_counter()
            dups_cold = core.find_duplicates(work_dir, recursive=True)
            t_dup_cold = (time.perf_counter() - t0) * 1000
            _, peak_dup = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            # 5. Duplicate scan — Warm (cached hashes)
            t0 = time.perf_counter()
            dups_warm = core.find_duplicates(work_dir, recursive=True)
            t_dup_warm = (time.perf_counter() - t0) * 1000

            print("\n=== tidybox Benchmark Results ===")
            print(f"Dry-run scan ({len(planned)} files):      {t_dry:7.1f} ms  ({len(planned) / (t_dry / 1000):,.0f} files/s, peak RAM {peak_dry / 1024:.0f} KB)")
            print(f"Organize moves ({len(moved)} files):    {t_org:7.1f} ms  ({len(moved) / (t_org / 1000):,.0f} files/s)")
            print(f"Undo restore ({restored} files):      {t_undo:7.1f} ms")
            print(f"Dedupe COLD ({total_large_mb} MB, {len(dups_cold)} groups): {t_dup_cold:7.1f} ms  ({total_large_mb / (t_dup_cold / 1000):,.1f} MB/s, peak RAM {peak_dup / 1024:.0f} KB)")
            print(f"Dedupe WARM ({total_large_mb} MB, {len(dups_warm)} groups): {t_dup_warm:7.1f} ms  ({t_dup_cold / max(t_dup_warm, 0.1):.1f}x faster)")
        finally:
            if orig_json_cache is not None:
                core.HASH_CACHE_PATH = orig_json_cache
            if orig_db_cache is not None:
                core.HASH_CACHE_DB_PATH = orig_db_cache


if __name__ == "__main__":
    main()
