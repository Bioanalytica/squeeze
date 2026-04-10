# squeeze

Queued HEVC video transcoding with ffmpeg. A Python CLI for batch-compressing video libraries on multi-core servers using configurable encoding profiles.

Built to replace ad-hoc shell scripts with a persistent queue, graceful interrupts, resumable jobs, and a test mode for dialing in encoder settings before committing to a full library.

## Why

Running `ffmpeg` manually across a library of 2160p videos is painful: no queue, no resume after Ctrl+C, no way to compare encoder settings without wiring up shell loops. `squeeze` wraps ffmpeg with a SQLite-backed queue, a profile system, and parallel worker orchestration so you can point it at a directory and walk away.

On a dual-socket Xeon Gold 6138 (40 cores / 80 threads), running two parallel libx265 encodes with 40 threads each is roughly the sweet spot for batch throughput.

## Requirements

- Python 3.12+
- [uv](https://github.com/astral-sh/uv) for dependency management
- ffmpeg with libx265 support (BtbN static build recommended, see below)

### Installing ffmpeg

The Ubuntu apt package works but ships an older libx265. For a full-featured static build matching the BtbN nightlies:

```bash
curl -L https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz \
  | sudo tar xJ --strip-components=2 -C /usr/local/bin \
  --wildcards '*/bin/ffmpeg' '*/bin/ffprobe'
```

## Installation

```bash
git clone git@github.com:Bioanalytica/squeeze.git
cd squeeze
uv sync
```

The `squeeze` command is registered as a script entrypoint, so `uv run squeeze` works from the project directory.

For global access, add an alias to your shell config:

```zsh
alias squeeze='uv run --project ~/site/squeeze squeeze'
```

## Quick Start

```bash
# Create the default config at ~/.config/squeeze/config.toml
squeeze config --init

# Add a directory of videos to the queue
squeeze add ~/Videos/raw -r

# Check what's queued
squeeze status

# Process the queue (defaults: 2 parallel, auto thread allocation)
squeeze run
```

## Commands

### `squeeze add [PATHS...]`

Add files or directories to the queue. Automatically probes each file with ffprobe for duration and codec, and skips files that are already HEVC.

```bash
squeeze add movie.mkv                          # Single file
squeeze add ~/Videos -r                        # Directory, recursive
squeeze add ~/Videos -r -p quality             # Use the 'quality' profile
squeeze add ~/Videos -r -g "*.mkv"             # Only .mkv files
squeeze add movie1.mkv movie2.mp4 movie3.mov   # Multiple files
```

Options:
- `-p, --profile NAME` use a specific encoding profile (default: `default`)
- `-r, --recursive` scan directories recursively
- `-g, --glob PATTERN` custom glob pattern for directory scans

Recognized video extensions: `.mp4`, `.mkv`, `.avi`, `.mov`, `.ts`, `.wmv`, `.flv`, `.webm`, `.m4v`, `.mpg`, `.mpeg`.

### `squeeze run`

Process all pending items in the queue.

```bash
squeeze run                    # Use config defaults
squeeze run -j 4               # Run 4 encodes in parallel
squeeze run -p fast            # Override profile for all queued items
squeeze run --dry-run          # Print the ffmpeg commands without executing
```

Options:
- `-j, --parallel N` number of simultaneous encodes (overrides config)
- `-p, --profile NAME` override the profile for all items in this run
- `--dry-run` show what would be encoded without running ffmpeg

**Graceful stop:** Press Ctrl+C once to finish currently running encodes without starting new ones. Press Ctrl+C a second time to force exit. Items in the `running` state when the process exits uncleanly get reset to `pending` on the next run, so work is never lost.

### `squeeze status`

Show the current state of the queue as a Rich table.

```bash
squeeze status                 # Active items (pending + running)
squeeze status --all           # Everything including done/failed/skipped
squeeze status --json          # Machine-readable output
```

Displays per-item: ID, filename, profile, status, input size, output size, compression ratio, duration. The summary line shows counts by status and total bytes saved.

### `squeeze test FILE`

Encode a short sample of a file with multiple profiles or CRF values, then compare the results side by side. This is the fastest way to find the right settings before committing to a full library.

```bash
# Compare the default profiles
squeeze test movie.mkv

# Compare specific profiles
squeeze test movie.mkv --profiles default,quality,grain

# Sweep CRF values (uses 'default' profile as the base)
squeeze test movie.mkv --crf 18,20,22,24,26

# Longer sample for more representative results
squeeze test movie.mkv --duration 60
```

The comparison table shows sample size, estimated full-file size (extrapolated), encode speed, and wall time. Test output files are left in `/tmp/squeeze-test-XXXXXX/` for visual quality comparison.

### `squeeze config`

Manage the TOML config file.

```bash
squeeze config                 # Show current config
squeeze config --init          # Create default config if missing
squeeze config --edit          # Open in $EDITOR
squeeze config --path          # Print config file path
```

### `squeeze clear`

Remove items from the queue. Asks for confirmation unless `-y` is passed.

```bash
squeeze clear --done           # Clean up completed items (default)
squeeze clear --failed         # Remove failed items
squeeze clear --all            # Clear everything
squeeze clear --done -y        # Skip confirmation
```

## Configuration

Config lives at `~/.config/squeeze/config.toml` (overridable via `SQUEEZE_CONFIG` env var). It's structured as a `[general]` section plus one `[profiles.NAME]` table per encoding profile.

### General settings

```toml
[general]
output_dir = ""                     # Empty = alongside source file
output_pattern = "{stem}_hevc.mp4"  # {stem}, {ext}, {name} placeholders
parallel = 2                        # Default parallel encodes
threads_per_encode = 0              # 0 = auto (cpu_count / parallel)
ffmpeg_path = "ffmpeg"              # Path to ffmpeg binary
sample_duration = 30                # Default seconds for `test` command
```

### Profiles

Each profile defines the encoding parameters for ffmpeg. The default config includes four profiles:

```toml
[profiles.default]
codec = "libx265"
crf = 24
preset = "slow"
tune = ""
audio = "copy"
extra_args = ["-tag:v", "hvc1"]

[profiles.fast]
crf = 28
preset = "medium"
# ... (faster encodes, larger files)

[profiles.quality]
crf = 20
preset = "slower"
# ... (smaller files, slower encodes)

[profiles.grain]
crf = 22
preset = "slow"
tune = "grain"
# ... (preserves film grain)
```

Add your own profiles by creating new `[profiles.NAME]` tables. All fields except `codec` are optional and fall back to sensible defaults.

**CRF guide for libx265:**
- 18 to 20: visually lossless, large files
- 22 to 24: excellent quality, good compression (default territory)
- 26 to 28: noticeable compression, much smaller files
- 30+: heavy compression, visible artifacts

### Thread allocation

With 80 threads available, the auto-calculation splits them across parallel workers:

- `parallel=1, threads_per_encode=0` gives one encode with 80 threads
- `parallel=2, threads_per_encode=0` gives two encodes with 40 threads each
- `parallel=4, threads_per_encode=0` gives four encodes with 20 threads each

libx265 scales well up to roughly 40 to 48 threads per encode, so `parallel=2` is typically the best throughput on a 40-core machine. The encoder sets both `-threads N` and `-x265-params pools=N` to prevent x265 from ignoring the thread limit and oversubscribing the CPU when running parallel jobs.

## Queue Storage

The SQLite queue database lives at `~/.config/squeeze/queue.db`. It uses WAL mode for concurrent read/write from the worker thread pool. Each item tracks input path, output path, profile, status, file sizes, duration, error messages, and timestamps for created/started/finished.

The `input_path` column has a UNIQUE constraint, so the same file cannot be added to the queue twice. If you want to re-encode a file with different settings, either clear it first (`squeeze clear`) or delete the output file and use a different output pattern.

## Project Structure

```
squeeze/
├── pyproject.toml
├── README.md
└── squeeze/
    ├── __init__.py
    ├── cli.py          # Typer CLI (add, run, status, test, config, clear)
    ├── config.py       # TOML loading, Profile dataclass, defaults
    ├── db.py           # SQLite queue operations
    ├── encoder.py      # ffmpeg/ffprobe subprocess wrapper
    ├── runner.py       # ThreadPoolExecutor orchestration, signal handling
    └── display.py      # Rich tables, formatting helpers
```

Dependencies: `typer`, `rich`, `tomli-w`. Everything else is stdlib.

## License

MIT
