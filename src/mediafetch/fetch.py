"""Загрузка медиа: аудио, видео по качеству проекта, участок (окно или секции).

`fetch(url, want="audio"|"video", project=…)` — единственная точка входа для проектов.
- аудио: bestaudio (для транскрибации/перевода), участок — секциями yt-dlp с откатом
  на полную загрузку;
- видео: формат из профиля качества проекта (quality.json);
- участок видео: сначала быстрое окно (ffmpeg + Range по прямой ссылке CDN), при сбое —
  секции yt-dlp (360p, одиночный прогрессивный поток);
- один источник — одна загрузка за раз (замок), готовый файл переиспользуется.
"""

from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass
from pathlib import Path

from .config import Config, load_config
from .explainer import fetch_gitdiagram, is_gitdiagram, parse_gitdiagram, video_info
from .hls import download_window as hls_window
from .httpproxy import HttpBridge
from .ladder import (
    SECTION_CLIENTS,
    FetchError,
    Refused,
    add_reason,
    client_plan,
    friendly,
    is_bot_check,
    is_format_error,
    is_refusal,
    is_terminal,
    is_transient,
    is_youtube,
    short_reason,
)
from .opts import base_opts, ytdlp_extract
from .probe import probe_media
from .quality import format_selector, load_quality
from .stream import (
    MAX_WINDOW_SECONDS,
    download_window,
    is_hls_only,
    is_url,
    source_key,
    video_id_from_url,
)

log = logging.getLogger("mediafetch.fetch")

SECTION_MAX_HEIGHT = 360
SECTION_SHORTFALL = 1.5
AUDIO_FORMAT = "bestaudio[ext=m4a]/bestaudio/best"
SECTION_FORMAT = "b[height<=360]/b[height<=480]/b[height<=720]"
# для HLS-источников без общей дорожки: только видео+аудио по отдельности
HLS_SECTION_FORMAT = ("bv*[height<=360]+ba/b[height<=360]/"
                      "bv*[height<=480]+ba/b[height<=480]")
META_TTL = 300.0
RESUME_ATTEMPTS = 4

_META_CACHE: dict[str, tuple[float, dict]] = {}
_DOWNLOADED: dict[str, Media] = {}
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


@dataclass
class Media:
    path: Path
    kind: str = "video"  # audio | video | section
    title: str = ""
    video_id: str = ""
    url: str = ""
    uploader: str = ""
    duration: float = 0.0  # длина файла в секундах
    width: int = 0
    height: int = 0
    offset: float = 0.0  # с какой секунды исходника начинается файл

    def to_dict(self) -> dict:
        data = asdict(self)
        data["path"] = str(self.path)
        return data


@contextmanager
def _http_bridge(cfg: Config):
    """На время секционной загрузки: ffmpeg ходит в сеть только через HTTP-прокси.

    yt-dlp для участков запускает внешний ffmpeg, а тот SOCKS5 не умеет и молча
    висит на подключении. Поднимаем мост HttpBridge → SOCKS и отдаём его ffmpeg
    через http_proxy/https_proxy; опции yt-dlp при этом сохраняют свой proxy.
    """
    keys = ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")
    saved = {k: os.environ.get(k) for k in keys}
    bridge = None
    try:
        bridge_url = None
        if cfg.proxy:
            bridge = HttpBridge(cfg.proxy)
            bridge_url = bridge.start()
            for key in keys:
                os.environ[key] = bridge_url
        yield bridge_url
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if bridge is not None:
            bridge.stop()


def _lock_for(key: str) -> threading.Lock:
    with _LOCKS_GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = _LOCKS[key] = threading.Lock()
        return lock


def _playlist_first(info: dict) -> dict:
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise FetchError("плейлист пуст")
        return entries[0]
    return info


def metadata(url: str, cfg: Config, ttl: float = META_TTL) -> dict:
    """Заголовок, длительность, id — без скачивания; кэш в памяти; {} при неудаче."""
    if not is_url(url):
        return {}
    cached = _META_CACHE.get(url)
    if cached and time.time() - cached[0] < ttl:
        return cached[1]
    if is_gitdiagram(url):
        meta = _gitdiagram_meta(url, cfg)
        if meta:
            _META_CACHE[url] = (time.time(), meta)
        return meta
    opts = base_opts(cfg, height=360, skip_download=True)
    try:
        if is_youtube(url):
            meta = _extract_with_clients(url, opts)
        else:
            meta = ytdlp_extract(url, opts, download=False)
    except Exception as exc:  # noqa: BLE001 - метаданные best-effort
        log.info("Метаданные недоступны (%s): %s", url, exc)
        return {}
    if meta.get("duration"):
        _META_CACHE[url] = (time.time(), meta)
    return meta


