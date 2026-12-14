from __future__ import annotations

from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from tidybox.core import (
    find_duplicates,
    organize_directory,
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


@app.command()
def organize(
    target: Path = typer.Argument(..., exists=True, file_okay=False, dir_okay=True, help="Directory to organize."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", exists=True, dir_okay=False, help="Custom rules.yaml path."),
    dry_run: bool = typer.Option(False, "--dry-run", "-n", help="Preview changes without moving any files."),
) -> None:
    """Sort top-level files into category folders based on rules.yaml."""
    planned = organize_directory(target, config_path=config, dry_run=dry_run)

    if not planned:
        console.print("[yellow]No top-level files found to organize.[/yellow]")
        return

    title = "Organize Preview (Dry Run)" if dry_run else "Organized Files"
    table = Table(title=title, show_lines=False)
    table.add_column("File", style="cyan", no_wrap=True)
    table.add_column("Category", style="magenta")
    table.add_column("Destination", style="green")

    for src, dst, category in planned:
        table.add_row(src.name, category, str(dst.relative_to(target.resolve())))

    console.print(table)
    if dry_run:
        console.print(f"[dim]Dry run complete: {len(planned)} file(s) would be moved.[/dim]")
    else:
        console.print(f"[bold green]Done:[/bold green] Moved {len(planned)} file(s). Run [bold]tidybox undo[/bold] to revert.")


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
    target: Path = typer.Argument(..., exists=True, file_okay=False, dir_okay=True, help="Directory to revert the last tidybox action in."),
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
    interval: int = typer.Option(30, "--interval", "-i", min=1, help="Check interval in minutes (default: 30)."),
    seconds: Optional[int] = typer.Option(None, "--seconds", "-s", min=1, help="Override interval in seconds (useful for testing)."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", exists=True, dir_okay=False, help="Custom rules.yaml path."),
) -> None:
    """Watch a folder on an interval and prompt before organizing new files."""
    wait_seconds = seconds if seconds is not None else interval * 60
    unit_label = f"{wait_seconds}s" if seconds is not None else f"{interval}m"

    console.print(
        f"[bold cyan]Watching[/bold cyan] [green]{target.resolve()}[/green] every [bold]{unit_label}[/bold]. "
        "Press [bold]Ctrl+C[/bold] to stop."
    )

    def _log_status(status: str) -> None:
        if status == "organized":
            console.print("[bold green]Organized new files.[/bold green] Run [bold]tidybox undo[/bold] to revert.")
        elif status == "skipped":
            console.print("[yellow]Skipped by user.[/yellow] Will check again next cycle.")

    try:
        watch_directory(target, interval_seconds=wait_seconds, config_path=config, on_status=_log_status)
    except KeyboardInterrupt:
        console.print("\n[dim]Stopped watching.[/dim]")


@app.command()
def tray(
    target: Path = typer.Argument(Path.home() / "Downloads", exists=True, file_okay=False, dir_okay=True, help="Directory to manage (defaults to ~/Downloads)."),
    interval: int = typer.Option(30, "--interval", "-i", min=1, help="Background check interval in minutes."),
    no_auto: bool = typer.Option(False, "--no-auto", help="Start with automatic interval checks disabled (manual clicks only)."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", exists=True, dir_okay=False, help="Custom rules.yaml path."),
) -> None:
    """Launch tidybox as a menu-bar / system-tray icon."""
    console.print(
        f"[bold cyan]tidybox tray active[/bold cyan] for [green]{target.resolve()}[/green]. "
        "Look for the icon in your top menu bar (Mac) or bottom-right system tray (Windows)."
    )
    launch_tray(target, interval_minutes=interval, auto_watch=not no_auto, config_path=config)


if __name__ == "__main__":
    app()
