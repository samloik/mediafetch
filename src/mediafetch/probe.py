"""ffprobe-обёртки: длительность, размеры, стартовое время файла."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path


def probe_media(path: Path, ffprobe: str = "ffprobe") -> dict:
    """Паспорт файла: duration, width, height, has_video, has_audio (пусто при ошибке)."""
    cmd = [
        ffprobe, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if proc.returncode != 0:
            return {}
        data = json.loads(proc.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    try:
        duration = float(fmt.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    return {
        "duration": duration,
        "width": int((video or {}).get("width") or 0),
        "height": int((video or {}).get("height") or 0),
        "has_video": video is not None,
        "has_audio": audio is not None,
    }


def first_time(path: Path, ffprobe: str = "ffprobe") -> float | None:
    """С какой секунды начинается файл: ffmpeg с -copyts сохраняет метки."""
    probes = [
        ["-select_streams", "v:0", "-show_entries", "stream=start_time", "-of", "csv=p=0"],
        ["-show_entries", "format=start_time", "-of", "csv=p=0"],
    ]
    for extra in probes:
        cmd = [ffprobe, "-v", "error", *extra, str(path)]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            value = (proc.stdout or "").strip().split(",")[0]
            if value:
                return float(value)
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
    return None
