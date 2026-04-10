from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import tomli_w

CONFIG_DIR = Path(os.environ.get("SQUEEZE_CONFIG_DIR", Path.home() / ".config" / "squeeze"))
CONFIG_PATH = Path(os.environ.get("SQUEEZE_CONFIG", CONFIG_DIR / "config.toml"))
DB_PATH = CONFIG_DIR / "queue.db"

VIDEO_EXTENSIONS = frozenset({
    ".mp4", ".mkv", ".avi", ".mov", ".ts", ".wmv", ".flv", ".webm", ".m4v", ".mpg", ".mpeg",
})

DEFAULT_CONFIG: dict = {
    "general": {
        "output_dir": "",
        "output_pattern": "{stem}_hevc.mp4",
        "parallel": 2,
        "threads_per_encode": 0,
        "ffmpeg_path": "ffmpeg",
        "sample_duration": 30,
    },
    "profiles": {
        "default": {
            "codec": "libx265",
            "crf": 24,
            "preset": "slow",
            "tune": "",
            "audio": "copy",
            "extra_args": ["-tag:v", "hvc1"],
        },
        "fast": {
            "codec": "libx265",
            "crf": 28,
            "preset": "medium",
            "tune": "",
            "audio": "copy",
            "extra_args": ["-tag:v", "hvc1"],
        },
        "quality": {
            "codec": "libx265",
            "crf": 20,
            "preset": "slower",
            "tune": "",
            "audio": "copy",
            "extra_args": ["-tag:v", "hvc1"],
        },
        "grain": {
            "codec": "libx265",
            "crf": 22,
            "preset": "slow",
            "tune": "grain",
            "audio": "copy",
            "extra_args": ["-tag:v", "hvc1"],
        },
    },
}


@dataclass
class Profile:
    name: str
    codec: str = "libx265"
    crf: int = 24
    preset: str = "slow"
    tune: str = ""
    audio: str = "copy"
    extra_args: list[str] = field(default_factory=lambda: ["-tag:v", "hvc1"])

    @classmethod
    def from_dict(cls, name: str, d: dict) -> Profile:
        return cls(
            name=name,
            codec=d.get("codec", "libx265"),
            crf=d.get("crf", 24),
            preset=d.get("preset", "slow"),
            tune=d.get("tune", ""),
            audio=d.get("audio", "copy"),
            extra_args=d.get("extra_args", ["-tag:v", "hvc1"]),
        )


def _deep_merge(base: dict, overlay: dict) -> dict:
    result = base.copy()
    for k, v in overlay.items():
        if k in result and isinstance(result[k], dict) and isinstance(v, dict):
            result[k] = _deep_merge(result[k], v)
        else:
            result[k] = v
    return result


def load_config() -> dict:
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "rb") as f:
            user_config = tomllib.load(f)
        return _deep_merge(DEFAULT_CONFIG, user_config)
    return DEFAULT_CONFIG.copy()


def save_config(config: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "wb") as f:
        tomli_w.dump(config, f)


def ensure_config() -> dict:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if not CONFIG_PATH.exists():
        save_config(DEFAULT_CONFIG)
    return load_config()


def get_profile(name: str, config: dict | None = None) -> Profile:
    if config is None:
        config = load_config()
    profiles = config.get("profiles", {})
    if name not in profiles:
        available = ", ".join(sorted(profiles.keys()))
        raise ValueError(f"Unknown profile '{name}'. Available: {available}")
    return Profile.from_dict(name, profiles[name])


def get_general(config: dict | None = None) -> dict:
    if config is None:
        config = load_config()
    return _deep_merge(DEFAULT_CONFIG["general"], config.get("general", {}))
