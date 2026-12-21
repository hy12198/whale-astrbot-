"""核心机制：显式状态机、重试策略、限流。

这三样是桥接可靠性的地基——旧桥接全散落在 if/else 里。
"""

from __future__ import annotations

import random
import time
from collections.abc import Iterator
from enum import Enum


class InvalidTransition(RuntimeError):
    """非法状态迁移。"""


class StateMachine:
    """显式迁移表驱动的状态机。

    用法::

        class SendState(Enum):
            PENDING = "pending"
            CLAIMED = "claimed"

        sm = StateMachine(
            transitions={SendState.PENDING: {SendState.CLAIMED}},
            initial=SendState.PENDING,
        )
        sm.move(SendState.CLAIMED)
    """

    def __init__(self, transitions: dict[Enum, set[Enum]], initial: Enum) -> None:
        self._transitions = {k: frozenset(v) for k, v in transitions.items()}
        self._state = initial

    @property
    def state(self) -> Enum:
        return self._state

    def can(self, target: Enum) -> bool:
        return target in self._transitions.get(self._state, frozenset())

    def move(self, target: Enum) -> None:
        if not self.can(target):
            raise InvalidTransition(f"{self._state} -> {target}")
        self._state = target


class RetryPolicy:
    """指数退避 + 抖动；只负责算延迟与次数，不负责 sleep。"""

    def __init__(
        self,
        max_attempts: int = 3,
        base_s: float = 1.0,
        max_s: float = 30.0,
        jitter: float = 0.2,
        rng: random.Random | None = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        self.max_attempts = max_attempts
        self.base_s = base_s
        self.max_s = max_s
        self.jitter = jitter
        self._rng = rng or random.Random()

    def should_retry(self, attempt: int) -> bool:
        """attempt 从 1 开始；1 表示第一次失败后是否重试。"""
        return attempt < self.max_attempts

    def delay(self, attempt: int) -> float:
        """第 attempt 次失败后的等待秒数（attempt 从 1 开始）。"""
        raw = min(self.max_s, self.base_s * (2 ** (attempt - 1)))
        if self.jitter <= 0:
            return raw
        return raw * (1.0 - self.jitter + self._rng.random() * self.jitter * 2)

    def delays(self) -> Iterator[float]:
        for attempt in range(1, self.max_attempts):
            yield self.delay(attempt)


class RateLimiter:
    """令牌桶（单线程用，不需要锁）。"""

    def __init__(self, rate_per_s: float, burst: int, clock_now=time.monotonic) -> None:
        if rate_per_s <= 0:
            raise ValueError("rate_per_s must be > 0")
        self.rate = rate_per_s
        self.burst = float(burst)
        self._tokens = float(burst)
        self._last = clock_now()
        self._now = clock_now

    def allow(self) -> bool:
        now = self._now()
        self._tokens = min(self.burst, self._tokens + (now - self._last) * self.rate)
        self._last = now
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return True
        return False
