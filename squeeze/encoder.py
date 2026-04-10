from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import Profile


@dataclass
class ProbeResult:
    duration: float | None
    size: int
    video_codec: str | None
    audio_codec: str | None
    width: int | None
    height: int | None


@dataclass
class EncodeResult:
    success: bool
    output_size: int | None = None
    encode_time: float | None = None
    speed: str | None = None
    error: str | None = None


def check_ffmpeg(ffmpeg_path: str = "ffmpeg") -> bool:
    return shutil.which(ffmpeg_path) is not None


def probe(path: Path, ffmpeg_path: str = "ffmpeg") -> ProbeResult | None:
    """Probe a video file for metadata using ffprobe."""
    ffprobe = ffmpeg_path.replace("ffmpeg", "ffprobe")
    if not shutil.which(ffprobe):
        # Fall back to just file size
        try:
            size = path.stat().st_size
            return ProbeResult(duration=None, size=size, video_codec=None, audio_codec=None, width=None, height=None)
        except OSError:
            return None

    try:
        result = subprocess.run(
            [ffprobe, "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(path)],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            return None

        data = json.loads(result.stdout)
        fmt = data.get("format", {})
        duration = float(fmt["duration"]) if "duration" in fmt else None
        size = int(fmt.get("size", path.stat().st_size))

        video_codec = audio_codec = None
        width = height = None
        for stream in data.get("streams", []):
            if stream.get("codec_type") == "video" and video_codec is None:
                video_codec = stream.get("codec_name")
                width = stream.get("width")
                height = stream.get("height")
            elif stream.get("codec_type") == "audio" and audio_codec is None:
                audio_codec = stream.get("codec_name")

        return ProbeResult(duration=duration, size=size, video_codec=video_codec, audio_codec=audio_codec, width=width, height=height)
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError):
        return None


def is_hevc(path: Path, ffmpeg_path: str = "ffmpeg") -> bool:
    """Check if a file is already HEVC encoded."""
    info = probe(path, ffmpeg_path)
    if info and info.video_codec:
        return info.video_codec.lower() in ("hevc", "h265")
    return False


def build_command(
    input_path: Path,
    output_path: Path,
    profile: Profile,
    threads: int = 0,
    sample_duration: int | None = None,
    ffmpeg_path: str = "ffmpeg",
) -> list[str]:
    """Build the ffmpeg command list."""
    cmd = [ffmpeg_path, "-y", "-hide_banner", "-progress", "pipe:1", "-nostats"]
    if sample_duration:
        cmd += ["-t", str(sample_duration)]
    cmd += ["-i", str(input_path)]
    cmd += ["-c:v", profile.codec]
    cmd += ["-crf", str(profile.crf)]
    cmd += ["-preset", profile.preset]
    if profile.tune:
        cmd += ["-tune", profile.tune]
    if threads > 0:
        cmd += ["-threads", str(threads)]
        if profile.codec == "libx265":
            cmd += ["-x265-params", f"pools={threads}"]
    cmd += ["-c:a", profile.audio]
    cmd += profile.extra_args
    cmd += [str(output_path)]
    return cmd


def encode(
    input_path: Path,
    output_path: Path,
    profile: Profile,
    threads: int = 0,
    sample_duration: int | None = None,
    ffmpeg_path: str = "ffmpeg",
    progress_callback: object = None,
) -> EncodeResult:
    """Run an ffmpeg encode. progress_callback(time_seconds, speed_str) is called with updates."""
    import time

    cmd = build_command(input_path, output_path, profile, threads, sample_duration, ffmpeg_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    start = time.monotonic()
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        last_speed = None
        current_time = 0.0

        if proc.stdout:
            for line in proc.stdout:
                line = line.strip()
                if line.startswith("out_time_us="):
                    try:
                        us = int(line.split("=", 1)[1])
                        current_time = us / 1_000_000
                    except ValueError:
                        pass
                elif line.startswith("speed="):
                    last_speed = line.split("=", 1)[1].strip()
                    if progress_callback and callable(progress_callback):
                        progress_callback(current_time, last_speed)

        proc.wait()
        elapsed = time.monotonic() - start

        if proc.returncode != 0:
            stderr = proc.stderr.read() if proc.stderr else ""
            # Clean up failed output
            if output_path.exists():
                output_path.unlink()
            return EncodeResult(success=False, encode_time=elapsed, error=stderr[-500:] if stderr else "ffmpeg exited with error")

        output_size = output_path.stat().st_size if output_path.exists() else None
        return EncodeResult(success=True, output_size=output_size, encode_time=elapsed, speed=last_speed)

    except Exception as e:
        elapsed = time.monotonic() - start
        if output_path.exists():
            output_path.unlink()
        return EncodeResult(success=False, encode_time=elapsed, error=str(e))
