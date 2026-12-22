"""C-28：连发消息/表情包合成一轮，表情包只当上下文。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from bridge.clock import FakeClock
from bridge.config import InboxConfig
from bridge.database.watermark import Watermark
from bridge.drivers.base import Account
from bridge.drivers.fake import FakeDriver
from bridge.models import Chat, Message, MessageKind
from bridge.services.inbox import Inbox
from bridge.transport.fake import FakeTransport


def _msg(mid, seq, text, *, at, kind=MessageKind.TEXT):
    return Message(
        id=mid,
        chat_id="c1",
        sender_id="u1",
        kind=kind,
        text=text,
        created_at=at,
        seq=seq,
    )


def _inbox(tmp_path, driver, transport, clock, debounce_ms=3000, retry_path=None):
    return Inbox(
        driver=driver,
        transport=transport,
        watermark=Watermark(Path(tmp_path) / "wm.json"),
        config=InboxConfig(
            poll_interval_s=0.1,
            merge_window_ms=1500,
            stale_after_s=120,
            debounce_ms=debounce_ms,
        ),
        clock=clock,
        self_wxid="me",
        skip_history=False,
        retry_path=retry_path,
    )


def _driver_with_chat():
    driver = FakeDriver(Account(wxid="me", name="me"))
    driver.add_chat(Chat(id="c1", name="c1"))
    return driver


def test_two_texts_within_debounce_are_one_turn(tmp_path):
    clock = FakeClock(start=1000.0)
    driver = _driver_with_chat()
    transport = FakeTransport()
    inbox = _inbox(tmp_path, driver, transport, clock)

    driver.add_message(_msg("m1", 1, "第一句", at=999.0))
    assert asyncio.run(inbox.run_once()) == 0  # 先等安静

    clock.advance(1.0)
    driver.add_message(_msg("m2", 2, "第二句", at=1001.0))
    assert asyncio.run(inbox.run_once()) == 0

    clock.advance(2.9)
    assert asyncio.run(inbox.run_once()) == 0

    clock.advance(0.2)
    assert asyncio.run(inbox.run_once()) == 1
    assert [m.text for m in transport.delivered] == ["第一句\n第二句"]
    assert transport.delivered[0].id == "m1|m2"
    assert inbox._watermark.get("c1") == 2


def test_new_message_extends_the_quiet_window(tmp_path):
    clock = FakeClock(start=1000.0)
    driver = _driver_with_chat()
    transport = FakeTransport()
    inbox = _inbox(tmp_path, driver, transport, clock)

    driver.add_message(_msg("m1", 1, "第一句", at=999.0))
    asyncio.run(inbox.run_once())
    clock.advance(1.0)
    driver.add_message(_msg("m2", 2, "第二句", at=1001.0))
    asyncio.run(inbox.run_once())
    clock.advance(2.0)
    driver.add_message(_msg("m3", 3, "第三句", at=1003.0))
    asyncio.run(inbox.run_once())
    clock.advance(2.9)
    asyncio.run(inbox.run_once())
    assert transport.delivered == []

    clock.advance(0.2)
    assert asyncio.run(inbox.run_once()) == 1
    assert [m.text for m in transport.delivered] == ["第一句\n第二句\n第三句"]
    assert transport.delivered[0].id == "m1|m2|m3"


def test_emoji_only_does_not_trigger_a_turn(tmp_path):
    clock = FakeClock(start=1000.0)
    driver = _driver_with_chat()
    transport = FakeTransport()
    inbox = _inbox(tmp_path, driver, transport, clock)

    driver.add_message(_msg("e1", 1, "（发了个表情包）", at=999.0, kind=MessageKind.EMOJI))
    assert asyncio.run(inbox.run_once()) == 0
    clock.advance(3.1)
    assert asyncio.run(inbox.run_once()) == 0
    assert transport.delivered == []
    assert inbox._watermark.get("c1") == 1


def test_emoji_after_text_is_context_not_a_second_turn(tmp_path):
    clock = FakeClock(start=1000.0)
    driver = _driver_with_chat()
    transport = FakeTransport()
    inbox = _inbox(tmp_path, driver, transport, clock)

    driver.add_message(_msg("m1", 1, "去睡觉", at=998.0))
    driver.add_message(_msg("e1", 2, "（发了个表情包）", at=999.0, kind=MessageKind.EMOJI))
    asyncio.run(inbox.run_once())
    clock.advance(3.1)
    assert asyncio.run(inbox.run_once()) == 1
    assert len(transport.delivered) == 1
    assert transport.delivered[0].text == "去睡觉\n（发了个表情包）"
    assert transport.delivered[0].id == "m1|e1"


def test_emoji_sent_after_reply_does_not_start_another_turn(tmp_path):
    clock = FakeClock(start=1000.0)
    driver = _driver_with_chat()
    transport = FakeTransport()
    inbox = _inbox(tmp_path, driver, transport, clock)

    driver.add_message(_msg("m1", 1, "去睡觉", at=999.0))
    asyncio.run(inbox.run_once())
    clock.advance(3.1)
    assert asyncio.run(inbox.run_once()) == 1
    assert len(transport.delivered) == 1

    clock.advance(1.0)
    driver.add_message(_msg("e1", 2, "（发了个表情包）", at=1004.0, kind=MessageKind.EMOJI))
    asyncio.run(inbox.run_once())
    clock.advance(3.1)
    assert asyncio.run(inbox.run_once()) == 0
    assert len(transport.delivered) == 1
    assert inbox._watermark.get("c1") == 2


class _FailOnceTransport(FakeTransport):
    def __init__(self):
        super().__init__()
        self.failed = False

    async def deliver(self, message):
        if not self.failed:
            self.failed = True
            raise RuntimeError("relay down")
        return await super().deliver(message)


def test_new_message_does_not_change_a_retry_batch_message_id(tmp_path):
    clock = FakeClock(start=1000.0)
    driver = _driver_with_chat()
    transport = _FailOnceTransport()
    inbox = _inbox(tmp_path, driver, transport, clock)

    driver.add_message(_msg("m1", 1, "第一句", at=999.0))
    asyncio.run(inbox.run_once())
    clock.advance(3.1)
    assert asyncio.run(inbox.run_once()) == 0  # 第一次投递失败，批次冻结

    driver.add_message(_msg("m2", 2, "第二句", at=1003.1))
    assert asyncio.run(inbox.run_once()) == 1  # 只重试 m1
    assert [m.id for m in transport.delivered] == ["m1"]

    assert asyncio.run(inbox.run_once()) == 0
    clock.advance(3.1)
    assert asyncio.run(inbox.run_once()) == 1
    assert [m.id for m in transport.delivered] == ["m1", "m2"]
    assert [m.text for m in transport.delivered] == ["第一句", "第二句"]


def test_message_arriving_while_frozen_is_not_lost_to_stale(tmp_path):
    """C-35：冻结重试期间来的新消息，恢复后超过 stale_after_s 也要能送达。"""
    clock = FakeClock(start=1000.0)
    driver = _driver_with_chat()
    transport = _FailOnceTransport()
    inbox = _inbox(tmp_path, driver, transport, clock)

    driver.add_message(_msg("m1", 1, "第一句", at=999.0))
    asyncio.run(inbox.run_once())
    clock.advance(3.1)
    assert asyncio.run(inbox.run_once()) == 0  # 第一次投递失败，m1 批次冻结

    # 冻结期间主人又发了一条
    driver.add_message(_msg("m2", 2, "第二句", at=clock.now() - 0.1))
    assert asyncio.run(inbox.run_once()) == 1  # 只重试 m1，m2 被跳过但记入 deferred
    assert [m.id for m in transport.delivered] == ["m1"]
    assert "m2" in inbox._deferred_ids
    assert "m2" not in inbox._retry_ids  # 不是失败批，恢复后仍要走安静期

    # 很久以后（m2 早已超过 stale_after_s=120）才轮到它：deferred 放行，不静默丢
    clock.advance(300.0)
    assert asyncio.run(inbox.run_once()) == 0  # 进 pending，等安静期
    clock.advance(3.1)
    assert asyncio.run(inbox.run_once()) == 1
    assert [m.id for m in transport.delivered] == ["m1", "m2"]
    assert "m2" not in inbox._deferred_ids


def test_retry_batch_stays_isolated_after_restart(tmp_path):
    clock = FakeClock(start=1000.0)
    driver = _driver_with_chat()
    retry = Path(tmp_path) / "retry.json"
    inbox1 = _inbox(tmp_path, driver, _FailOnceTransport(), clock, retry_path=retry)

    driver.add_message(_msg("m1", 1, "第一句", at=999.0))
    asyncio.run(inbox1.run_once())
    clock.advance(3.1)
    assert asyncio.run(inbox1.run_once()) == 0

    # 桥接在这种状态下重启；这期间主人又发了一条
    clock.advance(200.0)
    driver.add_message(_msg("m2", 2, "第二句", at=clock.now() - 1.0))
    transport = FakeTransport()
    inbox2 = _inbox(tmp_path, driver, transport, clock, retry_path=retry)

    assert asyncio.run(inbox2.run_once()) == 1
    assert [m.id for m in transport.delivered] == ["m1"]

    assert asyncio.run(inbox2.run_once()) == 0
    clock.advance(3.1)
    assert asyncio.run(inbox2.run_once()) == 1
    assert [m.id for m in transport.delivered] == ["m1", "m2"]


def test_13s_followup_is_merged_with_production_debounce(tmp_path):
    """复现 19:40：先发 19:40:14，13 秒后补一句 19:40:27，仍按一条答。"""
    clock = FakeClock(start=1004.0)
    driver = _driver_with_chat()
    transport = FakeTransport()
    inbox = _inbox(tmp_path, driver, transport, clock, debounce_ms=15000)

    driver.add_message(_msg("m1", 1, "为啥不点进去，是没啥兴趣吗？", at=1000.0))
    assert asyncio.run(inbox.run_once()) == 0

    clock.advance(10.0)  # 1014，桥上发现第二条（19:40:27 发的）
    driver.add_message(_msg("m2", 2, "看你对科技不太感兴趣诶", at=1013.0))
    assert asyncio.run(inbox.run_once()) == 0

    clock.advance(14.0)  # 只安静了 14 秒
    assert asyncio.run(inbox.run_once()) == 0

    clock.advance(1.1)  # 安静满 15 秒
    assert asyncio.run(inbox.run_once()) == 1
    assert [m.text for m in transport.delivered] == [
        "为啥不点进去，是没啥兴趣吗？\n看你对科技不太感兴趣诶"
    ]
    assert transport.delivered[0].id == "m1|m2"
