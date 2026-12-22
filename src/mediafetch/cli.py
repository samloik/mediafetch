"""CLI mediafetch: cookies (check/refresh/import/tick) и качество по проектам."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from . import cookies as cookies_mod
from . import fetch as fetch_mod
from . import quality as quality_mod
from . import timer as timer_mod
from .config import Config, Projects, load_config


def _err(text: str) -> None:
    print(text, file=sys.stderr, flush=True)


def _stats_text(stats: dict) -> str:
    if not stats:
        return "cookies: нет данных"
    lines = [
        f"cookies: всего {stats['total']} · youtube {stats['youtube']} · живых {stats['alive']} · "
        f"истекших {stats['expired']}",
        "вход: " + ("есть" if stats["login_present"] else
                    "НЕТ (не хватает " + ", ".join(stats["missing_login"]) + ")"),
    ]
    near = stats.get("nearest")
    if near:
        lines.append(f"ближайший срок: {near}")
    return "\n".join(lines)


def cmd_init(cfg: Config, args: argparse.Namespace) -> int:
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    if not cfg.config_file.exists():
        cfg.save()
    if not cfg.quality_file.exists():
        quality_mod.save_quality(cfg, quality_mod.load_quality(cfg))
    print(f"каталог состояния: {cfg.state_dir}")
    print(f"  cookies:  {cfg.cookies_file}")
    print(f"  качество: {cfg.quality_file}")
    print(f"  конфиг:   {cfg.config_file}")
    return 0


def cmd_cookies_check(cfg: Config, args: argparse.Namespace) -> int:
    jar = cookies_mod.CookieJar(cfg.cookies_file)
    if not jar.exists():
        print(f"файла cookies нет: {cfg.cookies_file}")
        return 1
    print(_stats_text(cookies_mod.cookie_stats(jar.read())))
    return 0


def cmd_cookies_refresh(cfg: Config, args: argparse.Namespace) -> int:
    result = cookies_mod.refresh(cfg)
    probe = result.get("probe") or {}
    stats = result.get("stats")
    if result.get("error"):
        _err(result["error"])
        return 1
    print(f"проверка: {'ok' if probe.get('ok') else 'ОШИБКА'} · {probe.get('seconds')} с"
          + (f" · {probe.get('title')}" if probe.get("title") else ""))
    if not probe.get("ok"):
        print(f"  причина: {str(probe.get('error') or '')[:200]}")
    print(f"обновлено записей: {result.get('changed', 0)}")
    print(_stats_text(stats or {}))
    return 0 if result.get("ok") else 1


def cmd_cookies_import(cfg: Config, args: argparse.Namespace) -> int:
    try:
        result = cookies_mod.import_file(cfg, args.file)
    except (OSError, ValueError) as exc:
        _err(f"импорт не удался: {exc}")
        return 1
    print(f"импортировано: {result['imported']} записей, youtube: {result['youtube']}")
    print(_stats_text(result["stats"]))
    return 0


def cmd_cookies_path(cfg: Config, args: argparse.Namespace) -> int:
    print(cfg.cookies_file)
    return 0


def cmd_cookies_status(cfg: Config, args: argparse.Namespace) -> int:
    status = cookies_mod.load_status(cfg)
    if not status:
        print("статуса ещё нет — запусти mediafetch cookies tick")
        return 1
    print(f"проверка: {status.get('at')} · {'ok' if status.get('ok') else 'проблема'}")
    if status.get("problem"):
        print(f"проблема: {status['problem']}")
    print(f"обновлено записей: {status.get('changed', 0)}")
    probe = status.get("probe") or {}
    if probe:
        print(f"запрос: {'ok' if probe.get('ok') else 'ошибка'} · {probe.get('seconds')} с")
    print(_stats_text(status.get("stats") or {}))
    if status.get("picked"):
        picked = status["picked"]
        print(f"подхвачен экспорт: {picked.get('source')} ({picked.get('imported') or 0} записей)")
    return 0 if status.get("ok") else 1


def cmd_cookies_tick(cfg: Config, args: argparse.Namespace) -> int:
    entry = cookies_mod.tick(cfg)
    print(f"cookies tick: {entry.get('at')} · {'ok' if entry.get('ok') else 'проблема'}")
    if entry.get("problem"):
        print(f"  проблема: {entry['problem']}")
    probe = entry.get("probe") or {}
    if probe.get("attempts", 1) > 1:
        print(f"  проба сошлась с {probe['attempts']}-й попытки")
    if entry.get("notified"):
        print("  уведомление отправлено в Telegram")
    if entry.get("picked"):
        print(f"  подхвачен экспорт: {entry['picked'].get('source')}")
    print(f"  обновлено записей: {entry.get('changed', 0)}")
    print("  " + _stats_text(entry.get("stats") or {}).replace("\n", "\n  "))
    # Для systemd-таймера «проблема» — не сбой юнита: статус и уведомление уже есть.
    return 1 if (args.strict and not entry.get("ok")) else 0


def cmd_quality_list(cfg: Config, args: argparse.Namespace) -> int:
    targets = Projects().targets
    for name, profile in quality_mod.load_quality(cfg).items():
        where = targets.get(name, ("", ()))[0] or "—"
        print(f"{name:28s} {json_dump(profile)}  → {where}")
    return 0


def json_dump(profile: dict) -> str:
    parts = [f"video={profile.get('video', 0)}"]
    if "section" in profile:
        parts.append(f"section={profile.get('section')}")
    if profile.get("audio"):
        parts.append("audio=да")
    return " ".join(parts)


def cmd_quality_get(cfg: Config, args: argparse.Namespace) -> int:
    profiles = quality_mod.load_quality(cfg)
    if args.project not in profiles:
        _err(f"проекта {args.project} нет в профилях")
        return 1
    profile = profiles[args.project]
    print(json_dump(profile))
    print(f"format: {quality_mod.format_selector(profile)}")
    return 0


def cmd_quality_set(cfg: Config, args: argparse.Namespace) -> int:
    values: dict[str, str] = {}
    for item in args.values:
        if "=" not in item:
            _err(f"ожидалось ключ=значение, получено {item}")
            return 1
        key, raw = item.split("=", 1)
        values[key.strip()] = raw.strip()
    if not values:
        _err("нужно хотя бы одно значение: video=1080, section=360, audio=true")
        return 1
    try:
        profile = quality_mod.set_profile(cfg, args.project, values)
    except ValueError as exc:
        _err(str(exc))
        return 1
    print(f"{args.project}: {json_dump(profile)}")
    if args.no_apply:
        return 0
    report = quality_mod.apply_profile(cfg, args.project)
    print(f"  конфиг проекта: {report.get('message')}"
          + (f" ({report.get('file')})" if report.get("changed") else ""))
    return 0


def cmd_quality_apply(cfg: Config, args: argparse.Namespace) -> int:
    reports = (
        [quality_mod.apply_profile(cfg, args.project)] if args.project
        else quality_mod.apply_all(cfg)
    )
    for report in reports:
        mark = "изменено" if report.get("changed") else "без изменений"
        print(f"{report['project']:28s} {mark}: {report.get('message')}")
    return 0


def cmd_install_timer(cfg: Config, args: argparse.Namespace) -> int:
    ok, detail = timer_mod.install_timer(hours=args.hours)
    if not ok:
        _err(detail)
        return 1
    print(f"таймер установлен: {detail}")
    print(f"  mediafetch-cookies.timer → mediafetch cookies tick каждые {args.hours:g} ч")
    return 0


def cmd_fetch(cfg: Config, args: argparse.Namespace) -> int:
    quality = {"video": args.quality, "audio": False} if args.quality else None
    try:
        media = fetch_mod.fetch(
            args.url, want=args.want, project=args.project, quality=quality,
            start=args.start, end=args.end, out_dir=args.out, cfg=cfg,
        )
    except fetch_mod.FetchError as exc:
        _err(f"загрузка не удалась: {exc}")
        return 1
    size = media.path.stat().st_size / 1048576
    print(f"файл: {media.path}")
    print(f"вид: {media.kind} · {media.duration:.1f} с · {size:.1f} МБ"
          + (f" · {media.width}x{media.height}" if media.height else ""))
    if media.offset:
        print(f"начало в исходнике: {media.offset:.2f} с")
    if media.title:
        print(f"название: {media.title}")
    return 0


def cmd_metadata(cfg: Config, args: argparse.Namespace) -> int:
    meta = fetch_mod.metadata(args.url, cfg)
    if not meta:
        _err("метаданные недоступны (бот-чек, приватное видео или сеть)")
        return 1
    print(f"название: {meta.get('title')}")
    print(f"длительность: {float(meta.get('duration') or 0):.1f} с")
    print(f"id: {meta.get('id')}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mediafetch", description=__doc__)
    parser.add_argument(
        "--state-dir", default=None, help="каталог состояния (умолчание ~/.config/mediafetch)"
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init").set_defaults(func=cmd_init)

    cookies_p = sub.add_parser("cookies", help="cookies YouTube: проверка, обновление, импорт")
    cookies_sub = cookies_p.add_subparsers(dest="cookies_command", required=True)
    cookies_sub.add_parser("check").set_defaults(func=cmd_cookies_check)
    cookies_sub.add_parser("refresh").set_defaults(func=cmd_cookies_refresh)
    cookies_sub.add_parser("status").set_defaults(func=cmd_cookies_status)
    tick_p = cookies_sub.add_parser("tick")
    tick_p.add_argument("--strict", action="store_true", help="код 1, если есть проблема")
    tick_p.set_defaults(func=cmd_cookies_tick)
    cookies_sub.add_parser("path").set_defaults(func=cmd_cookies_path)
    imp = cookies_sub.add_parser("import")
    imp.add_argument("file")
    imp.set_defaults(func=cmd_cookies_import)

    quality_p = sub.add_parser("quality", help="качество видео по проектам")
    quality_sub = quality_p.add_subparsers(dest="quality_command", required=True)
    quality_sub.add_parser("list").set_defaults(func=cmd_quality_list)
    qg = quality_sub.add_parser("get")
    qg.add_argument("project")
    qg.set_defaults(func=cmd_quality_get)
    qs = quality_sub.add_parser("set")
    qs.add_argument("project")
    qs.add_argument("values", nargs="+", help="video=1080 section=360 audio=true")
    qs.add_argument("--no-apply", action="store_true", help="не трогать конфиг проекта")
    qs.set_defaults(func=cmd_quality_set)
    qa = quality_sub.add_parser("apply")
    qa.add_argument("project", nargs="?")
    qa.set_defaults(func=cmd_quality_apply)

    fetch_p = sub.add_parser("fetch", help="скачать медиа по ссылке (аудио, видео, участок)")
    fetch_p.add_argument("url")
    fetch_p.add_argument("--want", choices=("video", "audio"), default="video")
    fetch_p.add_argument("--project", default=None, help="чьё качество взять (quality.json)")
    fetch_p.add_argument(
        "--quality", type=int, default=None, help="высота видео, перекрывает профиль"
    )
    fetch_p.add_argument("--start", type=float, default=None)
    fetch_p.add_argument("--end", type=float, default=None)
    fetch_p.add_argument("--out", default=None)
    fetch_p.set_defaults(func=cmd_fetch)

    meta_p = sub.add_parser("metadata", help="метаданные ролика без скачивания")
    meta_p.add_argument("url")
    meta_p.set_defaults(func=cmd_metadata)

    timer_p = sub.add_parser("install-timer", help="user-таймер обновления cookies")
    timer_p.add_argument("--hours", type=float, default=6.0)
    timer_p.set_defaults(func=cmd_install_timer)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.state_dir)
    return int(args.func(cfg, args))


if __name__ == "__main__":
    raise SystemExit(main())
