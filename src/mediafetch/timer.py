"""User-таймер: `mediafetch cookies tick` каждые N часов (обновление cookies)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

USER_UNITS = Path("~/.config/systemd/user")


def mediafetch_bin() -> str:
    candidate = Path(sys.executable).parent / "mediafetch"
    return str(candidate) if candidate.is_file() else "mediafetch"


def interval_text(hours: float) -> str:
    if hours >= 1:
        return f"{hours:g}h"
    return f"{max(60, int(hours * 3600))}s"


def unit_texts(binary: str, hours: float = 6.0) -> dict[str, str]:
    service = (
        "[Unit]\n"
        "Description=mediafetch: обновление cookies YouTube и проверка\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"ExecStart={binary} cookies tick\n"
    )
    timer = (
        "[Unit]\n"
        "Description=mediafetch: обновление cookies YouTube\n\n"
        "[Timer]\n"
        "OnBootSec=3min\n"
        f"OnUnitActiveSec={interval_text(hours)}\n"
        "AccuracySec=1min\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )
    return {"mediafetch-cookies.service": service, "mediafetch-cookies.timer": timer}


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=30)


def install_timer(
    hours: float = 6.0,
    binary: str | None = None,
    units_dir: Path | None = None,
    runner=_run,
) -> tuple[bool, str]:
    directory = (units_dir or USER_UNITS).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    for name, text in unit_texts(binary or mediafetch_bin(), hours).items():
        (directory / name).write_text(text, encoding="utf-8")
    for args in (["daemon-reload"], ["enable", "--now", "mediafetch-cookies.timer"]):
        proc = runner(["systemctl", "--user", *args])
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()[:300]
            return False, f"systemctl --user {' '.join(args)}: {detail}"
    return True, str(directory)
