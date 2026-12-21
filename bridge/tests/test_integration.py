"""端到端：FakeDriver → Inbox → Transport → Outbox → FakeDriver.sent。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from bridge.clock import FakeClock
from bridge.config import InboxConfig, SendConfig
from bridge.database.watermark import Watermark
from bridge.drivers.base import Account
from bridge.drivers.fake import FakeDriver
from bridge.models import Chat, Message, MessageKind, OutboundReply
from bridge.services.inbox import Inbox
from bridge.services.outbox import Outbox
from bridge.transport.fake import FakeTransport


class EchoTransport(FakeTransport):
    """把收到的消息原样回一句。"""

    async def deliver(self, message):
        self.delivered.append(message)
        return OutboundReply(chat_id=message.chat_id, bubbles=(f"echo:{message.text}",))


def test_full_loop(tmp_path):
    clock = FakeClock(start=1000.0)
    driver = FakeDriver(Account(wxid="me", name="me"))
    driver.add_chat(Chat(id="c1", name="c1"))
    driver.add_message(
        Message(id="m1", chat_id="c1", sender_id="u1", kind=MessageKind.TEXT,
                text="你好", created_at=999.0, seq=1)
    )
    transport = EchoTransport()
    outbox = Outbox(driver, SendConfig(max_retries=2), clock)
    inbox = Inbox(
        driver=driver, transport=transport,
        watermark=Watermark(Path(tmp_path) / "wm.json"),
        config=InboxConfig(merge_window_ms=1500, stale_after_s=120),
        clock=clock, self_wxid="me", skip_history=False,
        outbox=outbox,  # 2026-12-13：装配上，回复真的发出去
    )

    n = asyncio.run(inbox.run_once())
    assert n == 1
    outbox.drain(timeout=5.0)

    assert driver.sent == [("c1", "echo:你好")]
    assert inbox._watermark.get("c1") == 1


def test_reply_is_sent_without_manual_enqueue(tmp_path):
    """回归：审计外发现——inbox 拿到 reply 只 log 不发送，用户永远收不到回复。

    这里不手工 enqueue，只让 inbox 自己跑，断言消息真的到了 driver。
    """
    clock = FakeClock(start=1000.0)
    driver = FakeDriver(Account(wxid="me", name="me"))
    driver.add_chat(Chat(id="c1", name="c1"))
    driver.add_message(
        Message(id="m1", chat_id="c1", sender_id="u1", kind=MessageKind.TEXT,
                text="在吗", created_at=999.0, seq=1)
    )
    outbox = Outbox(driver, SendConfig(max_retries=2), clock)
    inbox = Inbox(
        driver=driver, transport=EchoTransport(),
        watermark=Watermark(Path(tmp_path) / "wm3.json"),
        config=InboxConfig(merge_window_ms=1500, stale_after_s=120),
        clock=clock, self_wxid="me", skip_history=False,
        outbox=outbox,
    )

    asyncio.run(inbox.run_once())
    outbox.drain(timeout=5.0)

    assert driver.sent == [("c1", "echo:在吗")]


def test_no_outbox_still_safe(tmp_path):
    """没接 outbox 时不能崩（测试/脚本可能只跑 inbox）。"""
    clock = FakeClock(start=1000.0)
    driver = FakeDriver(Account(wxid="me", name="me"))
    driver.add_chat(Chat(id="c1", name="c1"))
    driver.add_message(
        Message(id="m1", chat_id="c1", sender_id="u1", kind=MessageKind.TEXT,
                text="hi", created_at=999.0, seq=1)
    )
    inbox = Inbox(
        driver=driver, transport=EchoTransport(),
        watermark=Watermark(Path(tmp_path) / "wm4.json"),
        config=InboxConfig(merge_window_ms=1500, stale_after_s=120),
        clock=clock, self_wxid="me", skip_history=False,
    )
    assert asyncio.run(inbox.run_once()) == 1


def test_loop_with_merge(tmp_path):
    """两条连发 → 合并 → 一条 echo。"""
    clock = FakeClock(start=1000.0)
    driver = FakeDriver(Account(wxid="me", name="me"))
    driver.add_chat(Chat(id="c1", name="c1"))
    for mid, seq, txt, at in (("a", 1, "在", 998.5), ("b", 2, "吗", 999.0)):
        driver.add_message(
            Message(id=mid, chat_id="c1", sender_id="u1", kind=MessageKind.TEXT,
                    text=txt, created_at=at, seq=seq)
        )
    transport = EchoTransport()
    inbox = Inbox(
        driver=driver, transport=transport,
        watermark=Watermark(Path(tmp_path) / "wm2.json"),
        config=InboxConfig(merge_window_ms=1500, stale_after_s=120),
        clock=clock, self_wxid="me", skip_history=False,
    )
    asyncio.run(inbox.run_once())
    assert transport.delivered[0].text == "在\n吗"
