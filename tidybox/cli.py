from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from tidybox.core import (
    find_duplicates,
    organize_directory,
    parse_date_bound,
    quarantine_duplicates,
    undo_last_transaction,
)
from tidybox.tray import launch_tray
from tidybox.watcher import watch_directory

app = typer.Typer(
    name="tidybox",
    help="Cross-platform smart file organizer and SHA-256 deduplicator with rollback support.",
    no_args_is_help=True,
)
console = Console()


def _validate_date_pair(
    start_val: Optional[str],
    end_val: Optional[str],
    start_flag: str,
    end_flag: str,
) -> None:
    try:
        s_dt = parse_date_bound(start_val, is_end=False) if start_val else None
        e_dt = parse_date_bound(end_val, is_end=True) if end_val else None
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc

    if s_dt is not None and e_dt is not None and s_dt > e_dt:
        raise typer.BadParameter(f"{start_flag} cannot be after {end_flag}.")


@app.command()
def organize(
    target: Path = typer.Argument(..., exists=True, file_okay=False, dir_okay=True, help="Source directory to organize."),
    dest: Optional[Path] = typer.Option(None, "--dest", "-d", file_okay=False, dir_okay=True, help="Destination directory where organized folders will be saved (defaults to source directory)."),
    recursive: bool = typer.Option(False, "--recursive/--no-recursive", "-r", help="Also scan files inside subdirectories."),
    dated: bool = typer.Option(False, "--dated", help="Group organized folders inside a 'Month Year' folder (e.g. 'November 2026')."),
    date_by: str = typer.Option("modified", "--date-by", help="Date source for --dated: 'modified' (file date) or 'now' (check date)."),
    file_from: Optional[str] = typer.Option(None, "--from", help="Only include files modified on or after YYYY-MM-DD."),
    file_to: Optional[str] = typer.Option(None, "--to", help="Only include files modified on or before YYYY-MM-DD."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", exists=True, dir_okay=False, help="Custom rules.yaml path."),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview changes without moving any files."),
) -> None:
    """Sort files into nested category folders based on rules.yaml."""
    if date_by not in {"modified", "now"}:
        raise typer.BadParameter("--date-by must be either 'modified' or 'now'.")
    _validate_date_pair(file_from, file_to, "--from", "--to")

    planned = organize_directory(
        target,
        config_path=config,
        dry_run=dry_run,
        dest_dir=dest,
        dated=dated,
        date_by=date_by,
        file_from=file_from,
        file_to=file_to,
        recursive=recursive,
    )

    if not planned:
        console.print("[yellow]No matching files found to organize.[/yellow]")
        return

    dest_root = dest.resolve() if dest is not None else target.resolve()
    title = "Organize Preview (Dry Run)" if dry_run else "Organized Files"
    table = Table(title=title, show_lines=False)
    table.add_column("File", style="cyan", no_wrap=True)
    table.add_column("Category", style="magenta")
    table.add_column("Destination", style="green")

    for src, dst, category in planned:
        table.add_row(src.name, category, str(dst.relative_to(dest_root)))

    console.print(table)
    if dry_run:
        console.print(f"[dim]Dry run complete: {len(planned)} file(s) would be moved to {dest_root}.[/dim]")
    else:
        console.print(f"[bold green]Done:[/bold green] Moved {len(planned)} file(s) to [cyan]{dest_root}[/cyan]. Run [bold]tidybox undo {target}[/bold] to revert.")


