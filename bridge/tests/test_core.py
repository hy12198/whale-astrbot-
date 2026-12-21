"""M0 核心机制测试：状态机 / 重试 / 限流 / 模型不可变。"""

from __future__ import annotations

import random
from enum import Enum

import pytest

from bridge.core import InvalidTransition, RateLimiter, RetryPolicy, StateMachine
from bridge.models import Message, MessageKind


class S(Enum):
    PENDING = "pending"
    CLAIMED = "claimed"
    SENT = "sent"


def _sm() -> StateMachine:
    return StateMachine(
        transitions={S.PENDING: {S.CLAIMED}, S.CLAIMED: {S.SENT}},
        initial=S.PENDING,
    )


class TestStateMachine:
    def test_legal_path(self):
        sm = _sm()
        sm.move(S.CLAIMED)
        sm.move(S.SENT)
        assert sm.state is S.SENT

    def test_illegal_raises(self):
        sm = _sm()
        with pytest.raises(InvalidTransition):
            sm.move(S.SENT)

    def test_can_is_readonly(self):
        sm = _sm()
        assert sm.can(S.CLAIMED) is True
        assert sm.state is S.PENDING


class TestRetryPolicy:
    def test_attempt_budget(self):
        rp = RetryPolicy(max_attempts=3, jitter=0.0)
        assert rp.should_retry(1) is True
        assert rp.should_retry(2) is True
        assert rp.should_retry(3) is False

    def test_exponential_backoff(self):
        rp = RetryPolicy(max_attempts=4, base_s=1.0, jitter=0.0)
        assert list(rp.delays()) == [1.0, 2.0, 4.0]

    def test_capped(self):
        rp = RetryPolicy(max_attempts=6, base_s=1.0, max_s=5.0, jitter=0.0)
        assert max(rp.delays()) <= 5.0

    def test_jitter_within_bounds(self):
        rp = RetryPolicy(max_attempts=2, base_s=10.0, jitter=0.2, rng=random.Random(0))
        d = rp.delay(1)
        assert 8.0 <= d <= 12.0


class TestRateLimiter:
    def test_burst_then_block(self):
        t = [0.0]
        rl = RateLimiter(rate_per_s=1.0, burst=2, clock_now=lambda: t[0])
        assert rl.allow() is True
        assert rl.allow() is True
        assert rl.allow() is False
        t[0] += 1.0
        assert rl.allow() is True


class TestModels:
    def test_message_is_frozen(self):
        m = Message(
            id="1",
            chat_id="c",
            sender_id="s",
            kind=MessageKind.TEXT,
            text="hi",
            created_at=1.0,
            seq=1,
        )
        with pytest.raises(Exception):
            m.text = "changed"  # type: ignore[misc]