def _gitdiagram_meta(url: str, cfg: Config) -> dict:
    """Заголовок и длительность объяснялки GitDiagram из /api/video."""
    parsed = parse_gitdiagram(url)
    if parsed is None:
        return {}
    try:
        video = video_info(cfg, *parsed)
    except Exception as exc:  # noqa: BLE001 - метаданные best-effort
        log.info("GitDiagram: метаданные недоступны (%s): %s", url, str(exc)[:120])
        return {}
    plan = video.get("plan") or {}
    timing = video.get("timing") or {}
    return {
        "id": f"{parsed[0]}/{parsed[1]}",
        "title": plan.get("title") or f"{parsed[0]}/{parsed[1]}",
        "duration": timing.get("DURATION"),
        "webpage_url": url,
        "uploader": parsed[0],
    }


def _extract_with_clients(url: str, opts: dict, clients: tuple[str, ...] | None = None) -> dict:
    """Метаданные с перебором клиентов; cookies — только после бот-чека."""
    plan = client_plan(url, opts, clients)
    last: BaseException | None = None
    challenged = False
    current_ladder: str | None = None
    reasons: list[tuple[str, str]] = []
    for step in plan:
        ladder = step["ladder"]
        if ladder != current_ladder:
            if ladder == "с cookies" and not challenged:
                log.info("Анонимный заход не дал результата (%s) — cookies не помогут", last)
                break
            challenged = False
            current_ladder = ladder
        try:
            return ytdlp_extract(url, step["opts"], download=False)
        except Exception as exc:  # noqa: BLE001 - ходим по лестнице
            last = exc
            client = step["client"] or "по умолчанию"
            if is_terminal(exc):
                raise FetchError(friendly(str(exc)) or str(exc)[:300]) from exc
            if is_bot_check(exc):
                challenged = True
                add_reason(reasons, client, "бот-чек")
                continue
            if is_format_error(exc):
                add_reason(reasons, client, "формат недоступен")
                continue
            if is_refusal(exc):
                add_reason(reasons, client, short_reason(exc))
                continue
            raise
    if last is None:
        raise FetchError("нет попыток загрузки")
    raise Refused(reasons, last)