@app.command()
def dedupe(
    target: Path = typer.Argument(..., exists=True, file_okay=False, dir_okay=True, help="Directory to scan for duplicates."),
    recursive: bool = typer.Option(True, "--recursive/--no-recursive", help="Scan subdirectories as well."),
    quarantine: bool = typer.Option(False, "--quarantine", "-q", help="Move duplicate copies into a _duplicates/ folder."),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview quarantine moves without touching files."),
) -> None:
    """Find exact duplicate files using size pre-filtering + SHA-256 hashing."""
    duplicates = find_duplicates(target, recursive=recursive)

    if not duplicates:
        console.print("[bold green]No duplicate files found.[/bold green]")
        return

    table = Table(title="Duplicate Files (SHA-256 Verified)")
    table.add_column("SHA-256 (short)", style="dim", no_wrap=True)
    table.add_column("Original (Kept)", style="green")
    table.add_column("Duplicate(s)", style="yellow")

    root = target.resolve()
    total_dups = 0
    for digest, paths in duplicates.items():
        original = str(paths[0].relative_to(root))
        copies = "\n".join(str(p.relative_to(root)) for p in paths[1:])
        total_dups += len(paths) - 1
        table.add_row(digest[:12], original, copies)

    console.print(table)

    if quarantine:
        moves = quarantine_duplicates(target, duplicates, dry_run=dry_run)
        if dry_run:
            console.print(f"[dim]Dry run: {len(moves)} duplicate(s) would be moved to _duplicates/.[/dim]")
        else:
            console.print(f"[bold green]Quarantined {len(moves)} duplicate(s)[/bold green] into [cyan]_duplicates/[/cyan]. Run [bold]tidybox undo[/bold] to revert.")
    else:
        console.print(f"[dim]Found {total_dups} duplicate file(s). Re-run with --quarantine to isolate them safely.[/dim]")


@app.command()
def undo(
    target: Path = typer.Argument(..., exists=True, file_okay=False, dir_okay=True, help="Source directory to revert the last tidybox action in."),
) -> None:
    """Revert the most recent organize or dedupe operation."""
    action, restored = undo_last_transaction(target)
    if not action:
        console.print("[yellow]Nothing to undo in this directory.[/yellow]")
        return

    console.print(f"[bold green]Reverted '{action}':[/bold green] Restored {restored} file(s) to their original locations.")


