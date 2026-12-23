"""GitDiagram: объясняющие видео, которые сайт собирает в MP4 по запросу.

В HTML страницы `/user/repo/video` самого видео нет — только canvas-анимация и
аудио по битам. MP4 делает сервер: `POST /api/video/render` (стрим прогресса
SSE), затем `GET /api/video/file?...&format=landscape&v=<createdAt>` отдаёт
файл (редирект на подписанный URL R2). yt-dlp такую страницу не понимает,
поэтому загрузка идёт здесь, а `fetch()` вызывает её для ссылок gitdiagram.com.

Сеть — через `curl` (есть на хосте, умеет SOCKS5 и SSE без буферизации).
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

log = logging.getLogger("mediafetch.explainer")

BASE = "https://gitdiagram.com"
HOSTS = {"gitdiagram.com", "www.gitdiagram.com"}
PAGE_RE = re.compile(r"^/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/video/?$")
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
RENDER_TIMEOUT = 900
WAIT_RENDERED = 300  # ждём чужой рендер, если сервер ответил 409 «уже делается»


def parse_gitdiagram(url: str) -> tuple[str, str] | None:
    """`(username, repo)` для страницы /user/repo/video, иначе None."""
    parts = urlsplit(url or "")
    if parts.netloc.lower() not in HOSTS:
        return None
    match = PAGE_RE.match(parts.path)
    if not match:
        return None
    return match.group(1), match.group(2)


def is_gitdiagram(url: str) -> bool:
    return parse_gitdiagram(url) is not None


def _proxy_args(cfg) -> list[str]:
    proxy = (getattr(cfg, "proxy", "") or "").strip()
    if not proxy:
        return []
    for prefix in ("socks5h://", "socks5://"):
        if proxy.startswith(prefix):
            return ["--socks5-hostname", proxy[len(prefix):]]
    return ["--proxy", proxy]


def _curl(cfg, args: list[str], timeout: float = 120) -> str:
    cmd = ["curl", "-sS", "--max-time", str(int(timeout)), *_proxy_args(cfg), *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 15)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip()[:300] or f"curl rc={proc.returncode}")
    return proc.stdout


def video_info(cfg, user: str, repo: str) -> dict:
    """Данные видео: createdAt, заголовок, длительность, биты."""
    url = f"{BASE}/api/video?username={quote(user)}&repo={quote(repo)}"
    raw = _curl(cfg, ["--compressed", "-A", UA, "-H", "Accept: application/json", url], 90)
    data = json.loads(raw)
    if not data.get("ok") or not data.get("video"):
        raise RuntimeError(str(data.get("error") or "видео не найдено")[:300])
    return data["video"]


def _payload(video: dict, user: str, repo: str) -> dict:
    return {"username": user, "repo": repo, "format": "landscape",
            "v": video.get("createdAt")}


def _file_url(user: str, repo: str, version: str) -> str:
    return (f"{BASE}/api/video/file?username={quote(user)}&repo={quote(repo)}"
            f"&format=landscape&v={quote(version or '')}")


def _render(cfg, user: str, repo: str, video: dict, jar: str, progress) -> None:
    """POST /api/video/render: SSE до complete; ошибки — RuntimeError."""
    payload = json.dumps(_payload(video, user, repo), ensure_ascii=False)
    cmd = ["curl", "-sS", "-N", "--max-time", str(RENDER_TIMEOUT), *_proxy_args(cfg),
           "-b", jar, "-c", jar, "-A", UA,
           "-H", f"Origin: {BASE}", "-H", f"Referer: {BASE}/{user}/{repo}/video",
           "-H", "Content-Type: application/json", "-H", "Accept: text/event-stream",
           "-X", "POST", "-d", payload, f"{BASE}/api/video/render"]
    log.info("GitDiagram: запускаю рендер %s/%s", user, repo)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            bufsize=1)
    body: list[str] = []
    try:
        for line in proc.stdout:  # type: ignore[union-attr]
            line = line.strip()
            if not line:
                continue
            if not line.startswith("data: "):
                body.append(line)
                continue
            try:
                event = json.loads(line[6:])
            except json.JSONDecodeError:
                continue
            status = event.get("status")
            if status == "rendering":
                fraction = float(event.get("progress") or 0.0)
                if progress is not None:
                    progress(0.05 + 0.8 * fraction, f"GitDiagram собирает видео {fraction:.0%}")
            elif status == "complete":
                return
            elif status == "error":
                raise RuntimeError(str(event.get("error") or "рендер не удался")[:300])
    finally:
        proc.wait(timeout=30)
    # не SSE: сервер ответил JSON-ошибкой (409 «уже делается», 429 лимит и т. п.)
    raw = "".join(body).strip()
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        data = {}
    raise RuntimeError(str(data.get("error") or raw[:300] or "пустой ответ рендера"))


def _save_file(cfg, url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = _curl(cfg, ["-L", "--fail", "-A", UA, "-o", str(dest),
                      "-w", "%{http_code}", url], 600)
    if raw.strip() not in ("200", ""):
        raise RuntimeError(f"файл не скачался (HTTP {raw.strip()})")


def fetch_gitdiagram(url: str, cfg, *, out_dir: Path, want: str = "video",
                     section: tuple[float, float] | None = None,
                     progress=None):
    """Скачать объясняющее видео GitDiagram (landscape MP4) и вернуть Media."""
    from .fetch import Media  # локальный импорт: fetch импортирует этот модуль
    from .ladder import FetchError
    from .probe import probe_media

    parsed = parse_gitdiagram(url)
    if parsed is None:
        raise FetchError("не похоже на страницу видео GitDiagram")
    user, repo = parsed

    def note(fraction: float, text: str) -> None:
        if progress is not None:
            progress(fraction, text)

    note(0.0, "GitDiagram: узнаю видео")
    try:
        video = video_info(cfg, user, repo)
    except Exception as exc:  # noqa: BLE001
        raise FetchError(f"GitDiagram: не удалось получить данные видео: {str(exc)[:200]}") from exc
    version = str(video.get("createdAt") or "")
    plan = video.get("plan") or {}
    timing = video.get("timing") or {}
    title = str(plan.get("title") or f"{user}/{repo}")
    duration = float(timing.get("DURATION") or 0.0)
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", f"{user}-{repo}").strip("-")
    dest = out_dir / f"gitdiagram-{safe}.mp4"

    if not dest.is_file() or dest.stat().st_size < 10000:
        with tempfile.TemporaryDirectory(prefix="gitdiagram-") as tmp:
            jar = str(Path(tmp) / "cookies.txt")
            try:
                _render(cfg, user, repo, video, jar, progress)
            except RuntimeError as exc:
                text = str(exc)
                if "being made" not in text and "Try again" not in text:
                    raise FetchError(f"GitDiagram: {text}") from exc
                # кто-то уже рендерит — ждём, пока файл появится
                log.info("GitDiagram: рендер уже идёт, жду файл")
                note(0.3, "GitDiagram: жду чужой рендер")
                deadline = time.time() + WAIT_RENDERED
                while time.time() < deadline:
                    time.sleep(10)
                    try:
                        _save_file(cfg, _file_url(user, repo, version), dest)
                        break
                    except RuntimeError:
                        continue
                else:
                    raise FetchError("GitDiagram: рендер не дождались, попробуйте позже") from exc
            else:
                note(0.9, "GitDiagram: скачиваю MP4")
                try:
                    _save_file(cfg, _file_url(user, repo, version), dest)
                except Exception as exc:  # noqa: BLE001
                    raise FetchError(f"GitDiagram: файл не скачался: {str(exc)[:200]}") from exc

    passport = probe_media(dest)
    kind = "video"
    offset = 0.0
    result = dest
    if section is not None:
        start, end = section
        cut = dest.with_name(f"{dest.stem}-{int(start)}-{int(end)}.mp4")
        # перекодировка, а не copy: при copy начало прыгает на ключевой кадр
        # назад, и таймкоды клиппера уезжают вместе с ним
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-ss", str(start), "-i", str(dest), "-t", str(max(0.0, end - start)),
                        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                        "-c:a", "aac", "-b:a", "128k", "-avoid_negative_ts", "make_zero",
                        str(cut)],
                       check=True, timeout=1800)
        result, kind, offset = cut, "section", float(start)
    if want == "audio":
        audio = result.with_suffix(".m4a")
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(result),
                        "-vn", "-c:a", "aac", "-b:a", "128k", str(audio)],
                       check=True, timeout=600)
        result, kind = audio, "audio"
    if result != dest:
        passport = probe_media(result)
    part_duration = float(passport.get("duration") or 0.0)
    total_duration = duration or part_duration
    note(1.0, "готово")
    return Media(
        path=result,
        kind=kind,
        title=title,
        video_id=f"{user}/{repo}",
        url=url,
        uploader=user,
        duration=part_duration if kind != "video" else total_duration,
        width=int(passport.get("width") or 0),
        height=int(passport.get("height") or 0),
        offset=offset,
    )
