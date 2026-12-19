"""Уведомление о проблеме с cookies в Telegram — с троттлингом и инструкцией.

Токен берётся из существующего файла бота (sendMessage не конфликтует с
getUpdates его процесса); прокси — netgate (SOCKS5), если он задан.
"""

from __future__ import annotations

import json
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

from .config import Config

INSTRUCTION = (
    "Как обновить: в Chrome (где вход в YouTube) расширение «Get cookies.txt LOCALLY» экспортирует "
    "cookies, сохрани файл как youtube_cookies.txt в /media/sf_Shared-folder — "
    "таймер подхватит сам. "
    "Или: mediafetch cookies import <файл>."
)


def _opener(proxy: str):
    if not proxy:
        return urllib.request.build_opener()
    from urllib.parse import urlsplit

    import socks
    from sockshandler import SocksiPyHandler

    parts = urlsplit(proxy)
    kind = socks.SOCKS5 if parts.scheme.lower().startswith("socks") else socks.SOCKS4
    handler = SocksiPyHandler(
        kind, parts.hostname or "127.0.0.1", int(parts.port or 1080), rdns=True
    )
    return urllib.request.build_opener(handler)


def send_telegram(
    cfg: Config, text: str, opener_factory: Callable[[str], object] | None = None
) -> bool:
    token_path = Path(cfg.notify_token_file).expanduser()
    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    if not token:
        return False
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps(
        {"chat_id": cfg.notify_chat_id, "text": text, "disable_web_page_preview": True}
    ).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    try:
        opener = (opener_factory or _opener)(cfg.proxy)
        with opener.open(req, timeout=20) as resp:
            return resp.status == 200
    except Exception:  # noqa: BLE001 - уведомление не должно ронять таймер
        return False


def _load_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def notify_problem(
    cfg: Config,
    problem: str,
    now_iso: str,
    send: Callable[[Config, str], bool] | None = None,
    now: float | None = None,
) -> bool:
    """Отправить уведомление, если такую же проблему не слали только что."""
    if not cfg.notify_enabled:
        return False
    now = time.time() if now is None else now
    state = _load_state(cfg.notify_state)
    last_at = float(state.get("at") or 0)
    if state.get("problem") == problem and now - last_at < cfg.notify_repeat_hours * 3600:
        return False
    text = f"🍪 mediafetch: {problem}.\n\n{INSTRUCTION}"
    if not (send or send_telegram)(cfg, text):
        return False
    try:
        tmp = cfg.notify_state.with_name(cfg.notify_state.name + ".tmp")
        tmp.write_text(
            json.dumps({"at": now, "problem": problem, "sent_at": now_iso}, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(cfg.notify_state)
    except OSError:
        pass
    return True