def download(
    url: str,
    cfg: Config,
    *,
    out_dir: Path,
    format: str,
    kind: str,
    section: tuple[float, float] | None = None,
    clients: tuple[str, ...] | None = None,
    progress=None,
) -> Media:
    """Скачать через yt-dlp по лестнице клиентов (анонимные, потом с cookies)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / f"dl-{uuid.uuid4().hex[:10]}"
    tmp.mkdir(parents=True, exist_ok=True)
    opts = base_opts(cfg, format=format, progress=progress)
    opts["outtmpl"] = str(tmp / "%(id)s-%(title).80s.%(ext)s")
    if section is not None:
        start, end = section
        opts["download_ranges"] = lambda info, ctx: [{"start_time": start, "end_time": end}]
        opts["force_keyframes_at_cuts"] = False

    # Секции yt-dlp качает внешним ffmpeg, а он SOCKS5 не умеет: на это время
    # поднимаем HttpBridge и отдаём его адрес и yt-dlp, и окружению ffmpeg.
    ctx = _http_bridge(cfg) if section is not None else nullcontext(None)
    with ctx as bridge_url:
        if bridge_url:
            opts["proxy"] = bridge_url
        plan = client_plan(url, opts, clients)
        info: dict | None = None
        last_exc: BaseException | None = None
        challenged = False
        current_ladder: str | None = None
        reasons: list[tuple[str, str]] = []
        for step in plan:
            ladder = step["ladder"]
            if ladder != current_ladder:
                if ladder == "с cookies":
                    # Заход с cookies — только после бот-чека: «формат недоступен» или
                    # обрыв сети файл cookies не исправит, а попытка стоит секунд.
                    if not challenged:
                        log.info("Анонимный заход не дал результата (%s) — cookies не помогут",
                                 str(last_exc or "")[:200])
                        break
                    log.info("Анонимно YouTube отбил запрос — пробую с cookies")
                challenged = False
                current_ladder = ladder
            for leftover in tmp.glob("*"):
                if leftover.is_file():
                    leftover.unlink(missing_ok=True)
            if progress is not None:
                progress(0.0, f"пробую {step['label']}")
            step_exc: BaseException | None = None
            for attempt in range(1, RESUME_ATTEMPTS + 1):
                try:
                    info = ytdlp_extract(url, step["opts"], download=True)
                    break
                except Exception as exc:  # noqa: BLE001 - решаем: докачать или дальше
                    step_exc = exc
                    if (attempt < RESUME_ATTEMPTS and is_transient(exc) and not is_bot_check(exc)
                            and not is_format_error(exc) and not is_terminal(exc)):
                        # Ссылка на CDN живёт ограниченно; новый запрос формата + докачка
                        # с .part спасают длинные ролики (403 на 80-м проценте).
                        log.warning("загрузка оборвалась (%s) — докачиваю, попытка %d из %d",
                                    str(exc)[:120], attempt, RESUME_ATTEMPTS)
                        time.sleep(1.5 * attempt)
                        continue
                    break
            if info is not None:
                break
            if step_exc is not None:
                exc = step_exc
                last_exc = exc
                client = step["client"] or "по умолчанию"
                log.warning("клиент %s не сработал: %s", step["label"], str(exc)[:200])
                if is_terminal(exc):
                    raise FetchError(friendly(str(exc)) or str(exc)[:300]) from exc
                if is_bot_check(exc):
                    challenged = True
                    add_reason(reasons, client, "бот-чек")
                elif is_format_error(exc):
                    add_reason(reasons, client, "формат недоступен")
                elif is_refusal(exc):
                    add_reason(reasons, client, short_reason(exc))
                continue
        if info is None:
            if reasons and last_exc is not None:
                raise Refused(reasons, last_exc)
            raise FetchError(
                friendly(str(last_exc or ""))
                or f"yt-dlp не смог скачать: {str(last_exc or '')[:300]}"
            )

    info = _playlist_first(info)
    files = [p for p in tmp.iterdir() if p.is_file() and p.suffix.lower() not in {".part", ".ytdl"}]
    if not files:
        raise FetchError("после скачивания не найдено файла")
    media = max(files, key=lambda p: p.stat().st_size)
    size = media.stat().st_size
    if size < 2000:
        raise FetchError(f"получился пустой файл ({size} байт)")

    passport = probe_media(media)
    full_duration = float(info.get("duration") or 0.0)
    duration = float(passport.get("duration") or 0.0)
    if not duration and section is None:
        duration = full_duration
    if section is not None:
        start, end = section
        expected = end - start
        if full_duration:
            expected = max(0.0, min(end, full_duration) - start)
        if duration and duration + SECTION_SHORTFALL < expected:
            raise FetchError(
                f"участок скачался не полностью: {duration:.1f} с из {expected:.1f} с"
            )
    log.info("скачано %s: %.1f МБ, %.1f с%s", media.name, size / 1048576, duration,
             f" (с {section[0]:.0f} с)" if section else "")
    return Media(
        path=media,
        kind=kind,
        title=str(info.get("title") or media.stem),
        video_id=str(info.get("id") or video_id_from_url(url) or ""),
        url=str(info.get("webpage_url") or url),
        uploader=str(info.get("uploader") or info.get("channel") or ""),
        duration=duration,
        width=int(passport.get("width") or 0),
        height=int(passport.get("height") or 0),
        offset=float(section[0]) if section else 0.0,
    )


def fetch(
    url: str,
    *,
    want: str = "video",
    project: str | None = None,
    quality: dict | None = None,
    start: float | None = None,
    end: float | None = None,
    out_dir: str | Path | None = None,
    progress=None,
    cfg: Config | None = None,
    keep: bool = True,
) -> Media:
    """Скачать медиа по ссылке. Качество берётся из профиля проекта (quality.json)."""
    cfg = cfg or load_config()
    if not is_url(url):
        raise FetchError("нужна ссылка http(s)://…")
    out = Path(out_dir).expanduser() if out_dir else cfg.state_dir / "downloads"
    out.mkdir(parents=True, exist_ok=True)
    profile = dict(quality) if quality else dict(
        (load_quality(cfg).get(project) or {}) if project else {}
    )
    audio_only = want == "audio" or (want == "video" and int(profile.get("video") or 0) <= 0)
    if audio_only:
        format_string, kind = AUDIO_FORMAT, "audio"
    else:
        if not profile.get("video"):
            profile = {"video": 720, "audio": False}
        format_string, kind = format_selector(profile), "video"
    section = (float(start), float(end)) if start is not None and end is not None else None
    if section is not None and section[1] <= section[0]:
        raise FetchError("конец участка раньше начала")

    if is_gitdiagram(url):
        # у yt-dlp нет экстрактора: сайт отдаёт MP4 только по запросу рендера
        return fetch_gitdiagram(url, cfg, out_dir=out, want=want, section=section,
                                progress=progress)

    with _lock_for(source_key(url)):
        if section is None and keep and url in _DOWNLOADED:
            cached = _DOWNLOADED[url]
            if cached.path.is_file() and cached.kind == kind:
                return cached

        hls = is_hls_only(url)
        if hls and section is None:
            # полный ролик HLS: один Range на дорожку вместо сотен запросов yt-dlp
            try:
                path, _offset, meta = hls_window(
                    cfg, url, 0.0, 0.0, out,
                    height=max(1, int(profile.get("video") or 720)),
                    audio_only=kind == "audio", full=True, progress=progress,
                    max_bytes=2 * 1024 ** 3,
                )
                return Media(
                    path=path,
                    kind=kind,
                    title=str(meta.get("title") or ""),
                    video_id=str(meta.get("video_id") or video_id_from_url(url) or ""),
                    url=url,
                    duration=float(meta.get("duration") or 0.0),
                    width=int(meta.get("width") or 0),
                    height=int(meta.get("height") or 0),
                )
            except Exception as exc:  # noqa: BLE001 - откат на yt-dlp
                log.warning("HLS-полная загрузка не удалась (%s) — качаю через yt-dlp", exc)
        if section is not None and kind == "video":
            if section[1] - section[0] <= MAX_WINDOW_SECONDS:
                try:
                    if hls:
                        path, offset, meta = hls_window(cfg, url, section[0], section[1], out,
                                                        height=SECTION_MAX_HEIGHT)
                    else:
                        path, offset, meta = download_window(cfg, url, section[0], section[1], out)
                    return Media(
                        path=path,
                        kind="section",
                        title=str(meta.get("title") or ""),
                        video_id=video_id_from_url(url) or "",
                        url=url,
                        duration=float(meta.get("duration") or 0.0),
                        width=int(meta.get("width") or 0),
                        height=int(meta.get("height") or 0),
                        offset=float(offset),
                    )
                except Exception as exc:  # noqa: BLE001 - откат на секции yt-dlp
                    log.warning("быстрое окно не удалось (%s) — качаю секцией через yt-dlp", exc)
            media = download(
                url, cfg, out_dir=out,
                format=HLS_SECTION_FORMAT if hls else SECTION_FORMAT, kind="section",
                section=section, clients=None if hls else SECTION_CLIENTS, progress=progress,
            )
        elif section is not None:
            if hls and kind == "audio":
                # HLS-звук: секции yt-dlp на смещении > 0 пустые, берём окно
                try:
                    path, offset, meta = hls_window(cfg, url, section[0], section[1], out,
                                                    audio_only=True)
                    return Media(
                        path=path,
                        kind="audio",
                        title=str(meta.get("title") or ""),
                        video_id=video_id_from_url(url) or "",
                        url=url,
                        duration=float(meta.get("duration") or 0.0),
                        offset=float(offset),
                    )
                except Exception as exc:  # noqa: BLE001 - откат на секции yt-dlp
                    log.warning("HLS-окно звука не удалось (%s) — качаю секцией", exc)
            try:
                media = download(
                    url, cfg, out_dir=out, format=format_string, kind=kind,
                    section=section, progress=progress,
                )
            except FetchError as exc:
                log.warning("секционная загрузка %s-%s не удалась (%s) — качаю целиком",
                            section[0], section[1], exc)
                media = download(url, cfg, out_dir=out, format=format_string, kind=kind,
                                 progress=progress)
        else:
            media = download(url, cfg, out_dir=out, format=format_string, kind=kind,
                             progress=progress)

        if keep and section is None:
            _DOWNLOADED[url] = media
        return media
