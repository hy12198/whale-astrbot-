"""C-16：分派失败的消息不能因 relay 断连超过 stale 窗口而被静默丢掉。"""

import asyncio
import json
from pathlib import Path

from bridge.clock import FakeClock
from bridge.config import InboxConfig
from bridge.database.watermark import Watermark
from bridge.drivers.base import Account
from bridge.drivers.fake import FakeDriver
from bridge.models import Chat, Message, MessageKind
from bridge.services.inbox import Inbox
from bridge.transport.fake import FakeTransport


def _msg(mid, seq, text="你在吗"):
    return Message(
        id=mid, chat_id="c1", sender_id="u1", kind=MessageKind.TEXT,
        text=text, created_at=999.0, seq=seq,
    )


def _inbox(tmp_path, driver, transport, clock, retry_path):
    return Inbox(
        driver=driver,
        transport=transport,
        watermark=Watermark(Path(tmp_path) / "wm.json"),
        config=InboxConfig(merge_window_ms=1500, stale_after_s=120),
        clock=clock,
        self_wxid="me",
        skip_history=False,
        retry_path=retry_path,
    )


class FlakyTransport(FakeTransport):
    def __init__(self, fail_times=1):
        super().__init__()
        self.fail_times = fail_times
        self.calls = 0

    async def deliver(self, message):
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError("relay down")
        return await super().deliver(message)


def test_failed_message_is_delivered_after_stale_window(tmp_path):
    clock = FakeClock(start=1000.0)
    driver = FakeDriver(Account(wxid="me", name="me"))
    driver.add_chat(Chat(id="c1", name="c1"))
    driver.add_message(_msg("m1", 5))
    transport = FlakyTransport()
    retry = Path(tmp_path) / "retry.json"
    inbox = _inbox(tmp_path, driver, transport, clock, retry)

    assert asyncio.run(inbox.run_once()) == 0
    assert inbox._watermark.get("c1") == 0
    assert retry.exists()

    clock.advance(200)  # 超过 stale_after_s=120，旧代码这里会把消息丢掉
    assert asyncio.run(inbox.run_once()) == 1
    assert inbox._watermark.get("c1") == 5
    assert json.loads(retry.read_text(encoding="utf-8")) == []


def test_retry_ids_survive_restart(tmp_path):
    clock = FakeClock(start=1000.0)
    driver = FakeDriver(Account(wxid="me", name="me"))
    driver.add_chat(Chat(id="c1", name="c1"))
    driver.add_message(_msg("m2", 7))
    retry = Path(tmp_path) / "retry.json"
    first = FlakyTransport(fail_times=1)
    inbox1 = _inbox(tmp_path, driver, first, clock, retry)
    assert asyncio.run(inbox1.run_once()) == 0

    # 新进程重新构造 Inbox：水位与 retry ids 都从磁盘恢复
    clock.advance(200)
    second = FlakyTransport(fail_times=0)
    inbox2 = _inbox(tmp_path, driver, second, clock, retry)
    assert asyncio.run(inbox2.run_once()) == 1
    assert inbox2._watermark.get("c1") == 7


class RecordingFlakyTransport(FakeTransport):
    def __init__(self, fail_times=1):
        super().__init__()
        self.fail_times = fail_times
        self.calls = 0
        self.ids = []

    async def deliver(self, message):
        self.calls += 1
        self.ids.append(message.id)
        if self.calls <= self.fail_times:
            raise RuntimeError("relay read timeout")
        return await super().deliver(message)


def test_retry_resends_same_message_id(tmp_path):
    """C-26：超时重投必须带同一个 message_id，relay 才能认出是同一轮。"""
    clock = FakeClock(start=1000.0)
    driver = FakeDriver(Account(wxid="me", name="me"))
    driver.add_chat(Chat(id="c1", name="c1"))
    driver.add_message(_msg("m3", 8))
    transport = RecordingFlakyTransport(fail_times=1)
    inbox = _inbox(tmp_path, driver, transport, clock, Path(tmp_path) / "retry.json")
    assert asyncio.run(inbox.run_once()) == 0
    clock.advance(200)
    assert asyncio.run(inbox.run_once()) == 1
    assert transport.ids == ["m3", "m3"]
