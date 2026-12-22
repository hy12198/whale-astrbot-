"""HttpRelay 错误注入：超时/5xx/非 JSON/action 非 reply。"""

from __future__ import annotations

import asyncio

import pytest
import requests

from bridge.config import RelayConfig
from bridge.models import Message, MessageKind
from bridge.transport.base import HealthStatus
from bridge.transport.http import HttpRelay, RelayUnavailable


class FakeSession:
    def __init__(self, behavior):
        self.behavior = behavior
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        return self.behavior(url, json)


def _msg() -> Message:
    return Message(
        id="m1", chat_id="c1", sender_id="u1", kind=MessageKind.TEXT,
        text="hi", created_at=1.0, seq=1,
    )


class FakeResp:
    def __init__(self, status=200, payload=None, raise_json=False):
        self.status_code = status
        self._payload = payload
        self._raise = raise_json

    def json(self):
        if self._raise:
            raise ValueError("not json")
        return self._payload


class TestDeliverErrors:
    """D3（2026-12-13）：relay 不可达必须抛，不能返回 None。

    以前返回 None 会被 Inbox 当成「relay 说没回复」，照样推水位 → 消息静默丢。
    """

    def test_timeout_raises(self):
        def beh(url, body):
            raise requests.Timeout("slow")

        relay = HttpRelay(RelayConfig(), session=FakeSession(beh))
        with pytest.raises(RelayUnavailable):
            asyncio.run(relay.deliver(_msg()))

    def test_500_raises(self):
        relay = HttpRelay(RelayConfig(), session=FakeSession(lambda u, b: FakeResp(500)))
        with pytest.raises(RelayUnavailable):
            asyncio.run(relay.deliver(_msg()))

    def test_non_json_raises(self):
        relay = HttpRelay(RelayConfig(), session=FakeSession(lambda u, b: FakeResp(200, raise_json=True)))
        with pytest.raises(RelayUnavailable):
            asyncio.run(relay.deliver(_msg()))

    def test_heartbeat_still_swallows(self):
        """心跳这类旁路失败不该抛（否则 supervisor tick 会挂）。"""

        def beh(url, body):
            raise requests.Timeout("slow")

        relay = HttpRelay(RelayConfig(), session=FakeSession(beh))
        relay.heartbeat(
            HealthStatus(account="me", listener=True, inbox_lag_s=0.0, outbox_pending=0)
        )  # 不抛

    def test_action_not_reply_returns_none(self):
        relay = HttpRelay(
            RelayConfig(),
            session=FakeSession(lambda u, b: FakeResp(200, {"action": "ignore"})),
        )
        assert asyncio.run(relay.deliver(_msg())) is None

    def test_empty_bubbles_returns_none(self):
        relay = HttpRelay(
            RelayConfig(),
            session=FakeSession(lambda u, b: FakeResp(200, {"action": "reply", "bubbles": []})),
        )
        assert asyncio.run(relay.deliver(_msg())) is None

    def test_normal_reply_parsed(self):
        relay = HttpRelay(
            RelayConfig(),
            session=FakeSession(
                lambda u, b: FakeResp(200, {"action": "reply", "bubbles": ["a", "b"]})
            ),
        )
        out = asyncio.run(relay.deliver(_msg()))
        assert out is not None
        assert out.bubbles == ("a", "b")

    def test_deliver_sends_stable_message_id_for_retry(self):
        """C-26：重投时 relay 要靠 message_id 幂等，桥接必须带稳定的消息 id。"""
        sess = FakeSession(
            lambda u, b: FakeResp(200, {"action": "reply", "bubbles": ["ok"]})
        )
        relay = HttpRelay(RelayConfig(), session=sess)
        asyncio.run(relay.deliver(_msg()))
        assert sess.calls[0][1]["message_id"] == "m1"

    def test_reply_fallback_to_single_text(self):
        relay = HttpRelay(
            RelayConfig(),
            session=FakeSession(lambda u, b: FakeResp(200, {"action": "reply", "reply": "hi"})),
        )
        out = asyncio.run(relay.deliver(_msg()))
        assert out.bubbles == ("hi",)
