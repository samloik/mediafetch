"""Cookies: разбор Netscape-файла, слияние, статистика, refresh/import/tick."""

from __future__ import annotations

import json
import time

import pytest

from mediafetch import cookies as C
from mediafetch.config import Config

SAMPLE = (
    "# Netscape HTTP Cookie File\n"
    "# comment\n"
    ".youtube.com\tTRUE\t/\tTRUE\t1900000000\t__Secure-3PSID\tpsid1\n"
    ".youtube.com\tTRUE\t/\tTRUE\t0\tYSC\ty1\n"
    "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1900000000\tLOGIN_INFO\tli1\n"
    ".example.com\tTRUE\t/\tTRUE\t1900000000\tsid\ts1\n"
    "bad line\n"
)


def make_cfg(tmp_path) -> Config:
    cfg = Config(state_dir=tmp_path / "state")
    cfg.state_dir.mkdir(parents=True)
    return cfg


def write_jar(cfg: Config, text: str = SAMPLE) -> None:
    cfg.cookies_file.write_text(text, encoding="utf-8")


def test_parse_netscape_keeps_httponly_and_skips_comments():
    cookies = C.parse_netscape(SAMPLE)
    assert len(cookies) == 4
    login = next(c for c in cookies if c.name == "LOGIN_INFO")
    assert login.http_only is True and login.domain == ".youtube.com"
    assert login.expires == 1900000000
    assert next(c for c in cookies if c.name == "YSC").expires == 0
    text = C.format_netscape(cookies)
    again = C.parse_netscape(text)
    assert [(c.domain, c.name, c.http_only, c.value) for c in again] == \
        [(c.domain, c.name, c.http_only, c.value) for c in cookies]


def test_merge_prefers_newer_and_keeps_alive_old():
    now = time.time()
    old = [
        C.Cookie(".youtube.com", "/", "A", "old", expires=int(now) + 100),
        C.Cookie(".youtube.com", "/", "B", "keepme", expires=int(now) + 500),
        C.Cookie(".youtube.com", "/", "C", "dead", expires=1),
    ]
    new = [
        C.Cookie(".youtube.com", "/", "A", "new", expires=int(now) + 900),
        C.Cookie(".youtube.com", "/", "B", "", expires=0),
        C.Cookie(".youtube.com", "/", "C", "revived", expires=int(now) + 900),
        C.Cookie(".youtube.com", "/", "D", "brand", expires=int(now) + 900),
    ]
    merged, changed = C.merge(old, new)
    by_name = {c.name: c for c in merged}
    assert by_name["A"].value == "new"
    assert by_name["B"].value == "keepme"  # пустое новое не затирает живое
    assert by_name["C"].value == "revived"
    assert by_name["D"].value == "brand"
    assert changed == 3


def test_cookie_stats_login_and_expiry():
    cookies = C.parse_netscape(SAMPLE)
    stats = C.cookie_stats(cookies, now=1800000000)
    assert stats["youtube"] == 3 and stats["total"] == 4
    assert stats["alive"] == 3
    assert stats["login_present"] is False
    assert "SAPISID" in stats["missing_login"]
    full = cookies + [C.Cookie(".youtube.com", "/", "SAPISID", "s", expires=1900000000)]
    assert C.cookie_stats(full, now=1800000000)["login_present"] is True


def test_jar_write_is_private_and_readable(tmp_path):
    cfg = make_cfg(tmp_path)
    jar = C.CookieJar(cfg.cookies_file)
    assert jar.exists() is False
    with jar.lock():
        jar.write(C.parse_netscape(SAMPLE))
    assert jar.exists() is True
    assert cfg.cookies_file.stat().st_mode & 0o777 == 0o600
    assert len(jar.read()) == 4


def test_refresh_merges_tokens_written_by_probe(tmp_path):
    cfg = make_cfg(tmp_path)
    write_jar(cfg)
    seen = {}

    def fake_probe(url, cookiefile, proxy, timeout=20.0):
        seen["cookie"] = cookiefile
        text = open(cookiefile, encoding="utf-8").read()
        text += ".youtube.com\tTRUE\t/\tTRUE\t1950000000\tNEWTOKEN\tn1\n"
        open(cookiefile, "w", encoding="utf-8").write(text)
        return {"title": "Пробный ролик"}

    result = C.refresh(cfg, probe_func=fake_probe)
    assert result["ok"] is True and result["changed"] == 1
    assert result["probe"]["title"] == "Пробный ролик"
    assert any(c.name == "NEWTOKEN" for c in C.CookieJar(cfg.cookies_file).read())
    assert seen["cookie"] != str(cfg.cookies_file)  # работали на копии


