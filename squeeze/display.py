from __future__ import annotations

from rich.table import Table
from rich.console import Console
from rich.text import Text

from .db import QueueItem

console = Console()


def format_size(b: int | None) -> str:
    if b is None:
        return "-"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(b) < 1024:
            return f"{b:.1f} {unit}"
        b /= 1024  # type: ignore[assignment]
    return f"{b:.1f} PB"


def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


STATUS_COLORS = {
    "pending": "dim",
    "running": "bold cyan",
    "done": "bold green",
    "failed": "bold red",
    "skipped": "yellow",
}


def print_queue(items: list[QueueItem], title: str = "Queue") -> None:
    if not items:
        console.print(f"[dim]No items in queue.[/dim]")
        return

    table = Table(title=title, show_lines=False)
    table.add_column("ID", style="dim", width=4)
    table.add_column("File", max_width=50)
    table.add_column("Profile", width=10)
    table.add_column("Status", width=10)
    table.add_column("Input", justify="right", width=10)
    table.add_column("Output", justify="right", width=10)
    table.add_column("Ratio", justify="right", width=7)
    table.add_column("Duration", justify="right", width=9)

    for item in items:
        name = item.input_path.name
        if len(name) > 48:
            name = name[:45] + "..."

        ratio = ""
        if item.input_size and item.output_size:
            pct = (item.output_size / item.input_size) * 100
            ratio = f"{pct:.0f}%"

        status_style = STATUS_COLORS.get(item.status, "")
        status_text = Text(item.status, style=status_style)

        table.add_row(
            str(item.id),
            name,
            item.profile,
            status_text,
            format_size(item.input_size),
            format_size(item.output_size),
            ratio,
            format_duration(item.duration),
        )

    console.print(table)


def print_stats(stats: dict) -> None:
    counts = stats.get("counts", {})
    parts = []
    for status in ("pending", "running", "done", "failed", "skipped"):
        n = counts.get(status, 0)
        if n > 0:
            color = STATUS_COLORS.get(status, "")
            parts.append(f"[{color}]{n} {status}[/{color}]")

    if not parts:
        console.print("[dim]Queue is empty.[/dim]")
        return

    summary = " | ".join(parts)

    input_total = sum(stats.get("input_size", {}).values())
    output_total = sum(v for k, v in stats.get("output_size", {}).items() if k == "done")
    done_input = stats.get("input_size", {}).get("done", 0)

    if done_input > 0 and output_total > 0:
        reduction = (1 - output_total / done_input) * 100
        summary += f" | {format_size(done_input)} -> {format_size(output_total)} ({reduction:.1f}% smaller)"

    console.print(summary)


def print_test_results(results: list[dict]) -> None:
    table = Table(title="Test Results")
    table.add_column("Profile")
    table.add_column("CRF", justify="right")
    table.add_column("Preset")
    table.add_column(f"Size (sample)", justify="right")
    table.add_column("Est. Full", justify="right")
    table.add_column("Speed", justify="right")
    table.add_column("Time", justify="right")

    for r in results:
        table.add_row(
            r["profile"],
            str(r["crf"]),
            r["preset"],
            format_size(r.get("sample_size")),
            format_size(r.get("estimated_full")),
            r.get("speed", "-"),
            format_duration(r.get("encode_time")),
        )

    console.print(table)
