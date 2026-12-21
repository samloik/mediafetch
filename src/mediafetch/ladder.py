"""Лестница клиентов YouTube и классификация отказов.

Перенесено из video-clipper / video-transcriber (замеры 12–16.12.2026 на этой сети):
сначала анонимные клиенты (visionos и др.), cookies — только после бот-чека; у каждого
клиента две формы: заказанный формат, затем «лучший доступный» (mweb отдаёт только 360p).
"""

from __future__ import annotations

import logging

log = logging.getLogger("mediafetch")

YT_CLIENTS: tuple[str, ...] = ("visionos", "web_embedded", "tv_samsung", "mweb", "android_vr")
# Секционная загрузка режет один прогрессивный файл: адаптивные клиенты (visionos)
# тут бесполезны, у них нет itag 18. android_vr последним — CDN может дать 403.
SECTION_CLIENTS: tuple[str, ...] = ("mweb", "web_embedded", "android_vr")
# Прямая ссылка на поток: mweb отдаёт прогрессив, android_vr запасной.
STREAM_CLIENTS: tuple[str, ...] = ("mweb", "android_vr")

BOT_CHECK_SIGNS = (
    "sign in to confirm",
    "confirm you're not a bot",
    "confirm you\u2019re not a bot",
    "not a bot",
    "this helps protect our community",
    "page needs to be reloaded",
)
TERMINAL_SIGNS = (
    "video unavailable",
    "private video",
    "this video is unavailable",
    "removed by the uploader",
    "members-only",
    "incomplete youtube id",
    "does not exist",
)


# Обрывы на середине файла — не повод начинать заново: yt-dlp продолжит с .part
TRANSIENT_HINTS = (
    "http error 403", "http error 5", "forbidden", "connection reset", "connection aborted",
    "timed out", "incompleteread", "temporary failure", "ssl",
)


class FetchError(RuntimeError):
    """Загрузка не удалась (с человеческим объяснением)."""


class Refused(FetchError):
    """Все клиенты отказали; reasons — [(клиент, причина)], last — последняя ошибка."""

    def __init__(self, reasons: list[tuple[str, str]], last: BaseException):
        self.reasons = list(reasons)
        self.last = last
        super().__init__(describe_refusal(self.reasons, last))


def is_youtube(url: str) -> bool:
    return "youtube.com" in url or "youtu.be" in url


def is_bot_check(value: BaseException | str) -> bool:
    text = (value if isinstance(value, str) else str(value)).lower()
    return any(sign in text for sign in BOT_CHECK_SIGNS)


def is_format_error(exc: BaseException | str) -> bool:
    return "requested format is not available" in str(exc).lower()


def is_terminal(exc: BaseException | str) -> bool:
    low = str(exc).lower()
    return any(mark in low for mark in TERMINAL_SIGNS)


def is_transient(exc: BaseException | str) -> bool:
    low = str(exc).lower()
    return any(hint in low for hint in TRANSIENT_HINTS)


def is_refusal(exc: BaseException) -> bool:
    """Отказ выдачи (403/CDN/таймаут/обрыв) — повод перейти к следующему клиенту."""
    low = str(exc).lower()
    markers = (
        "ffmpeg exited", "403", "forbidden", "timed out", "unable to download",
        "connection", "ssl", "requested format", "http error 5", "incompleteread",
    )
    return any(m in low for m in markers)


def short_reason(exc: BaseException | str) -> str:
    low = str(exc).lower()
    if is_bot_check(low):
        return "бот-чек"
    if is_format_error(low):
        return "формат недоступен"
    if "403" in low or "forbidden" in low:
        return "403 на CDN"
    if "timed out" in low or "timeout" in low:
        return "таймаут"
    if "ffmpeg exited" in low:
        return "CDN не отдал файл"
    return str(exc).strip().splitlines()[-1][:80] if str(exc).strip() else "отказ"


