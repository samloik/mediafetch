"""Окно из HLS-потока по байтовым диапазонам сегментов.

Kinescope (и похожие сайты) отдают видео и звук отдельными HLS-плейлистами, где
все сегменты — куски одного fMP4 (`EXT-X-BYTERANGE`). Обычный `ffmpeg -ss` по
такому потоку и `yt-dlp --download-sections` на смещении больше нуля возвращают
пустой файл, поэтому окно собираем сами: init-сегмент + байтовые диапазоны
нужных сегментов видео и аудио, затем ffmpeg склеивает их в mp4. Окно начинается
с границы сегмента (там ключевой кадр), `offset` — её абсолютное время.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
from itertools import groupby
from pathlib import Path

from .explainer import UA, _curl
from .ladder import FetchError

log = logging.getLogger("mediafetch.hls")

MAX_BYTES = 400 * 1024 * 1024  # предохранитель: окно не должно качать полфильма


def parse_playlist(text: str) -> tuple[dict | None, list[dict]]:
    """init-сегмент (EXT-X-MAP) и список сегментов с временем начала и байтами."""
    init: dict | None = None
    segments: list[dict] = []
    pending_off: str | None = None
    pending_dur: float | None = None
    t = 0.0
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#EXTINF:"):
            pending_dur = float(line[len("#EXTINF:"):].split(",", 1)[0])
        elif line.startswith("#EXT-X-BYTERANGE:"):
            pending_off = line.split(":", 1)[1].strip()
        elif line.startswith("#EXT-X-MAP:"):
            match = re.search(r'URI="([^"]+)",BYTERANGE="(\d+)@(\d+)"', line)
            if match:
                init = {"uri": match.group(1), "len": int(match.group(2)),
                        "off": int(match.group(3))}
        elif line and not line.startswith("#"):
            if pending_off is None or pending_dur is None:
                # обычные (не по байтовым диапазонам) плейлисты — не наш случай
                return None, []
            length, _, off = pending_off.partition("@")
            segments.append({"t": t, "dur": pending_dur, "len": int(length),
                             "off": int(off or 0), "uri": line})
            t += pending_dur
            pending_off = None
            pending_dur = None
    return init, segments


def _pick(formats: list[dict], height: int) -> tuple[dict | None, dict | None]:
    video = [f for f in formats
             if f.get("vcodec") not in (None, "none") and (f.get("height") or 0) <= height]
    video.sort(key=lambda f: f.get("height") or 0)
    audio = [f for f in formats if f.get("vcodec") == "none"]
    return (video[-1] if video else None), (audio[0] if audio else None)


def _range(path: Path, cfg, uri: str, first: int, last: int, ua: str, ref: str) -> None:
    _curl(cfg, ["-A", ua, "-H", f"Referer: {ref}", "-r", f"{first}-{last}",
                uri, "-o", str(path)], 180)


def _ranges_for(segments: list[dict]) -> list[tuple[str, int, int]]:
    """Диапазоны байт по файлам: у kinescope длинный ролик нарезан на несколько
    ассетов, у каждого свой URI и смещения с нуля (720p — 6 частей, 1080p — 11)."""
    ranges: list[tuple[str, int, int]] = []
    for uri, group in groupby(segments, key=lambda seg: seg["uri"]):
        chunk = list(group)
        ranges.append((uri, chunk[0]["off"], chunk[-1]["off"] + chunk[-1]["len"] - 1))
    return ranges


def _stream_file(cfg, init: dict, segments: list[dict], path: Path, ua: str, ref: str) -> None:
    """init + выбранные сегменты → один fMP4 (по одному Range на каждый файл-ассет)."""
    head = path.with_suffix(".init")
    body = path.with_suffix(".body")
    _range(head, cfg, init["uri"], init["off"], init["off"] + init["len"] - 1, ua, ref)
    with open(path, "wb") as out:
        out.write(head.read_bytes())
        head.unlink(missing_ok=True)
        for uri, first, last in _ranges_for(segments):
            _range(body, cfg, uri, first, last, ua, ref)
            out.write(body.read_bytes())
            body.unlink(missing_ok=True)


def _remux(video: Path | None, audio: Path | None, out: Path) -> None:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    if video is not None:
        cmd += ["-i", str(video)]
    if audio is not None:
        cmd += ["-i", str(audio)]
    if video is not None and audio is not None:
        cmd += ["-map", "0:v", "-map", "1:a", "-c", "copy"]
    else:
        cmd += ["-c", "copy"]
    if video is None:
        cmd += ["-vn"]
    cmd += ["-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(out)]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if result.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        raise FetchError((result.stderr or "ffmpeg не собрал окно").strip()[:200])


def download_window(cfg, url: str, start: float, end: float, out_dir: Path,
                    *, height: int = 360, audio_only: bool = False, full: bool = False,
                    progress=None, max_bytes: int = MAX_BYTES):
    """Окно [start, end] HLS-потока: (path, offset, meta) как у stream.download_window.

    `full=True` — весь ролик (все сегменты) одним Range на дорожку: yt-dlp качал бы
    HLS по фрагментам (сотни запросов), это в разы дольше.
    """
    from .opts import base_opts, ytdlp_extract
    from .probe import probe_media

    opts = base_opts(cfg, skip_download=True)
    opts.pop("format", None)
    info = ytdlp_extract(url, opts, download=False)
    formats = info.get("formats") or []
    video, audio = _pick(formats, height)
    if video is None:
        raise FetchError("в HLS-потоке нет видеодорожки")
    headers = video.get("http_headers") or {}
    ua = headers.get("User-Agent") or UA
    ref = headers.get("Referer") or url
    if audio_only:
        video = None

    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hls-", dir=str(out_dir)) as tmp:
        tmpdir = Path(tmp)
        tracks: dict[str, Path] = {}
        t0: float | None = None
        t1 = 0.0
        for name, fmt in (("v", video), ("a", audio)):
            if fmt is None:
                continue
            playlist = _curl(cfg, ["-A", ua, "-H", f"Referer: {ref}", fmt["url"]], 60)
            init, segments = parse_playlist(playlist)
            if not segments or init is None:
                raise FetchError("HLS-плейлист без байтовых диапазонов — окно не собрать")
            chosen = segments if full else [
                s for s in segments if s["t"] + s["dur"] > start and s["t"] < end]
            if not chosen:
                raise FetchError("в HLS-плейлисте нет сегментов на этот отрезок")
            size = init["len"] + sum(last - first + 1 for _, first, last in _ranges_for(chosen))
            if size > max_bytes:
                raise FetchError(f"HLS-кусок слишком большой ({size / 1048576:.0f} МБ)")
            if t0 is None:
                t0 = chosen[0]["t"]
            t1 = max(t1, chosen[-1]["t"] + chosen[-1]["dur"])
            if progress is not None:
                progress(0.05 if name == "v" else 0.45,
                         f"HLS: скачиваю {'видео' if name == 'v' else 'звук'} ({size / 1048576:.0f} МБ)")
            path = tmpdir / f"{name}.fmp4"
            _stream_file(cfg, init, chosen, path, ua, ref)
            tracks[name] = path
        if t0 is None:
            raise FetchError("нечего собирать")
        if progress is not None:
            progress(0.8, "HLS: склеиваю")
        suffix = ".m4a" if audio_only else ".mp4"
        kind_name = f"hls-full-{os.getpid()}" if full else f"window-{int(start)}-{int(end)}-{os.getpid()}"
        out = out_dir / f"{kind_name}{suffix}"
        _remux(tracks.get("v"), tracks.get("a"), out)

    probe = probe_media(out)
    duration = float(probe.get("duration") or 0.0)
    log.info("HLS-%s %s–%s: %s, %.1f с", "полное" if full else "окно", int(start), int(end),
             out.name, duration)
    if progress is not None:
        progress(1.0, "скачано")
    return out, float(t0), {
        "title": str(info.get("title") or ""),
        "duration": duration,
        "video_id": str(info.get("id") or ""),
        "width": int(probe.get("width") or 0),
        "height": int(probe.get("height") or 0),
        "user_agent": ua,
    }