@app.command()
def watch(
    target: Path = typer.Argument(..., exists=True, file_okay=False, dir_okay=True, help="Directory to watch."),
    dest: Optional[Path] = typer.Option(None, "--dest", "-d", file_okay=False, dir_okay=True, help="Destination directory for organized files."),
    recursive: bool = typer.Option(False, "--recursive/--no-recursive", "-r", help="Also scan files inside subdirectories."),
    dated: bool = typer.Option(False, "--dated", help="Group organized folders inside a 'Month Year' folder (e.g. 'November 2026')."),
    date_by: str = typer.Option("modified", "--date-by", help="Date source for --dated: 'modified' or 'now'."),
    file_from: Optional[str] = typer.Option(None, "--from", help="Only include files modified on or after YYYY-MM-DD."),
    file_to: Optional[str] = typer.Option(None, "--to", help="Only include files modified on or before YYYY-MM-DD."),
    start_on: Optional[str] = typer.Option(None, "--start-on", help="Start scanning on YYYY-MM-DD (or YYYY-MM-DD HH:MM)."),
    end_on: Optional[str] = typer.Option(None, "--end-on", help="Stop scanning after YYYY-MM-DD (or YYYY-MM-DD HH:MM)."),
    interval: int = typer.Option(30, "--interval", "-i", min=1, help="Check interval in minutes (default: 30)."),
    seconds: Optional[int] = typer.Option(None, "--seconds", "-s", min=1, help="Override interval in seconds (useful for testing)."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", exists=True, dir_okay=False, help="Custom rules.yaml path."),
) -> None:
    """Watch a directory on an interval and prompt before organizing new files."""
    if date_by not in {"modified", "now"}:
        raise typer.BadParameter("--date-by must be either 'modified' or 'now'.")
    _validate_date_pair(file_from, file_to, "--from", "--to")
    _validate_date_pair(start_on, end_on, "--start-on", "--end-on")

    wait_seconds = seconds if seconds is not None else interval * 60
    unit_label = f"{wait_seconds}s" if seconds is not None else f"{interval}m"

    console.print(
        f"[bold cyan]Watching[/bold cyan] [green]{target.resolve()}[/green] every [bold]{unit_label}[/bold]. "
        "Press [bold]Ctrl+C[/bold] to stop."
    )

    def _log_status(status: str) -> None:
        if status == "organized":
            console.print(f"[bold green]Organized new files.[/bold green] Run [bold]tidybox undo {target}[/bold] to revert.")
        elif status == "skipped":
            console.print("[yellow]Skipped by user.[/yellow] Will check again next cycle.")
        elif status == "before_window":
            console.print(f"[dim]Waiting for scheduled start ({start_on})...[/dim]")
        elif status == "after_window":
            console.print(f"[cyan]Scheduled scan window ended ({end_on}). Stopping watcher.[/cyan]")

    try:
        watch_directory(
            target,
            interval_seconds=wait_seconds,
            config_path=config,
            on_status=_log_status,
            dest_dir=dest,
            dated=dated,
            date_by=date_by,
            file_from=file_from,
            file_to=file_to,
            watch_start=start_on,
            watch_end=end_on,
            recursive=recursive,
        )
    except KeyboardInterrupt:
        console.print("\n[dim]Stopped watching.[/dim]")


@app.command()
def tray(
    target: Optional[Path] = typer.Argument(None, exists=True, file_okay=False, dir_okay=True, help="Source directory to check (defaults to saved preference or ~/Downloads)."),
    dest: Optional[Path] = typer.Option(None, "--dest", "-d", file_okay=False, dir_okay=True, help="Destination directory where organized files will be saved."),
    recursive: Optional[bool] = typer.Option(None, "--recursive/--no-recursive", "-r", help="Scan subdirectories inside the source directory."),
    dated: Optional[bool] = typer.Option(None, "--dated/--no-dated", help="Group files into 'Month Year' folders (default: enabled)."),
    date_by: Optional[str] = typer.Option(None, "--date-by", help="Date source for Month Year folders: 'modified' or 'now'."),
    file_from: Optional[str] = typer.Option(None, "--from", help="Only include files modified on or after YYYY-MM-DD."),
    file_to: Optional[str] = typer.Option(None, "--to", help="Only include files modified on or before YYYY-MM-DD."),
    start_on: Optional[str] = typer.Option(None, "--start-on", help="Start auto-watching on YYYY-MM-DD (or YYYY-MM-DD HH:MM)."),
    end_on: Optional[str] = typer.Option(None, "--end-on", help="Stop auto-watching after YYYY-MM-DD (or YYYY-MM-DD HH:MM)."),
    interval: int = typer.Option(30, "--interval", "-i", min=1, help="Background check interval in minutes."),
    no_auto: bool = typer.Option(False, "--no-auto", help="Start with automatic interval checks disabled (manual clicks only)."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", exists=True, dir_okay=False, help="Custom rules.yaml path."),
) -> None:
    """Launch tidybox as a menu-bar / system-tray icon with interactive directory pickers and timetables."""
    if date_by is not None and date_by not in {"modified", "now"}:
        raise typer.BadParameter("--date-by must be either 'modified' or 'now'.")
    _validate_date_pair(file_from, file_to, "--from", "--to")
    _validate_date_pair(start_on, end_on, "--start-on", "--end-on")

    console.print(
        "[bold cyan]tidybox tray active.[/bold cyan] "
        "Click the icon in your top menu bar (Mac) or bottom-right system tray (Windows) to pick directories, set timetables, or organize now."
    )
    launch_tray(
        target_dir=target,
        interval_minutes=interval,
        auto_watch=not no_auto,
        config_path=config,
        dest_dir=dest,
        dated=dated,
        date_by=date_by,
        file_from=file_from,
        file_to=file_to,
        watch_start=start_on,
        watch_end=end_on,
        recursive=recursive,
    )


if __name__ == "__main__":
    app()
