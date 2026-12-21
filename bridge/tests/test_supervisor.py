"""M4 Supervisor 测试：窗口假死 / 假活恢复 / 心跳节流。"""

from __future__ import annotations

from pathlib import Path

from bridge.clock import FakeClock
from bridge.config import SupervisorConfig
from bridge.database.watermark import Watermark
from bridge.drivers.base import Account
from bridge.drivers.fake import FakeDriver
from bridge.models import Message, MessageKind
from bridge.runtime.health import read_heartbeat, write_heartbeat
from bridge.runtime.supervisor import Supervisor
from bridge.transport.base import HealthStatus


class FlakyWindowDriver(FakeDriver):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.alive = True
        self.relocated = 0

    def window_alive(self) -> bool:
        return self.alive

    def _locate(self) -> int:
        self.relocated += 1
        self.alive = True
        return 1


def _msg(at: float, seq: int = 1) -> Message:
    return Message(
        id="m", chat_id="c1", sender_id="u", kind=MessageKind.TEXT,
        text="x", created_at=at, seq=seq,
    )


class TestSupervisor:
    def test_relocate_on_dead_window(self):
        clock = FakeClock(start=1000.0)
        driver = FlakyWindowDriver(Account(wxid="me", name="me"))
        driver.alive = False
        sup = Supervisor(driver, Watermark(Path("x.json")), SupervisorConfig(), clock)
        r = sup.tick()
        assert r.relocated is True
        assert driver.relocated == 1
        assert r.window_alive is True

    def test_stale_recovery(self):
        clock = FakeClock(start=1000.0)
        driver = FlakyWindowDriver(Account(wxid="me", name="me"))
        wm = Watermark(Path("y.json"))
        wm.set("c1", 5)
        sup = Supervisor(driver, wm, SupervisorConfig(stall_threshold_s=180), clock)
        sup.note_dispatch()  # 1000.0
        clock.advance(200)  # 1200.0，超过 180 秒
        r = sup.tick(latest_message=_msg(at=1100.0))
        assert r.stale_recovered is True
        assert wm.get("c1") == 0

    def test_no_stale_when_recent(self):
        clock = FakeClock(start=1000.0)
        driver = FlakyWindowDriver(Account(wxid="me", name="me"))
        wm = Watermark(Path("z.json"))
        sup = Supervisor(driver, wm, SupervisorConfig(stall_threshold_s=180), clock)
        sup.note_dispatch()  # 1000.0
        clock.advance(30)
        r = sup.tick(latest_message=_msg(at=1010.0))
        assert r.stale_recovered is False

    def test_heartbeat_throttled(self):
        clock = FakeClock(start=1000.0)
        driver = FlakyWindowDriver(Account(wxid="me", name="me"))
        calls = []
        sup = Supervisor(
            driver, Watermark(Path("w.json")), SupervisorConfig(heartbeat_s=20), clock,
            write_heartbeat=lambda s: calls.append(s),
        )
        sup.tick()
        sup.tick()  # 同一秒，不该再写
        assert len(calls) == 1
        clock.advance(25)
        sup.tick()
        assert len(calls) == 2


class TestHeartbeat:
    def test_roundtrip(self, tmp_path):
        clock = FakeClock(start=1000.0)
        p = tmp_path / "hb.json"
        write_heartbeat(p, HealthStatus(account="me", listener=True, inbox_lag_s=1.5, outbox_pending=2), clock)
        data = read_heartbeat(p)
        assert data["listener"] is True
        assert data["at"] == 1_000_000

    def test_missing_file(self, tmp_path):
        assert read_heartbeat(tmp_path / "nope.json") == {}
