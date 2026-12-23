"""GitDiagram: разбор ссылки, рендер и загрузка MP4."""

from __future__ import annotations

import json

import pytest

from mediafetch import explainer as E
from mediafetch import fetch as F
from mediafetch.config import Config
from mediafetch.ladder import FetchError

URL = "https://gitdiagram.com/sgrade/plan-manager/video"
VIDEO = {
    "createdAt": "2026-12-23T04:14:04.114Z",
    "plan": {"title": "Plan Manager"},
    "timing": {"DURATION": 83.6},
}


def _cfg(tmp_path):
    return Config(state_dir=tmp_path, proxy="")


def test_parse_gitdiagram() -> None:
    assert E.parse_gitdiagram(URL) == ("sgrade", "plan-manager")
    assert E.parse_gitdiagram("https://www.gitdiagram.com/sgrade/plan-manager/video/?x=1") == (
        "sgrade", "plan-manager")
    assert E.parse_gitdiagram("https://gitdiagram.com/sgrade/plan-manager") is None
    assert E.parse_gitdiagram("https://example.com/sgrade/plan-manager/video") is None
    assert E.is_gitdiagram(URL)
    assert not E.is_gitdiagram("https://youtu.be/abcdefghijk")


def test_proxy_args() -> None:
    assert E._proxy_args(type("C", (), {"proxy": ""})()) == []
    assert E._proxy_args(type("C", (), {"proxy": "socks5://127.0.0.1:10808"})()) == [
        "--socks5-hostname", "127.0.0.1:10808"]
    assert E._proxy_args(type("C", (), {"proxy": "http://proxy:3128"})()) == [
        "--proxy", "http://proxy:3128"]


def test_render_stream_progress_and_complete(monkeypatch) -> None:
    lines = [
        'data: {"status":"rendering","progress":0.1,"step":"rendering"}',
        "",
        'data: {"status":"rendering","progress":0.5,"step":"rendering"}',
        'data: {"status":"complete"}',
    ]

    class FakeProc:
        stdout = iter(lines)
        stderr = None

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(E.subprocess, "Popen", lambda *a, **kw: FakeProc())
    seen = []
    E._render(_cfg(None), "sgrade", "plan-manager", VIDEO, "/tmp/jar",
              lambda frac, text: seen.append((frac, text)))
    assert [round(f, 2) for f, _ in seen] == [0.13, 0.45]


def test_render_error_event_raises(monkeypatch) -> None:
    lines = ['data: {"status":"error","error":"The MP4 could not be made. Try again."}']

    class FakeProc:
        stdout = iter(lines)
        stderr = None

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(E.subprocess, "Popen", lambda *a, **kw: FakeProc())
    with pytest.raises(RuntimeError, match="could not be made"):
        E._render(_cfg(None), "sgrade", "plan-manager", VIDEO, "/tmp/jar", None)


def test_render_json_error_raises(monkeypatch) -> None:
    lines = ['{"ok":false,"error":"This MP4 is being made right now. Try again in a minute or two."}']

    class FakeProc:
        stdout = iter(lines)
        stderr = None

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(E.subprocess, "Popen", lambda *a, **kw: FakeProc())
    with pytest.raises(RuntimeError, match="being made right now"):
        E._render(_cfg(None), "sgrade", "plan-manager", VIDEO, "/tmp/jar", None)


def test_fetch_gitdiagram_video(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(E, "video_info", lambda cfg, user, repo: json.loads(json.dumps(VIDEO)))
    saved: list[str] = []

    def fake_render(cfg, user, repo, video, jar, progress):
        assert (user, repo) == ("sgrade", "plan-manager")
        assert video["createdAt"].startswith("2026-12-23")
        if progress:
            progress(0.4, "рендер")

    def fake_save(cfg, url, dest):
        saved.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"0" * 20000)

    monkeypatch.setattr(E, "_render", fake_render)
    monkeypatch.setattr(E, "_save_file", fake_save)
    from mediafetch import probe
    monkeypatch.setattr(probe, "probe_media",
                        lambda path: {"duration": 83.6, "width": 1280, "height": 720})
    seen = []
    media = E.fetch_gitdiagram(URL, _cfg(tmp_path), out_dir=tmp_path,
                               progress=lambda frac, text: seen.append((frac, text)))
    assert media.kind == "video"
    assert media.title == "Plan Manager"
    assert media.video_id == "sgrade/plan-manager"
    assert media.duration == 83.6
    assert media.path.name == "gitdiagram-sgrade-plan-manager.mp4"
    assert saved and "format=landscape" in saved[0] and "v=2026-12-23" in saved[0]
    assert seen[-1][0] == 1.0

    # повторный вызов не рендерит заново: файл уже лежит
    saved.clear()
    E.fetch_gitdiagram(URL, _cfg(tmp_path), out_dir=tmp_path)
    assert saved == []


def test_fetch_dispatches_gitdiagram(tmp_path, monkeypatch) -> None:
    called = {}

    def fake(url, cfg, *, out_dir, want="video", section=None, progress=None):
        called.update(url=url, want=want, section=section)
        return F.Media(path=out_dir / "x.mp4", kind="video")

    monkeypatch.setattr(F, "fetch_gitdiagram", fake)
    media = F.fetch(URL, want="video", out_dir=tmp_path, cfg=_cfg(tmp_path))
    assert media.kind == "video"
    assert called == {"url": URL, "want": "video", "section": None}


def test_metadata_gitdiagram(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(F, "video_info", lambda cfg, user, repo: json.loads(json.dumps(VIDEO)))
    F._META_CACHE.clear()
    meta = F.metadata(URL, _cfg(tmp_path))
    assert meta["title"] == "Plan Manager"
    assert meta["duration"] == 83.6
    assert meta["id"] == "sgrade/plan-manager"


def test_fetch_gitdiagram_error(tmp_path, monkeypatch) -> None:
    def boom(cfg, user, repo):
        raise RuntimeError("видео не найдено")

    monkeypatch.setattr(E, "video_info", boom)
    with pytest.raises(FetchError, match="не удалось получить данные видео"):
        E.fetch_gitdiagram(URL, _cfg(tmp_path), out_dir=tmp_path)
