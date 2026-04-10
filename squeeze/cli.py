from __future__ import annotations

import os
import subprocess
from pathlib import Path

import typer
from rich.console import Console

from . import db
from .config import (
    VIDEO_EXTENSIONS,
    CONFIG_PATH,
    ensure_config,
    get_general,
    get_profile,
    load_config,
    save_config,
    DEFAULT_CONFIG,
)
from .display import console, format_size, print_queue, print_stats, print_test_results
from .encoder import check_ffmpeg, encode, is_hevc, probe
from .runner import run_queue

app = typer.Typer(
    name="squeeze",
    help="Queued HEVC video transcoding with ffmpeg.",
    no_args_is_help=True,
)


@app.command()
def add(
    paths: list[Path] = typer.Argument(..., help="Files or directories to add"),
    profile: str = typer.Option("default", "-p", "--profile", help="Encoding profile"),
    recursive: bool = typer.Option(False, "-r", "--recursive", help="Scan directories recursively"),
    glob_pattern: str = typer.Option("", "-g", "--glob", help="Custom glob pattern for directories"),
) -> None:
    """Add video files to the encoding queue."""
    config = ensure_config()
    general = get_general(config)
    ffmpeg_path = general["ffmpeg_path"]

    # Validate profile exists
    try:
        get_profile(profile, config)
    except ValueError as e:
        console.print(f"[red]{e}[/red]")
        raise typer.Exit(1)

    files: list[Path] = []
    for p in paths:
        if p.is_file():
            if p.suffix.lower() in VIDEO_EXTENSIONS:
                files.append(p.resolve())
            else:
                console.print(f"[yellow]Skipping '{p.name}': not a recognized video extension[/yellow]")
        elif p.is_dir():
            pattern = glob_pattern or "*"
            method = p.rglob if recursive else p.glob
            for f in sorted(method(pattern)):
                if f.is_file() and f.suffix.lower() in VIDEO_EXTENSIONS:
                    files.append(f.resolve())
        else:
            console.print(f"[yellow]Skipping '{p}': not found[/yellow]")

    if not files:
        console.print("[dim]No video files found.[/dim]")
        raise typer.Exit(0)

    output_dir = general["output_dir"]
    output_pattern = general["output_pattern"]
    added = 0
    skipped_hevc = 0
    skipped_exists = 0

    has_ffprobe = check_ffmpeg(ffmpeg_path)

    for f in files:
        # Build output path
        if output_dir:
            out_parent = Path(output_dir)
        else:
            out_parent = f.parent

        out_name = output_pattern.format(stem=f.stem, ext=f.suffix, name=f.name)
        out_path = out_parent / out_name

        # Check if already HEVC
        if has_ffprobe and is_hevc(f, ffmpeg_path):
            console.print(f"[yellow]Skipping '{f.name}': already HEVC[/yellow]")
            skipped_hevc += 1
            continue

        # Probe for metadata
        info = probe(f, ffmpeg_path) if has_ffprobe else None
        input_size = info.size if info else f.stat().st_size
        duration = info.duration if info else None

        result = db.add_item(
            input_path=f,
            output_path=out_path,
            profile=profile,
            input_size=input_size,
            duration=duration,
        )

        if result is None:
            skipped_exists += 1
        else:
            added += 1
            console.print(f"  [green]+[/green] {f.name} ({format_size(input_size)})")

    console.print()
    parts = [f"[green]{added} added[/green]"]
    if skipped_exists:
        parts.append(f"[dim]{skipped_exists} already in queue[/dim]")
    if skipped_hevc:
        parts.append(f"[yellow]{skipped_hevc} already HEVC[/yellow]")
    console.print(" | ".join(parts))


