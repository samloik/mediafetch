"""Прямая ссылка на поток CDN и быстрое скачивание участка через ffmpeg + Range.

stream_info() — один запрос через yt-dlp (mweb/android_vr) с кэшем 10 минут в памяти и
на диске (state_dir/streams.json). download_window() — ffmpeg -copyts -ss/-to -c copy по
прямой ссылке: на живом ролике 30 с участка берутся за секунды вместо минут yt-dlp-секций.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .config import Config
from .httpproxy import HttpBridge
from .ladder import STREAM_CLIENTS, FetchError, friendly, is_terminal, is_youtube
from .opts import base_opts, ytdlp_extract
from .probe import first_time, probe_media

log = logging.getLogger("mediafetch.stream")

STREAM_FORMAT = "bv*[height<=480]/b[height<=480]/bv*/b"
# Сайты, где видео есть только HLS-плейлистом (m3u8) и без общей дорожки.
# Окно ffmpeg+copy по такому потоку режет по сегментам и теряет звук, поэтому
# участки берём секциями yt-dlp с явным bv*+ba.
HLS_ONLY_HOSTS = ("kinescope.io", "kinescopecdn.net")


def is_hls_only(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in HLS_ONLY_HOSTS)
STREAM_TTL = 600.0
WINDOW_PAD = 6.0  # запас перед началом: первый кадр должен быть ключевым
WINDOW_TAIL = 2.0
MAX_WINDOW_SECONDS = 30 * 60
SECTION_TIMEOUT = 600.0

_STREAM_CACHE: dict[str, tuple[float, str, dict]] = {}


def is_url(text: str) -> bool:
    t = text.strip().lower()
    return t.startswith(("http://", "https://", "www."))


def video_id_from_url(url: str) -> str | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if host.endswith("youtu.be"):
        candidate = parts.path.lstrip("/").split("/")[0]
        return candidate[:11] if len(candidate) >= 11 else None
    if host.endswith("youtube.com") or host.endswith("youtube-nocookie.com"):
        v = parse_qs(parts.query).get("v")
        if v and len(v[0]) >= 11:
            return v[0][:11]
        for marker in ("/shorts/", "/live/", "/embed/"):
            if marker in parts.path:
                candidate = parts.path.split(marker, 1)[1].split("/")[0]
                return candidate[:11] if len(candidate) >= 11 else None
    return None


def source_key(url: str) -> str:
    """Ключ кэша: id ролика, а не сырая ссылка (…?si=ABC и …?si=ABCDEF — один ролик)."""
    video_id = video_id_from_url(url)
    if video_id and is_youtube(url):
        return f"yt:{video_id}"
    return url.strip().rstrip("/")


def _streams_file(cfg: Config) -> Path:
    return cfg.state_dir / "cache" / "streams.json"


def _load_disk_stream(key: str, cfg: Config) -> tuple[str, dict] | None:
    try:
        data = json.loads(_streams_file(cfg).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entry = data.get(key) if isinstance(data, dict) else None
    if not isinstance(entry, dict):
        return None
    if time.time() - float(entry.get("ts") or 0) >= STREAM_TTL:
        return None
    url = str(entry.get("url") or "")
    if not url:
        return None
    return url, dict(entry.get("meta") or {})


def _save_disk_stream(key: str, url: str, meta: dict, cfg: Config) -> None:
    path = _streams_file(cfg)
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    now = time.time()
    data = {
        k: v for k, v in data.items()
        if isinstance(v, dict) and now - float(v.get("ts") or 0) < STREAM_TTL
    }
    data[key] = {"ts": now, "url": url, "meta": meta}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:  # кэш — не повод падать
        log.info("кэш потоков не записался: %s", exc)


def stream_info(url: str, cfg: Config) -> tuple[str, dict]:
    """Прямая ссылка на поток (видео-дорожка) + метаданные; кэш 10 минут."""
    key = source_key(url)
    cached = _STREAM_CACHE.get(key)
    if cached and time.time() - cached[0] < STREAM_TTL:
        return cached[1], cached[2]
    disk = _load_disk_stream(key, cfg)
    if disk is not None:
        _STREAM_CACHE[key] = (time.time(), disk[0], disk[1])
        return disk
    base = base_opts(cfg, format=STREAM_FORMAT, skip_download=True)
    base["socket_timeout"] = 8
    last_error: Exception | None = None
    info: dict = {}
    for client in STREAM_CLIENTS:
        for fmt in (STREAM_FORMAT, None):
            opts = dict(base)
            opts["extractor_args"] = {"youtube": {"player_client": [client]}}
            if fmt is None:
                opts.pop("format", None)
            try:
                info = ytdlp_extract(url, opts, download=False)
            except Exception as exc:  # noqa: BLE001 - причина уйдёт наверх
                last_error = exc
                log.info("Поток через %s (%s) не получен: %s", client, fmt or "любой",
                         str(exc)[:110])
                if "requested format is not available" in str(exc).lower():
                    continue
                if is_terminal(exc):
                    # видео нет/приватное: следующие клиенты и форматы не помогут
                    raise FetchError(friendly(str(exc)) or str(exc)[:300]) from exc
                break
            if info.get("url"):
                break
        if info.get("url"):
            break
    stream_url = str(info.get("url") or "")
    if not stream_url:
        raise FetchError(
            f"сайт не отдал прямую ссылку на поток: {str(last_error or '').strip()[:200]}"
        )
    meta = {
        "duration": float(info.get("duration") or 0.0),
        "width": int(info.get("width") or 0),
        "height": int(info.get("height") or 0),
        "fps": float(info.get("fps") or 0.0),
        "title": str(info.get("title") or ""),
        "user_agent": (info.get("http_headers") or {}).get("User-Agent", ""),
    }
    _STREAM_CACHE[key] = (time.time(), stream_url, meta)
    _save_disk_stream(key, stream_url, meta, cfg)
    return stream_url, meta


def cached_stream(url: str, cfg: Config | None = None) -> dict:
    """Метаданные потока из кэша (память, затем диск) — без обращения к сайту."""
    key = source_key(url)
    entry = _STREAM_CACHE.get(key)
    if entry and time.time() - entry[0] < STREAM_TTL:
        return dict(entry[2])
    if cfg is not None:
        disk = _load_disk_stream(key, cfg)
        if disk is not None:
            _STREAM_CACHE[key] = (time.time(), disk[0], disk[1])
            return dict(disk[1])
    return {}


def forget_stream(url: str, cfg: Config | None = None) -> None:
    """Забыть адрес потока: следующий запрос возьмёт свежий (CDN подвис на старом)."""
    key = source_key(url)
    _STREAM_CACHE.pop(key, None)
    if cfg is None:
        return
    path = _streams_file(cfg)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict) or key not in data:
        return
    data.pop(key, None)
    try:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:  # кэш — не повод падать
        log.info("кэш потоков не обновился: %s", exc)


def download_window(
    cfg: Config, url: str, start: float, end: float, out_dir: Path
) -> tuple[Path, float, dict]:
    """Скачать [start, end] прямо из потока: ffmpeg + HTTP Range, без yt-dlp-секций."""
    stream_url, meta = stream_info(url, cfg)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"window-{int(start)}-{int(end)}-{os.getpid()}.mp4"
    begin = max(0.0, start - WINDOW_PAD)
    stop = end + WINDOW_TAIL
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-copyts"]
    if meta.get("user_agent"):
        cmd += ["-user_agent", meta["user_agent"]]
    cmd += ["-ss", f"{begin:.3f}", "-i", stream_url, "-to", f"{stop:.3f}", "-c", "copy", str(out)]

    proxy_keys = ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")
    saved = {k: os.environ.get(k) for k in proxy_keys}
    bridge = None
    try:
        if cfg.proxy:
            bridge = HttpBridge(cfg.proxy)
            bridge_url = bridge.start()
            for key in saved:
                os.environ[key] = bridge_url
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=SECTION_TIMEOUT)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if bridge is not None:
            bridge.stop()
    if result.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        raise FetchError((result.stderr or "ffmpeg не отдал файл").strip()[:200])
    info = probe_media(out)
    offset = first_time(out)
    if offset is None:
        offset = begin
    # Файл с -copyts хранит метки исходника (start_time = offset); remuxить его не нужно,
    # но длительность контейнера включает start_time — отдаём длину самого окна.
    duration = float(info.get("duration") or 0.0)
    if offset > 0 and duration:
        duration = max(0.0, duration - offset)
    return out, float(offset), {**meta, "duration": duration, **{
        k: info.get(k, 0) for k in ("width", "height")
    }}
