"""Профили качества по проектам и раскладка в конфиги проектов."""

from __future__ import annotations

import json

import pytest

from mediafetch import quality as Q
from mediafetch.config import Config, Projects


def make_cfg(tmp_path) -> Config:
    cfg = Config(state_dir=tmp_path / "state", projects_dir=str(tmp_path / "programs"))
    cfg.state_dir.mkdir(parents=True)
    return cfg


def test_defaults_cover_projects_and_normalize():
    profiles = Q.load_quality(Config(state_dir=__import__("pathlib").Path("/nonexistent")))
    assert profiles["video-clipper"]["video"] == 720
    assert profiles["video-clipper"]["section"] == 360
    assert profiles["video-translator"]["video"] == 1080
    assert profiles["video-transcriber"]["audio"] is True
    assert profiles["video-transcriber"]["video"] == 0


def test_set_profile_parses_values_and_persists(tmp_path):
    cfg = make_cfg(tmp_path)
    profile = Q.set_profile(cfg, "video-translator", {"video": "1080p", "audio": "false"})
    assert profile == {"video": 1080, "audio": False}
    loaded = Q.load_quality(cfg)
    assert loaded["video-translator"]["video"] == 1080
    # video=0 → аудио-режим
    assert Q.set_profile(cfg, "demo", {"video": "0"})["audio"] is True
    with pytest.raises(ValueError, match="неизвестное поле"):
        Q.set_profile(cfg, "demo", {"bitrate": "5"})


def test_format_selector():
    assert Q.format_selector({"video": 1080, "audio": False}).startswith("bv*[height<=1080]")
    selector = Q.format_selector({"video": 1080, "audio": False})
    assert selector.count("height<=1080") == 4
    # HLS-источники (kinescope): звук лежит в mp4, а не в m4a — нужен запасной bv*+ba
    assert "bv*[height<=1080]+ba/" in selector
    assert Q.format_selector({"video": 0, "audio": True}) == "bestaudio/best"


def test_apply_profile_writes_project_config(tmp_path):
    cfg = make_cfg(tmp_path)
    project = tmp_path / "programs" / "demo" / "config.json"
    project.parent.mkdir(parents=True)
    project.write_text(json.dumps({"download": {"format": "bestaudio/best"}}), encoding="utf-8")
    Q.set_profile(cfg, "demo", {"video": 1080})
    projects = Projects(targets={"demo": ("demo/config.json", ("download", "video_max_height"))})

    report = Q.apply_profile(cfg, "demo", projects)
    assert report["changed"] is True and report["new"] == 1080
    data = json.loads(project.read_text(encoding="utf-8"))
    assert data["download"]["video_max_height"] == 1080
    assert data["download"]["format"] == "bestaudio/best"

    again = Q.apply_profile(cfg, "demo", projects)
    assert again["changed"] is False and "уже" in again["message"]


def test_apply_profile_skips_audio_only_and_missing(tmp_path):
    cfg = make_cfg(tmp_path)
    Q.set_profile(cfg, "video-transcriber", {"video": 0, "audio": True})
    projects = Projects(targets={"video-transcriber": ("video-transcriber/config.json",
                                                      ("default_resolution",))})
    assert Q.apply_profile(cfg, "video-transcriber", projects)["changed"] is False
    assert Q.apply_profile(cfg, "video-clipper")["changed"] is False  # файла проекта нет
