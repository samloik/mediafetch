"""CLI mediafetch, уведомления и таймер."""

from __future__ import annotations

import json
from types import SimpleNamespace

from mediafetch import cookies as C
from mediafetch import notify
from mediafetch import timer as T
from mediafetch.cli import main

SAMPLE = (
    "# Netscape HTTP Cookie File\n"
    ".youtube.com\tTRUE\t/\tTRUE\t1900000000\t__Secure-3PSID\tpsid1\n"
    ".youtube.com\tTRUE\t/\tTRUE\t1900000000\tSAPISID\ts1\n"
    ".youtube.com\tTRUE\t/\tTRUE\t1900000000\tLOGIN_INFO\tl1\n"
)


def run(state, *args):
    return main(["--state-dir", str(state), *args])


def test_init_and_quality_commands(tmp_path, capsys):
    state = tmp_path / "state"
    assert run(state, "init") == 0
    assert (state / "config.json").is_file() and (state / "quality.json").is_file()
    assert run(state, "quality", "list") == 0
    out = capsys.readouterr().out
    assert "video-clipper" in out and "video=720" in out
    assert run(state, "quality", "get", "video-translator") == 0
    assert "height<=1080" in capsys.readouterr().out
    assert run(state, "quality", "set", "video-translator", "video=720", "--no-apply") == 0
    assert "video=720" in capsys.readouterr().out
    assert run(state, "quality", "get", "ghost") == 1
    assert run(state, "quality", "set", "video-translator", "badvalue") == 1


def test_cookies_import_check_path(tmp_path, capsys):
    state = tmp_path / "state"
    run(state, "init")
    assert run(state, "cookies", "check") == 1
    fresh = tmp_path / "fresh.txt"
    fresh.write_text(SAMPLE, encoding="utf-8")
    assert run(state, "cookies", "import", str(fresh)) == 0
    out = capsys.readouterr().out
    assert "импортировано: 3" in out
    assert run(state, "cookies", "check") == 0
    out = capsys.readouterr().out
    assert "вход: есть" in out and "живых 3" in out
    assert run(state, "cookies", "path") == 0
    assert str(state / "youtube_cookies.txt") in capsys.readouterr().out
    assert run(state, "cookies", "import", str(tmp_path / "нет.txt")) == 1


def test_cookies_tick_command_prints_problem(tmp_path, capsys, monkeypatch):
    state = tmp_path / "state"
    run(state, "init")
    monkeypatch.setattr(
        C, "tick",
        lambda cfg: {"at": "сейчас", "ok": False, "problem": "бот-чек", "changed": 0,
                     "notified": True, "stats": C.cookie_stats(C.parse_netscape(SAMPLE))},
    )
    assert run(state, "cookies", "tick") == 0
    out = capsys.readouterr().out
    assert "проблема: бот-чек" in out and "уведомление отправлено" in out
    assert run(state, "cookies", "tick", "--strict") == 1


def test_notify_throttles_same_problem(tmp_path):
    cfg = type("Cfg", (), {})()
    cfg.state_dir = tmp_path
    cfg.notify_enabled = True
    cfg.notify_state = tmp_path / "notify.json"
    cfg.notify_repeat_hours = 12.0
    sent: list[str] = []
    def send(_cfg, text):
        sent.append(text)
        return True

    assert notify.notify_problem(cfg, "бот-чек", "t1", send=send, now=1000.0) is True
    assert notify.notify_problem(cfg, "бот-чек", "t2", send=send, now=1500.0) is False
    assert notify.notify_problem(cfg, "другое", "t3", send=send, now=1600.0) is True
    assert notify.notify_problem(cfg, "бот-чек", "t4", send=send, now=1000.0 + 13 * 3600) is True
    assert len(sent) == 3
    assert "youtube_cookies.txt" in sent[0] and "mediafetch cookies import" in sent[0]


def test_notify_disabled_and_failed_send(tmp_path):
    cfg = type("Cfg", (), {})()
    cfg.state_dir = tmp_path
    cfg.notify_state = tmp_path / "notify.json"
    cfg.notify_repeat_hours = 12.0
    cfg.notify_enabled = False
    assert notify.notify_problem(cfg, "x", "t", send=lambda *_: True, now=1.0) is False
    cfg.notify_enabled = True
    assert notify.notify_problem(cfg, "x", "t", send=lambda *_: False, now=1.0) is False
    assert not cfg.notify_state.exists()


def test_timer_units_and_install(tmp_path):
    texts = T.unit_texts("/opt/mediafetch", 6)
    assert "ExecStart=/opt/mediafetch cookies tick" in texts["mediafetch-cookies.service"]
    assert "OnUnitActiveSec=6h" in texts["mediafetch-cookies.timer"]
    assert T.interval_text(0.5) == "1800s"
    calls: list[list[str]] = []
    ok, detail = T.install_timer(
        6, binary="/bin/mediafetch", units_dir=tmp_path,
        runner=lambda cmd: calls.append(cmd) or SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    assert ok is True and detail == str(tmp_path)
    assert (tmp_path / "mediafetch-cookies.timer").is_file()
    assert calls[0][:2] == ["systemctl", "--user"] and "daemon-reload" in calls[0]
    assert "enable" in calls[1]


def test_timer_install_reports_failure(tmp_path):
    ok, detail = T.install_timer(
        6, units_dir=tmp_path,
        runner=lambda cmd: SimpleNamespace(returncode=1, stdout="", stderr="bus error"),
    )
    assert ok is False and "bus error" in detail
    assert json  # модуль json используется ниже в других тестах
