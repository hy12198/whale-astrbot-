"""时间抽象：业务代码不直接调用 time，方便测试注入假时间。"""

from __future__ import annotations

import time
from typing import Protocol


class Clock(Protocol):
    """最小时间接口。"""

    def now(self) -> float:
        """当前 Unix 时间（秒）。"""

    def sleep(self, seconds: float) -> None:
        """阻塞等待（测试里可跳过快进）。"""


class RealClock:
    """真实时钟。"""

    def now(self) -> float:
        return time.time()

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            time.sleep(seconds)


class FakeClock:
    """测试时钟：sleep 只推进虚拟时间，不真的等。"""

    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self._now = start
        self.slept: list[float] = []

    def now(self) -> float:
        return self._now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self._now += max(0.0, seconds)

    def advance(self, seconds: float) -> None:
        self._now += seconds
