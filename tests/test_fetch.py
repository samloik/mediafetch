"""Загрузка: лестница клиентов, качество из профиля, участки и кэш потока."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mediafetch import fetch as F
from mediafetch import ladder
from mediafetch import stream as S
from mediafetch.config import Config

URL = "https://www.youtube.com/watch?v=5T6l7TDeNsw"
BOT_CHECK = (
    "ERROR: [youtube] 5T6l7TDeNsw: Sign in to confirm you\u2019re not a bot. "
    "Use --cookies-from-browser or --cookies for the authentication."
)
FORMAT = "ERROR: [youtube] 5T6l7TDeNsw: Requested format is not available. Use --list-formats"
UNAVAILABLE = "ERROR: [youtube] 5T6l7TDeNsw: Video unavailable"
INFO = {"title": "Тест", "duration": 12.0, "webpage_url": URL, "uploader": "u", "id": "5T6l7TDeNsw"}


class Scenario:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.attempts: list[dict] = []

    def next_outcome(self):
        if not self.outcomes:
            return RuntimeError("сценарий исчерпан")
        return self.outcomes.pop(0)


@pytest.fixture
def patch_ytdlp(monkeypatch):
    def install(scenario: Scenario):
        import yt_dlp

        class FakeYDL:
            def __init__(self, opts):
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url, download=True):
                opts = self.opts
                scenario.attempts.append(
                    {
                        "opts": opts,
                        "client": ((opts.get("extractor_args") or {}).get("youtube") or {})
                        .get("player_client"),
                        "format": opts.get("format"),
                        "cookies": opts.get("cookiefile"),
                    }
                )
                outcome = scenario.next_outcome()
                if isinstance(outcome, BaseException):
                    raise outcome
                folder = Path(opts["outtmpl"]).parent
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "5T6l7TDeNsw-test.mp3").write_bytes(b"0" * 4096)
                return outcome

        monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYDL)

    return install


@pytest.fixture(autouse=True)
def clean_caches():
    F._DOWNLOADED.clear()
    F._META_CACHE.clear()
    S._STREAM_CACHE.clear()
    yield
    F._DOWNLOADED.clear()
    F._META_CACHE.clear()
    S._STREAM_CACHE.clear()


@pytest.fixture
def cfg(tmp_path):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    return Config(state_dir=tmp_path / "state", proxy="", cookies_path=str(cookies))


def test_anonymous_ladder_goes_first_and_has_no_cookies(cfg, tmp_path):
    opts = {"format": "bestaudio/best", "cookiefile": str(cfg.cookies_file)}
    plan = ladder.client_plan(URL, opts)
    anon = [step for step in plan if step["ladder"] == "без cookies"]
    with_cookies = [step for step in plan if step["ladder"] == "с cookies"]
    assert len(anon) == len(ladder.supported_clients()) * 2
    assert len(with_cookies) == len(anon)
    assert "cookiefile" not in anon[0]["opts"]
    assert with_cookies[0]["opts"]["cookiefile"] == str(cfg.cookies_file)
    assert anon[0]["opts"]["format"] == "bestaudio/best"
    assert "format" not in anon[1]["opts"]
    assert anon[0]["opts"]["extractor_args"]["youtube"]["player_client"] == ["visionos"]


def test_non_youtube_has_single_attempt():
    plan = ladder.client_plan("https://vimeo.com/123", {"format": "bestaudio/best"})
    assert len(plan) == 1 and plan[0]["ladder"] == ""


def test_clients_exist_in_installed_ytdlp():
    from yt_dlp.extractor.youtube._base import INNERTUBE_CLIENTS

    alive = tuple(c for c in ladder.YT_CLIENTS if c in INNERTUBE_CLIENTS)
    assert ladder.supported_clients() == (alive or ladder.YT_CLIENTS)


def test_anonymous_success_does_not_touch_cookies(cfg, tmp_path, patch_ytdlp):
    scenario = Scenario([RuntimeError(BOT_CHECK), INFO])
    patch_ytdlp(scenario)
    media = F.fetch(URL, want="audio", out_dir=tmp_path / "out", cfg=cfg)
    assert media.title == "Тест" and media.kind == "audio"
    assert len(scenario.attempts) == 2
    assert all(a["cookies"] is None for a in scenario.attempts)
    assert scenario.attempts[0]["client"] == ["visionos"]
    assert scenario.attempts[1]["format"] is None
    assert media.path.is_file() and media.video_id == "5T6l7TDeNsw"


def test_cookies_ladder_only_after_bot_check(cfg, tmp_path, patch_ytdlp):
    n = len(ladder.supported_clients()) * 2
    scenario = Scenario([RuntimeError(BOT_CHECK)] * n + [INFO])
    patch_ytdlp(scenario)
    F.fetch(URL, want="audio", out_dir=tmp_path / "out", cfg=cfg)
    assert len(scenario.attempts) == n + 1
    assert all(a["cookies"] is None for a in scenario.attempts[:n])
    assert scenario.attempts[n]["cookies"] == str(cfg.cookies_file)
    assert scenario.attempts[n]["client"] == ["visionos"]


def test_format_errors_do_not_open_cookies_ladder(cfg, tmp_path, patch_ytdlp):
    n = len(ladder.supported_clients()) * 2
    scenario = Scenario([RuntimeError(FORMAT)] * (n + 5))
    patch_ytdlp(scenario)
    with pytest.raises(F.FetchError) as err:
        F.fetch(URL, want="audio", out_dir=tmp_path / "out", cfg=cfg)
    assert len(scenario.attempts) == n
    assert all(a["cookies"] is None for a in scenario.attempts)
    assert "yt-dlp не смог скачать" in str(err.value)


def test_terminal_error_stops_the_walk(cfg, tmp_path, patch_ytdlp):
    scenario = Scenario([RuntimeError(UNAVAILABLE), INFO])
    patch_ytdlp(scenario)
    with pytest.raises(F.FetchError) as err:
        F.fetch(URL, want="audio", out_dir=tmp_path / "out", cfg=cfg)
    assert len(scenario.attempts) == 1
    assert "видео недоступно" in str(err.value)


def test_exhausted_bot_check_names_the_real_cause(cfg, tmp_path, patch_ytdlp):
    n = len(ladder.supported_clients()) * 2 * 2
    scenario = Scenario([RuntimeError(BOT_CHECK)] * (n + 2))
    patch_ytdlp(scenario)
    with pytest.raises(F.FetchError) as err:
        F.fetch(URL, want="audio", out_dir=tmp_path / "out", cfg=cfg)
    assert len(scenario.attempts) == n
    assert "не бот" in str(err.value) and "анонимно и с cookies" in str(err.value)


def test_without_cookies_file_one_ladder_only(cfg, tmp_path, patch_ytdlp, monkeypatch):
    cfg.cookies_path = ""
    scenario = Scenario([RuntimeError(BOT_CHECK)] * 20)
    patch_ytdlp(scenario)
    with pytest.raises(F.FetchError):
        F.fetch(URL, want="audio", out_dir=tmp_path / "out", cfg=cfg)
    assert len(scenario.attempts) == len(ladder.supported_clients()) * 2
    assert all(a["cookies"] is None for a in scenario.attempts)


def test_video_format_comes_from_project_profile(cfg, tmp_path, patch_ytdlp):
    scenario = Scenario([INFO])
    patch_ytdlp(scenario)
    media = F.fetch(URL, want="video", project="video-translator",
                     out_dir=tmp_path / "out", cfg=cfg)
    assert media.kind == "video"
    fmt = scenario.attempts[0]["format"]
    assert fmt.startswith("bv*[height<=1080]") and "height<=1080" in fmt


def test_audio_project_profile_means_audio(cfg, tmp_path, patch_ytdlp):
    scenario = Scenario([INFO])
    patch_ytdlp(scenario)
    media = F.fetch(URL, want="video", project="video-transcriber",
                     out_dir=tmp_path / "out", cfg=cfg)
    assert media.kind == "audio"
    assert "bestaudio" in scenario.attempts[0]["format"]


def test_downloaded_source_is_reused_when_kept(cfg, tmp_path, patch_ytdlp):
    scenario = Scenario([INFO])
    patch_ytdlp(scenario)
    first = F.fetch(URL, want="audio", out_dir=tmp_path / "out", cfg=cfg)
    second = F.fetch(URL, want="audio", out_dir=tmp_path / "out", cfg=cfg)
    assert first.path == second.path and len(scenario.attempts) == 1


def test_audio_section_falls_back_to_full(tmp_path, monkeypatch):
    cfg = Config(state_dir=tmp_path / "state", proxy="", cookies_path="")
    calls: list[tuple] = []
    full = F.Media(path=tmp_path / "full.m4a", kind="audio", title="t")

    def fake_download(url, cfg_, *, out_dir, format, kind, section=None, clients=None,
                      progress=None):
        calls.append((section, format, kind))
        if section is not None:
            raise F.FetchError("Requested format is not available")
        return full

    monkeypatch.setattr(F, "download", fake_download)
    media = F.fetch("https://vimeo.com/1", want="audio", start=5.0, end=20.0,
                    out_dir=tmp_path, cfg=cfg)
    assert media is full
    assert calls[0][0] == (5.0, 20.0) and calls[1][0] is None


def test_video_section_prefers_fast_window(tmp_path, monkeypatch):
    cfg = Config(state_dir=tmp_path / "state", proxy="", cookies_path="")
    window = tmp_path / "window.mp4"
    window.write_bytes(b"0" * 100)

    def fake_window(cfg_, url, start, end, out_dir):
        assert (start, end) == (60.0, 80.0)
        return window, 50.6, {"title": "Ролик", "duration": 31.4, "width": 640, "height": 360}

    monkeypatch.setattr(F, "download_window", fake_window)
    monkeypatch.setattr(F, "download", lambda *a, **kw: pytest.fail("не должен был звать yt-dlp"))
    media = F.fetch(URL, want="video", project="video-clipper", start=60.0, end=80.0,
                    out_dir=tmp_path, cfg=cfg)
    assert media.kind == "section" and media.offset == 50.6
    assert media.duration == 31.4 and media.height == 360 and media.title == "Ролик"


def test_video_section_falls_back_to_ytdlp_sections(tmp_path, monkeypatch):
    cfg = Config(state_dir=tmp_path / "state", proxy="", cookies_path="")
    seen = {}

    def fake_window(*a, **kw):
        raise F.FetchError("окно не скачалось")

    def fake_download(url, cfg_, *, out_dir, format, kind, section=None, clients=None,
                      progress=None):
        seen["format"] = format
        seen["clients"] = clients
        seen["section"] = section
        return F.Media(path=tmp_path / "s.mp4", kind=kind, offset=section[0])

    monkeypatch.setattr(F, "download_window", fake_window)
    monkeypatch.setattr(F, "download", fake_download)
    media = F.fetch(URL, want="video", project="video-clipper", start=60.0, end=80.0,
                    out_dir=tmp_path, cfg=cfg)
    assert media.kind == "section" and media.offset == 60.0
    assert seen["format"] == F.SECTION_FORMAT
    assert seen["clients"] == ladder.SECTION_CLIENTS


def test_section_shortfall_falls_back_to_full_download(monkeypatch, tmp_path, patch_ytdlp):
    cfg = Config(state_dir=tmp_path / "state", proxy="", cookies_path="")
    # участок вернул 12 с из 60 — download() это ловит и fetch уходит на полную загрузку
    scenario = Scenario([dict(INFO, duration=600.0), INFO])
    patch_ytdlp(scenario)
    monkeypatch.setattr(
        F, "probe_media",
        lambda p: {"duration": 12.0, "width": 0, "height": 0, "has_video": False,
                   "has_audio": True},
    )
    media = F.fetch(URL, want="audio", start=0.0, end=60.0, out_dir=tmp_path / "out", cfg=cfg)
    assert media.offset == 0.0
    assert len(scenario.attempts) == 2


def test_stream_info_caches_in_memory_and_on_disk(tmp_path, monkeypatch):
    cfg = Config(state_dir=tmp_path / "state", proxy="", cookies_path="")
    calls: list[dict] = []

    def fake_extract(url, opts, download=True):
        calls.append(opts)
        return {"url": "https://cdn.example/video", "duration": 120.0, "title": "Ролик",
                "http_headers": {"User-Agent": "UA"}}

    monkeypatch.setattr(S, "ytdlp_extract", fake_extract)
    url, meta = S.stream_info(URL, cfg)
    assert url == "https://cdn.example/video" and meta["title"] == "Ролик"
    assert len(calls) == 1
    S.stream_info(URL, cfg)
    assert len(calls) == 1  # память
    S._STREAM_CACHE.clear()
    url2, _ = S.stream_info(URL, cfg)
    assert url2 == url and len(calls) == 1  # диск
    saved = json.loads((cfg.state_dir / "cache" / "streams.json").read_text(encoding="utf-8"))
    assert saved["yt:5T6l7TDeNsw"]["url"] == url


def test_source_key_ignores_tracking_params():
    assert S.source_key("https://www.youtube.com/watch?v=5T6l7TDeNsw&si=AAA") == "yt:5T6l7TDeNsw"
    assert S.source_key("https://youtu.be/5T6l7TDeNsw?t=10") == "yt:5T6l7TDeNsw"
    assert S.source_key("https://www.youtube.com/shorts/5T6l7TDeNsw") == "yt:5T6l7TDeNsw"
    assert S.source_key("https://vimeo.com/123/") == "https://vimeo.com/123"


def test_metadata_returns_empty_on_failure(tmp_path, monkeypatch):
    cfg = Config(state_dir=tmp_path / "state", proxy="", cookies_path="")
    monkeypatch.setattr(F, "ytdlp_extract",
                        lambda url, opts, download=True: (_ for _ in ()).throw(RuntimeError("x")))
    assert F.metadata(URL, cfg) == {}


def test_section_download_runs_under_http_bridge(tmp_path, monkeypatch):
    """ffmpeg не умеет SOCKS5: секции yt-dlp должны идти под HttpBridge."""
    import os

    cfg = Config(state_dir=tmp_path / "state", proxy="socks5://127.0.0.1:10808", cookies_path="")
    seen: dict = {}

    def fake_extract(url, opts, download=True):
        seen["http_proxy"] = os.environ.get("http_proxy")
        folder = Path(opts["outtmpl"]).parent
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "5T6l7TDeNsw-test.m4a").write_bytes(b"0" * 4096)
        return dict(INFO)

    monkeypatch.setattr(F, "ytdlp_extract", fake_extract)
    monkeypatch.setattr(F, "probe_media", lambda p: {"duration": 6.0, "width": 0, "height": 0})
    monkeypatch.setenv("http_proxy", "")
    media = F.download(URL, cfg, out_dir=tmp_path / "out", format=F.AUDIO_FORMAT, kind="audio",
                       section=(2.0, 8.0))
    assert seen["http_proxy"] and seen["http_proxy"].startswith("http://127.0.0.1:")
    assert os.environ.get("http_proxy") == ""  # окружение вернули как было
    assert media.offset == 2.0


def test_transient_403_resumes_on_same_client(cfg, tmp_path, patch_ytdlp, monkeypatch):
    monkeypatch.setattr(F.time, "sleep", lambda _s: None)
    err = "ERROR: unable to download video data: HTTP Error 403: Forbidden"
    scenario = Scenario([RuntimeError(err), INFO])
    patch_ytdlp(scenario)
    media = F.fetch(URL, want="audio", out_dir=tmp_path / "out", cfg=cfg)
    assert media.title == "Тест"
    assert len(scenario.attempts) == 2
    assert scenario.attempts[0]["client"] == scenario.attempts[1]["client"] == ["visionos"]
    assert scenario.attempts[0]["format"] == scenario.attempts[1]["format"]


def test_bot_check_is_not_retried_on_same_client(cfg, tmp_path, patch_ytdlp):
    scenario = Scenario([RuntimeError(BOT_CHECK), INFO])
    patch_ytdlp(scenario)
    F.fetch(URL, want="audio", out_dir=tmp_path / "out", cfg=cfg)
    assert len(scenario.attempts) == 2
    assert scenario.attempts[1]["format"] is None  # следующая форма того же клиента, не повтор
