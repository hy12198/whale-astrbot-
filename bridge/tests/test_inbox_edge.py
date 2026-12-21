"""Inbox 边界：过滤全组合 / 合并边界 / 失败重放 / 幂等。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from bridge.clock import FakeClock
from bridge.config import InboxConfig
from bridge.database.watermark import Watermark
from bridge.drivers.base import Account
from bridge.drivers.fake import FakeDriver
from bridge.models import Chat, Message, MessageKind
from bridge.services.inbox import Inbox
from bridge.transport.fake import FakeTransport


def _msg(mid, seq, text="x", *, at=999.0, sender="u1", kind=MessageKind.TEXT, chat="c1"):
    return Message(
        id=mid, chat_id=chat, sender_id=sender, kind=kind,
        text=text, created_at=at, seq=seq,
    )


def _inbox(tmp_path, driver, transport, clock, **cfg):
    return Inbox(
        driver=driver, transport=transport,
        watermark=Watermark(Path(tmp_path) / "wm.json"),
        config=InboxConfig(poll_interval_s=0.1, merge_window_ms=1500,
                           stale_after_s=120, **cfg),
        clock=clock, self_wxid="me", skip_history=False,
    )


class TestFilterCombinations:
    @pytest.mark.parametrize(
        "msg,expected",
        [
            ({"mid": "", "seq": 1}, False),                       # 空 id
            ({"mid": "m1", "seq": 1, "sender": "me"}, False),     # 自己发的
            ({"mid": "m2", "seq": 1, "kind": MessageKind.SYSTEM}, False),  # 系统
            ({"mid": "m3", "seq": 1, "at": 100.0}, False),        # 过期
            ({"mid": "m4", "seq": 1, "at": 999.0}, True),         # 正常
        ],
    )
    def test_filter_matrix(self, tmp_path, msg, expected):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg(**msg))
        transport = FakeTransport()
        inbox = _inbox(tmp_path, driver, transport, clock)
        asyncio.run(inbox.run_once())
        assert (len(transport.delivered) > 0) is expected

    def test_exactly_stale_boundary_kept(self, tmp_path):
        """恰好 120 秒：> 才算过期，= 保留。"""
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("m", 1, at=880.0))  # 1000-880 = 120
        transport = FakeTransport()
        inbox = _inbox(tmp_path, driver, transport, clock)
        asyncio.run(inbox.run_once())
        assert len(transport.delivered) == 1

    def test_duplicate_id_dropped(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("same", 1, at=999.0))
        transport = FakeTransport()
        inbox = _inbox(tmp_path, driver, transport, clock)
        asyncio.run(inbox.run_once())
        asyncio.run(inbox.run_once())  # 第二轮：同 id 已见
        assert len(transport.delivered) == 1


class TestMergeBoundaries:
    def test_merge_window_edge_inclusive(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("a", 1, "A", at=998.5))
        driver.add_message(_msg("b", 2, "B", at=1000.0))  # 正好 1500ms
        transport = FakeTransport()
        inbox = _inbox(tmp_path, driver, transport, clock)
        asyncio.run(inbox.run_once())
        assert len(transport.delivered) == 1
        assert transport.delivered[0].text == "A\nB"

    def test_negative_gap_not_merged(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("a", 1, "A", at=999.0))
        driver.add_message(_msg("b", 2, "B", at=998.0))  # 乱序：比前一条早
        transport = FakeTransport()
        inbox = _inbox(tmp_path, driver, transport, clock)
        asyncio.run(inbox.run_once())
        assert len(transport.delivered) == 2

    def test_non_text_breaks_merge(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("a", 1, "A", at=998.5))
        driver.add_message(_msg("img", 2, "图片", at=999.0, kind=MessageKind.IMAGE))
        driver.add_message(_msg("b", 3, "B", at=999.5))
        transport = FakeTransport()
        inbox = _inbox(tmp_path, driver, transport, clock)
        asyncio.run(inbox.run_once())
        assert len(transport.delivered) == 3


class TestDispatchFailure:
    def test_failure_does_not_advance_watermark(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("m", 5, at=999.0))

        class Boom(FakeTransport):
            async def deliver(self, message):
                raise RuntimeError("down")

        inbox = _inbox(tmp_path, driver, Boom(), clock)
        n = asyncio.run(inbox.run_once())
        assert n == 0
        assert inbox._watermark.get("c1") == 0

    def test_failure_then_retry_succeeds(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("m", 5, at=999.0))

        class FlakyTransport(FakeTransport):
            def __init__(self):
                super().__init__()
                self.calls = 0

            async def deliver(self, message):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("first fail")
                return await super().deliver(message)

        t = FlakyTransport()
        inbox = _inbox(tmp_path, driver, t, clock)
        assert asyncio.run(inbox.run_once()) == 0
        assert asyncio.run(inbox.run_once()) == 1
        assert inbox._watermark.get("c1") == 5


class TestIdempotency:
    def test_second_run_noop(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("m", 3, at=999.0))
        transport = FakeTransport()
        inbox = _inbox(tmp_path, driver, transport, clock)
        first = asyncio.run(inbox.run_once())
        second = asyncio.run(inbox.run_once())
        assert first == 1 and second == 0


class TestShadowMode:
    def test_shadow_skips_transport(self, tmp_path):
        """shadow：只记录，不调 relay。"""
        from bridge.config import RolloutConfig

        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("m1", 3, "hi", at=999.0))
        transport = FakeTransport()
        inbox = Inbox(
            driver=driver, transport=transport,
            watermark=Watermark(Path(tmp_path) / "wm_shadow.json"),
            config=InboxConfig(merge_window_ms=1500, stale_after_s=120),
            clock=clock, self_wxid="me", skip_history=False,
            rollout=RolloutConfig(mode="shadow"),
        )
        n = asyncio.run(inbox.run_once())
        assert n == 0
        assert transport.delivered == []
        assert len(inbox.shadow_log) == 1
        assert inbox.shadow_log[0]["text"] == "hi"

    def test_full_mode_delivers(self, tmp_path):
        from bridge.config import RolloutConfig

        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("m1", 3, "hi", at=999.0))
        transport = FakeTransport()
        inbox = Inbox(
            driver=driver, transport=transport,
            watermark=Watermark(Path(tmp_path) / "wm_full.json"),
            config=InboxConfig(merge_window_ms=1500, stale_after_s=120),
            clock=clock, self_wxid="me", skip_history=False,
            rollout=RolloutConfig(mode="full"),
        )
        n = asyncio.run(inbox.run_once())
        assert n == 1
        assert len(transport.delivered) == 1