@app.command()
def run(
    parallel: int | None = typer.Option(None, "--parallel", "-j", help="Number of parallel encodes"),
    profile: str | None = typer.Option(None, "-p", "--profile", help="Override profile for all items"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be encoded without doing it"),
) -> None:
    """Process the encoding queue."""
    ensure_config()
    run_queue(parallel=parallel, profile_override=profile, dry_run=dry_run)


@app.command()
def status(
    all_items: bool = typer.Option(False, "--all", "-a", help="Show all items including done/failed"),
    as_json: bool = typer.Option(False, "--json", help="Output as JSON"),
) -> None:
    """Show queue status."""
    ensure_config()

    if as_json:
        import json
        items = db.get_all()
        data = [
            {
                "id": i.id,
                "input": str(i.input_path),
                "output": str(i.output_path),
                "profile": i.profile,
                "status": i.status,
                "input_size": i.input_size,
                "output_size": i.output_size,
                "duration": i.duration,
            }
            for i in items
        ]
        console.print_json(json.dumps(data))
        return

    if all_items:
        items = db.get_all()
        print_queue(items, title="All Queue Items")
    else:
        pending = db.get_all("pending")
        running = db.get_all("running")
        items = running + pending
        print_queue(items, title="Active Queue")

    stats = db.get_stats()
    print_stats(stats)


@app.command()
def test(
    file: Path = typer.Argument(..., help="Video file to test"),
    profiles: str = typer.Option("default,fast,quality", "--profiles", help="Comma-separated profiles to compare"),
    crf_values: str = typer.Option("", "--crf", help="Comma-separated CRF values to test (uses default profile as base)"),
    duration: int | None = typer.Option(None, "--duration", "-d", help="Sample duration in seconds"),
) -> None:
    """Encode short samples with different profiles to compare."""
    config = ensure_config()
    general = get_general(config)
    ffmpeg_path = general["ffmpeg_path"]
    sample_duration = duration or general["sample_duration"]

    if not check_ffmpeg(ffmpeg_path):
        console.print(
            f"[bold red]ffmpeg not found.[/bold red]\n"
            "Install with: [bold]sudo apt install ffmpeg[/bold]"
        )
        raise typer.Exit(1)

    if not file.is_file():
        console.print(f"[red]File not found: {file}[/red]")
        raise typer.Exit(1)

    # Get file info
    info = probe(file, ffmpeg_path)
    if info:
        console.print(f"Source: [bold]{file.name}[/bold] | {format_size(info.size)} | {info.video_codec} | {info.width}x{info.height}")
        if info.duration:
            from .display import format_duration
            console.print(f"Duration: {format_duration(info.duration)} | Testing first {sample_duration}s")
    console.print()

    import tempfile
    tmp_dir = Path(tempfile.mkdtemp(prefix="squeeze-test-"))

    tests: list[tuple[str, Profile]] = []

    if crf_values:
        # Test different CRF values with default profile as base
        base = get_profile("default", config)
        for crf_str in crf_values.split(","):
            crf = int(crf_str.strip())
            p = Profile(name=f"crf-{crf}", codec=base.codec, crf=crf, preset=base.preset, tune=base.tune, audio=base.audio, extra_args=base.extra_args)
            tests.append((f"crf-{crf}", p))
    else:
        for name in profiles.split(","):
            name = name.strip()
            try:
                p = get_profile(name, config)
                tests.append((name, p))
            except ValueError:
                console.print(f"[yellow]Unknown profile '{name}', skipping[/yellow]")

    if not tests:
        console.print("[red]No valid profiles to test.[/red]")
        raise typer.Exit(1)

    cpu_count = os.cpu_count() or 4
    threads = max(1, cpu_count // 2)

    results: list[dict] = []
    for name, profile in tests:
        out_path = tmp_dir / f"test_{name}.mp4"
        console.print(f"Testing [bold]{name}[/bold] (crf={profile.crf}, preset={profile.preset})...", end=" ")

        result = encode(
            input_path=file,
            output_path=out_path,
            profile=profile,
            threads=threads,
            sample_duration=sample_duration,
            ffmpeg_path=ffmpeg_path,
        )

        if result.success:
            console.print("[green]done[/green]")
            est_full = None
            if info and info.duration and result.output_size and sample_duration:
                est_full = int(result.output_size * (info.duration / sample_duration))

            results.append({
                "profile": name,
                "crf": profile.crf,
                "preset": profile.preset,
                "sample_size": result.output_size,
                "estimated_full": est_full,
                "speed": result.speed,
                "encode_time": result.encode_time,
            })
        else:
            console.print(f"[red]failed: {result.error}[/red]")

    if results:
        console.print()
        print_test_results(results)
        console.print(f"\n[dim]Test files in: {tmp_dir}[/dim]")
    else:
        console.print("[red]All tests failed.[/red]")
        # Clean up
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)


@app.command()
def config(
    show: bool = typer.Option(False, "--show", "-s", help="Show current config"),
    edit: bool = typer.Option(False, "--edit", "-e", help="Open config in $EDITOR"),
    init: bool = typer.Option(False, "--init", help="Create default config file"),
    path: bool = typer.Option(False, "--path", help="Print config file path"),
) -> None:
    """Manage configuration."""
    if path:
        console.print(str(CONFIG_PATH))
        return

    if init:
        if CONFIG_PATH.exists():
            console.print(f"[yellow]Config already exists at {CONFIG_PATH}[/yellow]")
        else:
            ensure_config()
            console.print(f"[green]Created config at {CONFIG_PATH}[/green]")
        return

    if edit:
        ensure_config()
        editor = os.environ.get("EDITOR", "nano")
        subprocess.run([editor, str(CONFIG_PATH)])
        return

    # Default: show config
    cfg = ensure_config()
    import tomli_w
    from rich.syntax import Syntax
    console.print(f"[dim]# {CONFIG_PATH}[/dim]\n")
    console.print(Syntax(tomli_w.dumps(cfg), "toml", theme="monokai"))


@app.command()
def clear(
    done: bool = typer.Option(False, "--done", help="Clear completed items"),
    failed: bool = typer.Option(False, "--failed", help="Clear failed items"),
    all_items: bool = typer.Option(False, "--all", help="Clear entire queue"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation"),
) -> None:
    """Clear items from the queue."""
    ensure_config()

    statuses: list[str] = []
    if all_items:
        statuses = ["pending", "running", "done", "failed", "skipped"]
    else:
        if done:
            statuses.append("done")
        if failed:
            statuses.append("failed")
        if not statuses:
            statuses = ["done"]  # default

    label = ", ".join(statuses)
    if not yes:
        confirm = typer.confirm(f"Clear all '{label}' items from queue?")
        if not confirm:
            raise typer.Abort()

    count = db.clear(statuses)
    console.print(f"[green]Cleared {count} item(s).[/green]")


if __name__ == "__main__":
    app()
