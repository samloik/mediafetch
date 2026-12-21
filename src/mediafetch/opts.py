"""Базовые опции yt-dlp: прокси netgate, cookies mediafetch, JS-решатель, повторы."""

from __future__ import annotations

from pathlib import Path

from .config import Config

DEFAULT_VIDEO_HEIGHT = 720


def base_opts(
    cfg: Config,
    *,
    format: str | None = None,
    height: int = DEFAULT_VIDEO_HEIGHT,
    progress=None,
    skip_download: bool = False,
) -> dict:
    opts: dict = {
        "format": format or f"bv*[height<={height}]+ba/b[height<={height}]/b",
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "merge_output_format": "mp4",
        "restrictfilenames": True,
        # n/sig-задачу YouTube решает JS-решатель yt-dlp; встроенный устаревает вместе
        # с плеером, поэтому свежий тянется с GitHub и кэшируется.
        "remote_components": ["ejs:github"],
        "retries": 2,
        "fragment_retries": 2,
        "extractor_retries": 0,
        "socket_timeout": 20,
    }
    if cfg.proxy:
        opts["proxy"] = cfg.proxy
    cookies = Path(cfg.cookies_file)
    if cookies.is_file():
        opts["cookiefile"] = str(cookies)
    if skip_download:
        opts["skip_download"] = True
    if progress is not None:
        opts["progress_hooks"] = [_progress_hook(progress)]
    return opts


def _progress_hook(progress):
    def hook(status: dict) -> None:
        state = status.get("status")
        if state == "downloading":
            done = float(status.get("downloaded_bytes") or 0)
            total = float(
                status.get("total_bytes") or status.get("total_bytes_estimate") or 0
            )
            fraction = done / total if total else None
            detail = f"скачиваю {done / 1048576:.1f} МБ"
            if total:
                detail += f" из {total / 1048576:.1f} МБ"
            progress(fraction, detail)
        elif state == "finished":
            progress(1.0, "скачивание завершено")
    return hook


def ytdlp_extract(url: str, opts: dict, download: bool = True) -> dict:
    """Один вызов yt-dlp. import внутри — тесты подменяют yt_dlp.YoutubeDL."""
    import yt_dlp

    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=download) or {}
