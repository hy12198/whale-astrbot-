"""装配冒烟测试：build() 真的能把依赖图接起来，并且心跳能写出去。

背景（2026-12-13 真机抓到）：`bridge/main.py` 的心跳 lambda 引用了 `Path`，
但文件顶部没 import。单测全过（91 个都没碰 build()），真机上 supervisor
每分钟抛一次 `NameError: name 'Path' is not defined`，心跳永远不写，
monitor 一直报 `bridge=False`。

这个文件的职责就是补上「装配层」这一层：不测单个类，测 build() 拼完之后
跑一轮 tick 会不会炸。
"""

from __future__ import annotations

from pathlib import Path

from bridge.clock import FakeClock
from bridge.config import Settings
from bridge.drivers.base import Account
from bridge.drivers.fake import FakeDriver
from bridge.main import build


ROOT = Path(__file__).resolve().parents[1]


def _settings() -> Settings:
    return Settings.load(ROOT / "config.toml")


def test_build_returns_all_components():
    comps = build(_settings(), FakeDriver(Account(wxid="me", name="me")), FakeClock(start=1000.0))
    for name in ("settings", "clock", "driver", "transport", "watermark", "inbox", "outbox", "supervisor"):
        assert getattr(comps, name) is not None, name


def test_supervisor_tick_writes_heartbeat(monkeypatch):
    """回归：心跳 lambda 里的 Path 必须能解析，且真的调到 write_heartbeat。"""
    import bridge.main as m

    calls: list[tuple[Path, object]] = []
    monkeypatch.setattr(
        m,
        "write_heartbeat",
        lambda path, status, clock: calls.append((path, status)),
    )

    comps = build(_settings(), FakeDriver(Account(wxid="me", name="me")), FakeClock(start=1000.0))
    result = comps.supervisor.tick()

    assert result.heartbeat_written is True
    assert len(calls) == 1, "一轮 tick 应该写一次心跳"
    path, status = calls[0]
    assert Path(path).name == "bridge-heartbeat.json"
    assert status.listener is True


def test_heartbeat_path_matches_old_bridge_contract(monkeypatch):
    """watchdog / monitor 读的是 AstrBot 根目录那份，路径不能改。"""
    import bridge.main as m

    captured: list[Path] = []
    monkeypatch.setattr(m, "write_heartbeat", lambda path, status, clock: captured.append(Path(path)))

    comps = build(_settings(), FakeDriver(Account(wxid="me", name="me")), FakeClock(start=1000.0))
    comps.supervisor.tick()

    assert captured[0].name == "bridge-heartbeat.json"
    assert captured[0].parent.name == "whale-astrbot"


def test_heartbeat_throttled_by_interval(monkeypatch):
    """20 秒内连 tick 两次只能写一次（避免刷盘）。"""
    import bridge.main as m

    calls: list[int] = []
    monkeypatch.setattr(m, "write_heartbeat", lambda path, status, clock: calls.append(1))

    clock = FakeClock(start=1000.0)
    comps = build(_settings(), FakeDriver(Account(wxid="me", name="me")), clock)
    comps.supervisor.tick()
    clock.advance(5)
    comps.supervisor.tick()
    assert len(calls) == 1
    clock.advance(20)
    comps.supervisor.tick()
    assert len(calls) == 2