def friendly(text: str) -> str | None:
    """Человеческое объяснение отказа или None, если переводить нечего."""
    low = (text or "").lower()
    if "sign in to confirm" in low or ("confirm you" in low and "bot" in low) or "not a bot" in low:
        return (
            "YouTube просит подтвердить, что вы не бот. Пробовал анонимно и с cookies — "
            "подождите 10–15 минут и повторите: обычно это ограничение сети или сессии, "
            "а не сбой ссылки."
        )
    if "incomplete youtube id" in low:
        return "ссылка обрезана: скопируйте адрес целиком."
    if is_terminal(low):
        return "видео недоступно: приватное, удалённое или ссылка неверна."
    return None


def describe_refusal(reasons: list[tuple[str, str]], last: BaseException) -> str:
    text = str(last)
    if reasons and any(reason == "бот-чек" for _, reason in reasons) or is_bot_check(text):
        return friendly(text) or "YouTube отвечает бот-чеком — подождите 10–15 минут."
    if is_terminal(text):
        return friendly(text) or "видео недоступно."
    if is_format_error(text):
        return f"yt-dlp не смог скачать: {text[:300]}"
    if reasons:
        detail = "; ".join(
            f"{client or 'по умолчанию'} — {reason}" for client, reason in reasons[:6]
        )
        return f"yt-dlp не смог скачать: {detail}"
    return f"yt-dlp не смог скачать: {text[:300]}"


def supported_clients() -> tuple[str, ...]:
    """Живые клиенты из YT_CLIENTS: yt-dlp переименовывает их между версиями."""
    try:
        from yt_dlp.extractor.youtube._base import INNERTUBE_CLIENTS
    except Exception:  # noqa: BLE001 - приватный модуль, раскладка может смениться
        return YT_CLIENTS
    alive = tuple(client for client in YT_CLIENTS if client in INNERTUBE_CLIENTS)
    dropped = [client for client in YT_CLIENTS if client not in INNERTUBE_CLIENTS]
    if dropped:
        log.warning("Клиенты yt-dlp больше не поддерживаются: %s", ", ".join(dropped))
    return alive or YT_CLIENTS


def _without_cookies(opts: dict) -> dict:
    variant = dict(opts)
    variant.pop("cookiefile", None)
    return variant


def client_plan(url: str, opts: dict, clients: tuple[str, ...] | None = None) -> list[dict]:
    """План попыток: анонимные клиенты по очереди, затем та же лестница с cookies.

    У каждого клиента две формы: заказанный формат, затем лучший доступный.
    `clients` — подменить лестницу (например, SECTION_CLIENTS для участков).
    """
    ladders: list[tuple[dict, str]] = []
    if is_youtube(url) and opts.get("cookiefile"):
        ladders.append((_without_cookies(opts), "без cookies"))
        ladders.append((opts, "с cookies"))
    else:
        ladders.append((opts, ""))
    step_clients = tuple(clients) if clients else (
        supported_clients() if is_youtube(url) else ()
    )
    plan: list[dict] = []
    for ladder, ladder_label in ladders:
        variants: list[tuple[dict, str]] = []
        if is_youtube(url):
            for client in step_clients:
                for fmt in (ladder.get("format"), None):
                    variant = dict(ladder)
                    if fmt is None:
                        variant.pop("format", None)
                    args = dict(variant.get("extractor_args") or {})
                    args["youtube"] = {"player_client": [client]}
                    variant["extractor_args"] = args
                    if all(variant != seen for seen, _ in variants):
                        variants.append((variant, client))
        else:
            variants.append((ladder, ""))
        for variant, client in variants:
            name = client or "по умолчанию"
            plan.append(
                {
                    "opts": variant,
                    "client": client,
                    "ladder": ladder_label,
                    "label": f"{name} ({ladder_label})" if ladder_label else name,
                }
            )
    return plan


def add_reason(reasons: list[tuple[str, str]], client: str, reason: str) -> None:
    """Не повторять одну причину для того же клиента дважды подряд."""
    entry = (client or "по умолчанию", reason)
    if not reasons or reasons[-1] != entry:
        reasons.append(entry)
