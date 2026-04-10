from __future__ import annotations

import os
import signal
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from rich.console import Console
from rich.progress import Progress, SpinnerColumn, BarColumn, TextColumn, TimeElapsedColumn

from . import db, encoder
from .config import Profile, get_general, get_profile, load_config

console = Console()


def run_queue(
    parallel: int | None = None,
    profile_override: str | None = None,
    dry_run: bool = False,
) -> None:
    config = load_config()
    general = get_general(config)

    if parallel is None:
        parallel = general["parallel"]

    cpu_count = os.cpu_count() or 4
    threads_per = general["threads_per_encode"]
    if threads_per == 0:
        threads_per = max(1, cpu_count // parallel)

    ffmpeg_path = general["ffmpeg_path"]
    if not encoder.check_ffmpeg(ffmpeg_path):
        console.print(
            f"[bold red]ffmpeg not found at '{ffmpeg_path}'.[/bold red]\n"
            "Install with: [bold]sudo apt install ffmpeg[/bold]"
        )
        return

    # Reset any items stuck in 'running' from a previous crash
    reset_count = db.reset_running()
    if reset_count:
        console.print(f"[yellow]Reset {reset_count} previously running item(s) back to pending.[/yellow]")

    pending = db.get_pending()
    if not pending:
        console.print("[dim]No pending items in queue.[/dim]")
        return

    console.print(f"Processing [bold]{len(pending)}[/bold] files | {parallel} parallel | {threads_per} threads each")

    if dry_run:
        for item in pending:
            profile_name = profile_override or item.profile
            profile = get_profile(profile_name, config)
            cmd = encoder.build_command(item.input_path, item.output_path, profile, threads_per, ffmpeg_path=ffmpeg_path)
            console.print(f"  [dim]{item.input_path.name}[/dim] -> [dim]{' '.join(cmd)}[/dim]")
        console.print(f"\n[dim]Dry run complete. {len(pending)} files would be processed.[/dim]")
        return

    stop_event = threading.Event()
    original_sigint = signal.getsignal(signal.SIGINT)
    force_count = 0

    def handle_sigint(signum, frame):
        nonlocal force_count
        force_count += 1
        if force_count == 1:
            console.print("\n[yellow]Stopping after current encodes finish... (Ctrl+C again to force)[/yellow]")
            stop_event.set()
        else:
            signal.signal(signal.SIGINT, original_sigint)
            raise KeyboardInterrupt

    signal.signal(signal.SIGINT, handle_sigint)

    done_count = 0
    fail_count = 0
    total_saved = 0

    try:
        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TextColumn("[progress.percentage]{task.percentage:>3.0f}%"),
            TimeElapsedColumn(),
            console=console,
        ) as progress:
            overall = progress.add_task("Overall", total=len(pending))

            with ThreadPoolExecutor(max_workers=parallel) as pool:
                futures = {}
                for item in pending:
                    if stop_event.is_set():
                        break

                    profile_name = profile_override or item.profile
                    profile = get_profile(profile_name, config)

                    task_id = progress.add_task(item.input_path.name[:40], total=item.duration or 100)
                    db.update_status(item.id, "running")

                    def make_callback(tid, dur):
                        def cb(time_s, speed):
                            if dur:
                                progress.update(tid, completed=min(time_s, dur))
                            progress.update(tid, description=f"{progress.tasks[tid].description.split(' [')[0]} [dim]{speed}[/dim]")
                        return cb

                    future = pool.submit(
                        encoder.encode,
                        input_path=item.input_path,
                        output_path=item.output_path,
                        profile=profile,
                        threads=threads_per,
                        ffmpeg_path=ffmpeg_path,
                        progress_callback=make_callback(task_id, item.duration),
                    )
                    futures[future] = (item, task_id)

                for future in as_completed(futures):
                    item, task_id = futures[future]
                    result = future.result()

                    if result.success:
                        db.update_status(item.id, "done", output_size=result.output_size)
                        progress.update(task_id, completed=item.duration or 100)
                        done_count += 1
                        if item.input_size and result.output_size:
                            total_saved += item.input_size - result.output_size
                    else:
                        db.update_status(item.id, "failed", error=result.error)
                        progress.update(task_id, description=f"[red]FAILED[/red] {item.input_path.name[:30]}")
                        fail_count += 1

                    progress.update(overall, advance=1)
                    progress.remove_task(task_id)

    finally:
        signal.signal(signal.SIGINT, original_sigint)

    console.print()
    parts = [f"[green]{done_count} done[/green]"]
    if fail_count:
        parts.append(f"[red]{fail_count} failed[/red]")
    skipped = len(pending) - done_count - fail_count
    if skipped:
        parts.append(f"[yellow]{skipped} skipped (stopped)[/yellow]")
    if total_saved > 0:
        from .display import format_size
        parts.append(f"saved {format_size(total_saved)}")

    console.print(" | ".join(parts))
