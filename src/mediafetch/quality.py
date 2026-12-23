"""Профили качества по проектам: один intent-файл, из него — в конфиги проектов.

Каждый проект хочет своё: клипер режет клипы (720p, секции 360p), переводчику
нужен видеофайл для сборки (1080p), транскрайберу — только звук (аудио).
Здесь это описано один раз; `mediafetch quality apply` раскладывает значения
в конфиги проектов, чтобы им не приходилось читать чужой формат.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from .config import Config, Projects

DEFAULT_QUALITY: dict[str, dict] = {
    "video-clipper": {"video": 720, "section": 360, "audio": False},
    "video-translator": {"video": 1080, "audio": False},
    "download-video-from-youtube": {"video": 720, "audio": False},
    "video-transcriber": {"video": 0, "audio": True},
}


def normalize_profile(profile: dict) -> dict:
    out: dict = {}
    video = profile.get("video")
    out["video"] = max(0, int(video)) if video is not None and str(video) != "" else 0
    if "section" in profile:
        section = profile.get("section")
        out["section"] = max(0, int(section)) if section not in (None, "") else 0
    out["audio"] = bool(profile.get("audio", False))
    if out["video"] <= 0:
        out["audio"] = True
    return out


def load_quality(cfg: Config) -> dict[str, dict]:
    profiles = copy.deepcopy(DEFAULT_QUALITY)
    try:
        data = json.loads(cfg.quality_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return profiles
    projects = data.get("projects") if isinstance(data, dict) else None
    if isinstance(projects, dict):
        for name, profile in projects.items():
            if isinstance(profile, dict):
                merged = dict(profiles.get(name) or {})
                merged.update(profile)
                profiles[name] = normalize_profile(merged)
    return profiles


def save_quality(cfg: Config, profiles: dict[str, dict]) -> None:
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    tmp = cfg.quality_file.with_name(cfg.quality_file.name + ".tmp")
    tmp.write_text(
        json.dumps({"projects": profiles}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    tmp.replace(cfg.quality_file)


def parse_value(key: str, raw: object) -> object:
    if key == "audio":
        if isinstance(raw, bool):
            return raw
        return str(raw).strip().lower() in ("1", "true", "yes", "да", "on")
    if raw is None or str(raw).strip() == "":
        return 0
    return int(str(raw).strip().lower().rstrip("p"))  # «1080p» тоже поймём


def set_profile(cfg: Config, project: str, values: dict) -> dict:
    profiles = load_quality(cfg)
    profile = dict(profiles.get(project) or {"video": 720, "audio": False})
    for key, raw in values.items():
        if raw is None:
            continue
        if key not in ("video", "section", "audio"):
            raise ValueError(f"неизвестное поле качества: {key}")
        profile[key] = parse_value(key, raw)
    profiles[project] = normalize_profile(profile)
    save_quality(cfg, profiles)
    return profiles[project]


def format_selector(profile: dict) -> str:
    """yt-dlp format-строка под профиль проекта."""
    video = int(profile.get("video") or 0)
    if video <= 0 or profile.get("audio"):
        return "bestaudio/best"
    return (
        f"bv*[height<={video}][ext=mp4]+ba[ext=m4a]/"
        # HLS-источники (kinescope и т. п.): звук в mp4, а не m4a — без этого
        # yt-dlp возьмёт видео без звука (b = лучший одиночный формат)
        f"bv*[height<={video}]+ba/"
        f"b[height<={video}][ext=mp4]/b[height<={video}]/b"
    )


def apply_profile(cfg: Config, project: str, projects: Projects | None = None) -> dict:
    """Записать выбранное качество в конфиг проекта. Возвращает отчёт об изменении."""
    targets = (projects or Projects()).targets
    if project not in targets:
        return {"changed": False, "project": project, "message": "видео не используется (аудио)"}
    rel, key_path = targets[project]
    path = cfg.projects_path() / rel
    if not path.is_file():
        return {"changed": False, "project": project, "message": f"нет файла {path}"}
    profile = load_quality(cfg).get(project) or {}
    video = int(profile.get("video") or 0)
    if video <= 0:
        return {"changed": False, "project": project, "message": "видео не используется (аудио)"}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"changed": False, "project": project, "message": f"конфиг не читается: {exc}"}
    node = data
    for key in key_path[:-1]:
        nxt = node.get(key)
        if not isinstance(nxt, dict):
            nxt = {}
            node[key] = nxt
        node = nxt
    old = node.get(key_path[-1])
    if old == video:
        return {"changed": False, "project": project, "file": str(path),
                "message": f"уже {video}p"}
    node[key_path[-1]] = video
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return {"changed": True, "project": project, "file": str(path), "old": old, "new": video,
            "message": f"{old} → {video}"}


def apply_all(cfg: Config, projects: Projects | None = None) -> list[dict]:
    return [apply_profile(cfg, name, projects) for name in load_quality(cfg)]
