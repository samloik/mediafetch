"""Прямая ссылка на поток: лестница клиентов, кэш, забывание."""

from __future__ import annotations

import pytest

from mediafetch import stream as S
from mediafetch.config import Config
from mediafetch.ladder import FetchError

URL = "https://www.youtube.com/watch?v=abcdefghijk"
INFO = {
    "url": "https://cdn.example/1",
    "title": "Поток",
    "duration": 12.5,
    "width": 640,
    "height": 360,
    "fps": 25.0,
    "http_headers": {"User-Agent": "UA"},
}


def _cfg(tmp_path):
    return Config(state_dir=tmp_path, proxy="")


@pytest.fixture(autouse=True)
def _clean_cache():
    S._STREAM_CACHE.clear()
    yield
    S._STREAM_CACHE.clear()


def test_stream_info_reads_direct_link(tmp_path, monkeypatch):
    calls = []

    def fake(url, opts, download=False):
        calls.append(opts)
        return dict(INFO)

    monkeypatch.setattr(S, "ytdlp_extract", fake)
    url, meta = S.stream_info(URL, _cfg(tmp_path))
    assert url == "https://cdn.example/1"
    assert meta["title"] == "Поток" and meta["user_agent"] == "UA" and meta["duration"] == 12.5
    assert calls[0]["extractor_args"]["youtube"]["player_client"] == ["mweb"]
    assert calls[0].get("skip_download") is True


def test_stream_info_is_cached_and_survives_restart(tmp_path, monkeypatch):
    calls = []

    def fake(url, opts, download=False):
        calls.append(1)
        return dict(INFO)

    monkeypatch.setattr(S, "ytdlp_extract", fake)
    cfg = _cfg(tmp_path)
    S.stream_info(URL, cfg)
    S.stream_info(URL, cfg)
    assert len(calls) == 1, "второй запрос берётся из памяти"

    S._STREAM_CACHE.clear()  # как после рестарта процесса
    url, meta = S.stream_info(URL, cfg)
    assert url == "https://cdn.example/1" and meta["title"] == "Поток"
    assert len(calls) == 1, "после рестарта адрес берётся с диска"


def test_missing_small_format_falls_back_to_any(tmp_path, monkeypatch):
    seen = []

    def fake(url, opts, download=False):
        seen.append(opts.get("format"))
        if opts.get("format"):
            raise RuntimeError("Requested format is not available")
        return dict(INFO)

    monkeypatch.setattr(S, "ytdlp_extract", fake)
    url, _meta = S.stream_info(URL, _cfg(tmp_path))
    assert url == "https://cdn.example/1"
    assert seen == [S.STREAM_FORMAT, None]


def test_missing_link_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "ytdlp_extract", lambda url, opts, download=False: {"title": "x"})
    with pytest.raises(FetchError, match="прямую ссылку"):
        S.stream_info(URL, _cfg(tmp_path))


def test_cached_stream_returns_meta_without_network(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "ytdlp_extract", lambda url, opts, download=False: dict(INFO))
    cfg = _cfg(tmp_path)
    assert S.cached_stream(URL) == {}
    S.stream_info(URL, cfg)
    assert S.cached_stream(URL)["title"] == "Поток"
    assert S.cached_stream(URL, cfg)["height"] == 360


def test_forget_stream_removes_memory_and_disk(tmp_path, monkeypatch):
    calls = []

    def fake(url, opts, download=False):
        calls.append(1)
        return dict(INFO)

    monkeypatch.setattr(S, "ytdlp_extract", fake)
    cfg = _cfg(tmp_path)
    S.stream_info(URL, cfg)
    S.forget_stream(URL, cfg)
    assert S.cached_stream(URL, cfg) == {}
    S.stream_info(URL, cfg)
    assert len(calls) == 2, "после забывания адрес запрашивается заново"


def test_dead_video_is_not_retried_on_another_client(tmp_path, monkeypatch):
    calls = []

    def fail(url, opts, download=False):
        calls.append(opts.get("extractor_args"))
        raise RuntimeError("ERROR: [youtube] X: This video is unavailable")

    monkeypatch.setattr(S, "ytdlp_extract", fail)
    with pytest.raises(FetchError, match="недоступно"):
        S.stream_info(URL, _cfg(tmp_path))
    assert len(calls) == 1, "после «недоступно» других клиентов не пробуем"


def test_is_hls_only() -> None:
    assert S.is_hls_only("https://kinescope.io/6EJj6i26JkuXou2Wz6e1p1")
    assert S.is_hls_only("https://edge-msk-1.kinescopecdn.net/x/master.m3u8")
    assert not S.is_hls_only("https://www.youtube.com/watch?v=abcdefghijk")
