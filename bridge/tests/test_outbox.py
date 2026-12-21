"""M2 Outbox 测试：入队发送 / 失败重试 / 不可重试状态。"""

from __future__ import annotations

from pathlib import Path

import pytest

from bridge.clock import FakeClock
from bridge.config import SendConfig
from bridge.drivers.base import Account
from bridge.drivers.fake import FakeDriver
from bridge.models import OutboundReply, SendResult
from bridge.services.outbox import Outbox


def _outbox(driver, clock) -> Outbox:
    return Outbox(driver, SendConfig(max_retries=2), clock)


class TestOutbox:
    def test_enqueue_and_send(self):
        driver = FakeDriver(Account(wxid="me", name="me"))
        clock = FakeClock()
        ob = _outbox(driver, clock)
        ob.enqueue(OutboundReply(chat_id="c1", bubbles=("hi", "there")))
        ob.drain(timeout=2.0)
        assert driver.sent == [("c1", "hi"), ("c1", "there")]

    def test_retry_then_success(self):
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.fail_next_send("c1")
        clock = FakeClock()
        ob = _outbox(driver, clock)
        ob.enqueue(OutboundReply(chat_id="c1", bubbles=("hi",)))
        ob.drain(timeout=5.0)
        assert driver.sent == [("c1", "hi")]
        assert clock.slept  # 发生过退避

    def test_stops_after_failed_bubble(self):
        """一条失败，后面的气泡不发了（避免半截）。"""

        class AlwaysFail(FakeDriver):
            def send_text(self, chat_id, text, *, quote=None):
                return SendResult(ok=False, state="failed", reason="boom")

        driver = AlwaysFail(Account(wxid="me", name="me"))
        clock = FakeClock()
        ob = _outbox(driver, clock)
        ob.enqueue(OutboundReply(chat_id="c1", bubbles=("a", "b")))
        ob.drain(timeout=5.0)
        assert driver.sent == []

    def test_unconfirmed_not_retried(self):
        calls = []

        class Unconfirmed(FakeDriver):
            def send_text(self, chat_id, text, *, quote=None):
                calls.append(text)
                return SendResult(ok=False, state="unconfirmed", reason="no echo")

        driver = Unconfirmed(Account(wxid="me", name="me"))
        clock = FakeClock()
        ob = _outbox(driver, clock)
        ob.enqueue(OutboundReply(chat_id="c1", bubbles=("a",)))
        ob.drain(timeout=2.0)
        assert calls == ["a"]  # 只发一次
