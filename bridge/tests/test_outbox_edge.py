"""Outbox 边界：并发入队 / 多会话隔离 / 重试耗尽 / 队列清空。"""

from __future__ import annotations

import threading

from bridge.clock import FakeClock
from bridge.config import SendConfig
from bridge.drivers.base import Account
from bridge.drivers.fake import FakeDriver
from bridge.models import OutboundReply, SendResult
from bridge.services.outbox import Outbox


def _outbox(driver, clock, retries=2):
    return Outbox(driver, SendConfig(max_retries=retries), clock)


class TestConcurrency:
    def test_multi_chat_isolated(self):
        """两个会话并发发送：各自串行、互不串台。"""
        driver = FakeDriver(Account(wxid="me", name="me"))
        clock = FakeClock()
        ob = _outbox(driver, clock)
        ob.enqueue(OutboundReply(chat_id="c1", bubbles=("a1", "a2", "a3")))
        ob.enqueue(OutboundReply(chat_id="c2", bubbles=("b1", "b2")))
        ob.drain(timeout=5.0)
        c1 = [t for c, t in driver.sent if c == "c1"]
        c2 = [t for c, t in driver.sent if c == "c2"]
        assert c1 == ["a1", "a2", "a3"]
        assert c2 == ["b1", "b2"]

    def test_many_enqueues_all_sent(self):
        driver = FakeDriver(Account(wxid="me", name="me"))
        clock = FakeClock()
        ob = _outbox(driver, clock)
        for i in range(30):
            ob.enqueue(OutboundReply(chat_id="c1", bubbles=(f"m{i}",)))
        ob.drain(timeout=10.0)
        assert len(driver.sent) == 30


class TestFailureSemantics:
    def test_retry_exhausted_stops(self):
        """一直失败：重试到上限就停，不无限循环。"""

        class AlwaysFail(FakeDriver):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                self.calls = 0

            def send_text(self, chat_id, text, *, quote=None):
                self.calls += 1
                return SendResult(ok=False, state="failed", reason="x")

        driver = AlwaysFail(Account(wxid="me", name="me"))
        clock = FakeClock()
        ob = _outbox(driver, clock, retries=2)
        ob.enqueue(OutboundReply(chat_id="c1", bubbles=("a",)))
        ob.drain(timeout=5.0)
        assert driver.calls == 3  # 1 + 2 重试

    def test_draft_dirty_cancels_rest(self):
        class DraftThenOk(FakeDriver):
            def send_text(self, chat_id, text, *, quote=None):
                if text == "a":
                    return SendResult(ok=False, state="draft_dirty", reason="dirty")
                return super().send_text(chat_id, text)

        driver = DraftThenOk(Account(wxid="me", name="me"))
        clock = FakeClock()
        ob = _outbox(driver, clock)
        ob.enqueue(OutboundReply(chat_id="c1", bubbles=("a", "b")))
        ob.drain(timeout=5.0)
        assert driver.sent == []  # b 没发

    def test_pending_counter_drains_to_zero(self):
        driver = FakeDriver(Account(wxid="me", name="me"))
        clock = FakeClock()
        ob = _outbox(driver, clock)
        ob.enqueue(OutboundReply(chat_id="c1", bubbles=("a",)))
        ob.drain(timeout=5.0)
        assert ob.pending == 0