def test_refresh_reports_bot_check(tmp_path):
    cfg = make_cfg(tmp_path)
    write_jar(cfg)

    def fake_probe(*args, **kwargs):
        raise RuntimeError("ERROR: Sign in to confirm you’re not a bot")

    result = C.refresh(cfg, probe_func=fake_probe)
    assert result["ok"] is False and result["probe"]["bot_check"] is True
    assert "бот-чеком" in C.problem_of(None, result)


def test_refresh_without_file(tmp_path):
    cfg = make_cfg(tmp_path)
    result = C.refresh(cfg)
    assert result["ok"] is False and "нет файла" in result["error"]


def test_import_file_validates_and_backs_up(tmp_path):
    cfg = make_cfg(tmp_path)
    write_jar(cfg)
    fresh = tmp_path / "fresh.txt"
    fresh.write_text(SAMPLE, encoding="utf-8")
    result = C.import_file(cfg, fresh)
    assert result["imported"] == 4 and result["youtube"] == 3
    assert cfg.cookies_backup.is_file()
    bad = tmp_path / "bad.txt"
    bad.write_text("# no cookies\n", encoding="utf-8")
    with pytest.raises(ValueError, match="youtube.com"):
        C.import_file(cfg, bad)


def test_pickup_shared_takes_only_newer_file(tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.shared_dir = str(tmp_path / "shared")
    shared_dir = tmp_path / "shared"
    shared_dir.mkdir()
    shared = shared_dir / C.SHARED_COOKIE_NAME
    shared.write_text(SAMPLE, encoding="utf-8")
    write_jar(cfg)
    # экспорт старше рабочих cookies — не берём
    old = time.time() - 100
    import os

    os.utime(shared, (old, old))
    assert C.pickup_shared(cfg) is None
    # свежий — берём и запоминаем (повторно уже не берём, пока файл не обновят)
    newer = time.time() + 5
    os.utime(shared, (newer, newer))
    picked = C.pickup_shared(cfg)
    assert picked and picked["imported"] == 4
    assert C.pickup_shared(cfg) is None


def test_pickup_shared_reports_broken_export(tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.shared_dir = str(tmp_path / "shared")
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / C.SHARED_COOKIE_NAME).write_text("мусор", encoding="utf-8")
    picked = C.pickup_shared(cfg)
    assert picked and "youtube.com" in picked["error"]


def test_problem_of_variants():
    ok_stats = {"login_present": True, "missing_login": []}
    assert C.problem_of(None, {"probe": {"ok": True}, "stats": ok_stats}) is None
    no_login = {"login_present": False, "missing_login": ["LOGIN_INFO", "SAPISID"]}
    problem = C.problem_of(None, {"probe": {"ok": True}, "stats": no_login})
    assert "без входа" in problem and "LOGIN_INFO" in problem
    net = C.problem_of(None, {"probe": {"ok": False, "bot_check": False, "error": "таймаут"},
                              "stats": ok_stats})
    assert "проверка не прошла" in net
    broken = C.problem_of({"error": "нет youtube"}, {"stats": ok_stats, "probe": {"ok": True}})
    assert "не принят" in broken


def test_tick_saves_status_and_notifies(tmp_path):
    cfg = make_cfg(tmp_path)
    write_jar(cfg)
    sent: list[str] = []

    def fake_probe(*args, **kwargs):
        return {"title": "ok"}

    entry = C.tick(cfg, probe_func=fake_probe,
                   notify_func=lambda _cfg, problem, _now: sent.append(problem) or True)
    saved = json.loads(cfg.status_file.read_text(encoding="utf-8"))
    assert saved["ok"] == entry["ok"]
    # в SAMPLE нет SAPISID → проблема «без входа», уведомление отправлено
    assert entry["ok"] is False and "без входа" in entry["problem"]
    assert sent and "без входа" in sent[0]
    assert saved["stats"]["youtube"] == 3


def test_probe_retry_waits_out_a_bot_check_wave(tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.probe_retry_pause = 0.0
    write_jar(cfg)
    calls: list[int] = []

    def fake_probe(url, cookiefile, proxy, timeout=20.0):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("Sign in to confirm you're not a bot")
        return {"title": "ok"}

    result = C.refresh(cfg, probe_func=fake_probe)
    assert result["ok"] is True
    assert result["probe"]["attempts"] == 2 and len(calls) == 2


def test_probe_retry_gives_up_after_configured_attempts(tmp_path):
    cfg = make_cfg(tmp_path)
    cfg.probe_retry_pause = 0.0
    write_jar(cfg)
    calls: list[int] = []

    def fake_probe(url, cookiefile, proxy, timeout=20.0):
        calls.append(1)
        raise RuntimeError("Sign in to confirm you're not a bot")

    result = C.refresh(cfg, probe_func=fake_probe)
    assert result["ok"] is False
    assert result["probe"]["bot_check"] is True
    assert result["probe"]["attempts"] == cfg.probe_attempts == 3
    assert len(calls) == 3
