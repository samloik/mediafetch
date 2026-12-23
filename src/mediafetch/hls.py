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
import time
from itertools import groupby
from pathlib import Path

from .explainer import UA, _curl, _proxy_args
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


def _run_curl(args: list[str], cfg, on_bytes, dest: Path, timeout: int = 900) -> None:
    """curl с опросом растущего файла; ненулевой код — RuntimeError (для повтора)."""
    cmd = ["curl", "-sS", "--max-time", str(timeout), *_proxy_args(cfg), *args]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        while proc.poll() is None:
            on_bytes(dest.stat().st_size if dest.exists() else 0)
            time.sleep(0.4)
    finally:
        if proc.poll() is None:
            proc.kill()
    if proc.returncode != 0:
        err = (proc.stderr.read() or b"").decode(errors="replace")[:200] if proc.stderr else ""
        raise RuntimeError(f"curl: {err or proc.returncode}")
    on_bytes(dest.stat().st_size if dest.exists() else 0)


def _range(path: Path, cfg, uri: str, first: int, last: int, ua: str, ref: str,
           on_bytes=None, attempts: int = 4) -> None:
    """Скачать диапазон байт с докачкой: длинный Range рвётся (curl 18/56)."""
    want = last - first + 1
    path.unlink(missing_ok=True)
    part = path.with_name(path.name + ".part")
    for attempt in range(1, attempts + 1):
        have = path.stat().st_size if path.exists() else 0
        if have >= want:
            break
        part.unlink(missing_ok=True)
        args = ["-A", ua, "-H", f"Referer: {ref}", "-r", f"{first + have}-{last}",
                uri, "-o", str(part)]
        try:
            if on_bytes is None:
                _curl(cfg, args, 300)
            else:
                _run_curl(args, cfg, lambda n: on_bytes(have + n), part)
            with open(path, "ab") as out:
                out.write(part.read_bytes())
            part.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001 - обрыв прокси/сервера: докачиваем остаток
            # уже скачанный кусок — верное начало диапазона, сохраняем его
            if part.exists() and part.stat().st_size:
                with open(path, "ab") as out:
                    out.write(part.read_bytes())
            part.unlink(missing_ok=True)
            if attempt >= attempts:
                raise
            log.warning("HLS: обрыв на %s байте из %s — докачиваю (попытка %d/%d)",
                        have, want, attempt + 1, attempts)
            time.sleep(1.0 * attempt)
    if on_bytes is not None:
        on_bytes(path.stat().st_size if path.exists() else 0)


def _ranges_for(segments: list[dict]) -> list[tuple[str, int, int]]:
    """Диапазоны байт по файлам: у kinescope длинный ролик нарезан на несколько
    ассетов, у каждого свой URI и смещения с нуля (720p — 6 частей, 1080p — 11)."""
    ranges: list[tuple[str, int, int]] = []
    for uri, group in groupby(segments, key=lambda seg: seg["uri"]):
        chunk = list(group)
        ranges.append((uri, chunk[0]["off"], chunk[-1]["off"] + chunk[-1]["len"] - 1))
    return ranges


def _stream_file(cfg, init: dict, segments: list[dict], path: Path, ua: str, ref: str,
                progress=None, span: tuple[float, float] = (0.02, 0.9), label: str = "") -> None:
    """init + выбранные сегменты → один fMP4 (по Range на каждый файл-ассет).

    С `progress` отдаёт долю скачанных байт в пределах `span` — человек видит,
    сколько уже загружено, и может прикинуть, сколько осталось.
    """
    ranges = _ranges_for(segments)
    total = init["len"] + sum(last - first + 1 for _, first, last in ranges)
    done = [0]
    lo, hi = span

    def report(size: int) -> None:
        if progress is None:
            return
        fraction = min(1.0, (done[0] + size) / total) if total else 0.0
        progress(lo + (hi - lo) * fraction,
                 f"HLS: скачиваю {label} ({total / 1048576:.0f} МБ)")

    head = path.with_suffix(".init")
    body = path.with_suffix(".body")
    _range(head, cfg, init["uri"], init["off"], init["off"] + init["len"] - 1, ua, ref, report)
    with open(path, "wb") as out:
        out.write(head.read_bytes())
        head.unlink(missing_ok=True)
        done[0] += init["len"]
        for uri, first, last in ranges:
            _range(body, cfg, uri, first, last, ua, ref, report)
            out.write(body.read_bytes())
            body.unlink(missing_ok=True)
            done[0] += last - first + 1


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
            if audio_only or video is None:
                span = (0.02, 0.85)
            else:
                span = (0.02, 0.5) if name == "v" else (0.5, 0.85)
            path = tmpdir / f"{name}.fmp4"
            _stream_file(cfg, init, chosen, path, ua, ref, progress=progress, span=span,
                         label="видео" if name == "v" else "звук")
            tracks[name] = path
        if t0 is None:
            raise FetchError("нечего собирать")
        if progress is not None:
            progress(0.92, "HLS: склеиваю")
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
