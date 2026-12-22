"""Настройки mediafetch: каталог состояния, прокси, пути, уведомления."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_STATE_DIR = "~/.config/mediafetch"
DEFAULT_PROXY = "socks5h://127.0.0.1:10808"
# Стабильный публичный ролик: по нему проверяем, что cookies и прокси живы.
DEFAULT_PROBE_URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
# Общая папка VirtualBox: сюда пользователь кладёт свежий экспорт cookies из браузера.
DEFAULT_SHARED_DIR = "/media/sf_Shared-folder"
DEFAULT_NOTIFY_TOKEN = "~/.hermes/video-clipper-bot.token"
DEFAULT_NOTIFY_CHAT = 370180073
DEFAULT_PROJECTS_DIR = "~/programs"


@dataclass
class Config:
    state_dir: Path
    proxy: str = DEFAULT_PROXY
    probe_url: str = DEFAULT_PROBE_URL
    shared_dir: str = DEFAULT_SHARED_DIR
    notify_enabled: bool = True
    notify_token_file: str = DEFAULT_NOTIFY_TOKEN
    notify_chat_id: int = DEFAULT_NOTIFY_CHAT
    notify_repeat_hours: float = 12.0
    projects_dir: str = DEFAULT_PROJECTS_DIR
    timer_hours: float = 6.0
    probe_timeout: float = 20.0
    # Проба перед тревогой: одиночная волна бот-чека не должна будить уведомлением
    probe_attempts: int = 3
    probe_retry_pause: float = 30.0
    # None — файл cookies в state_dir; "" — без cookies; путь — свой файл.
    cookies_path: str | None = None

    @property
    def config_file(self) -> Path:
        return self.state_dir / "config.json"

    @property
    def cookies_file(self) -> Path:
        if self.cookies_path is None:
            return self.state_dir / "youtube_cookies.txt"
        return Path(self.cookies_path).expanduser()

    @property
    def cookies_backup(self) -> Path:
        return self.state_dir / "youtube_cookies.bak"

    @property
    def lock_file(self) -> Path:
        return self.state_dir / "youtube_cookies.lock"

    @property
    def status_file(self) -> Path:
        return self.state_dir / "cookies.json"

    @property
    def notify_state(self) -> Path:
        return self.state_dir / "notify.json"

    @property
    def quality_file(self) -> Path:
        return self.state_dir / "quality.json"

    def projects_path(self) -> Path:
        return Path(self.projects_dir).expanduser()

    def save(self) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        data = {
            "proxy": self.proxy,
            "probe_url": self.probe_url,
            "shared_dir": self.shared_dir,
            "notify_enabled": self.notify_enabled,
            "notify_token_file": self.notify_token_file,
            "notify_chat_id": self.notify_chat_id,
            "notify_repeat_hours": self.notify_repeat_hours,
            "projects_dir": self.projects_dir,
            "timer_hours": self.timer_hours,
            "probe_timeout": self.probe_timeout,
            "probe_attempts": self.probe_attempts,
            "probe_retry_pause": self.probe_retry_pause,
        }
        tmp = self.config_file.with_name(self.config_file.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.config_file)


def load_config(state_dir: str | Path | None = None) -> Config:
    """Умолчания + config.json из каталога состояния (или MEDIAFETCH_STATE_DIR)."""
    raw = state_dir or os.environ.get("MEDIAFETCH_STATE_DIR") or DEFAULT_STATE_DIR
    cfg = Config(state_dir=Path(raw).expanduser())
    if cfg.config_file.is_file():
        try:
            data = json.loads(cfg.config_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        for key in (
            "proxy", "probe_url", "shared_dir", "notify_enabled", "notify_token_file",
            "notify_chat_id", "notify_repeat_hours", "projects_dir", "timer_hours",
            "probe_timeout", "probe_attempts", "probe_retry_pause",
        ):
            if key in data:
                setattr(cfg, key, data[key])
    return cfg


@dataclass
class Projects:
    """Известные проекты и куда в их конфиге писать выбранное качество."""

    # проект → (файл конфига относительно ~/programs, путь ключа внутри JSON)
    targets: dict[str, tuple[str, tuple[str, ...]]] = field(
        default_factory=lambda: {
            "video-clipper": ("video-clipper/config.json", ("default_resolution",)),
            "video-translator": (
                "video-translator/config.json",
                ("download", "video_max_height"),
            ),
            "download-video-from-youtube": (
                "download-video-from-youtube/config.json",
                ("default_resolution",),
            ),
        }
    )
