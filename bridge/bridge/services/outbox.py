"""发消息：按会话串行队列 + 显式发送状态机。

核心规则（旧桥接用血换来的）：
- SUBMITTED（按过 Enter）之后**永不重试**——重试就是发两遍
- 输入框有残留 → DRAFT_DIRTY，隔离，绝不清空主人的草稿
- 每条气泡独立状态机；一条失败，后面的取消而不是继续发
"""

from __future__ import annotations

import logging
import queue
import threading
from enum import Enum

from bridge.clock import Clock
from bridge.config import SendConfig
from bridge.core import RetryPolicy, StateMachine
from bridge.drivers.base import WeChatDriver
from bridge.models import OutboundReply, SendResult

log = logging.getLogger("bridge.outbox")


class SendState(Enum):
    PENDING = "pending"
    CLAIMED = "claimed"
    TYPING = "typing"
    SUBMITTED = "submitted"
    CONFIRMED = "confirmed"
    UNCONFIRMED = "unconfirmed"
    DRAFT_DIRTY = "draft_dirty"
    FAILED = "failed"


TRANSITIONS: dict[SendState, set[SendState]] = {
    SendState.PENDING: {SendState.CLAIMED},
    # driver.send_text 是「一步到位」的：内部完成打字+Enter+回读，
    # 所以外层允许 CLAIMED 直接到 CONFIRMED；M3 拆细后走 TYPING/SUBMITTED。
    SendState.CLAIMED: {
        SendState.TYPING,
        SendState.CONFIRMED,
        SendState.DRAFT_DIRTY,
        SendState.FAILED,
    },
    SendState.TYPING: {SendState.SUBMITTED, SendState.DRAFT_DIRTY, SendState.FAILED},
    SendState.SUBMITTED: {SendState.CONFIRMED, SendState.UNCONFIRMED},
}


class Outbox:
    """每个会话一个串行 worker。"""

    def __init__(
        self,
        driver: WeChatDriver,
        config: SendConfig,
        clock: Clock,
        retry: RetryPolicy | None = None,
    ) -> None:
        self._driver = driver
        self._config = config
        self._clock = clock
        self._retry = retry or RetryPolicy(max_attempts=config.max_retries + 1)
        self._queues: dict[str, queue.Queue] = {}
        self._workers: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()
        self._pending = 0

    # ---------- 对外 ----------
    def enqueue(self, reply: OutboundReply) -> None:
        with self._lock:
            q = self._queues.get(reply.chat_id)
            if q is None:
                q = queue.Queue()
                self._queues[reply.chat_id] = q
                t = threading.Thread(
                    target=self._worker, args=(reply.chat_id,), name=f"out-{reply.chat_id}", daemon=True
                )
                self._workers[reply.chat_id] = t
                t.start()
            self._pending += 1
        q.put(reply)

    @property
    def pending(self) -> int:
        with self._lock:
            return self._pending

    def drain(self, timeout: float = 30.0) -> None:
        """测试用：等队列清空。

        注意用真实时间——worker 是真线程，FakeClock 的虚拟 sleep 骗不了它。
        """
        import time as _time

        deadline = _time.time() + timeout
        while self.pending > 0 and _time.time() < deadline:
            _time.sleep(0.005)

    # ---------- 内部 ----------
    def _worker(self, chat_id: str) -> None:
        q = self._queues[chat_id]
        while True:
            reply = q.get()
            try:
                self._handle(reply)
            except Exception as exc:  # noqa: BLE001
                log.warning("outbox %s error: %r", chat_id, exc)
            finally:
                with self._lock:
                    self._pending = max(0, self._pending - 1)

    def _handle(self, reply: OutboundReply) -> None:
        ok = True
        error = ""
        try:
            for bubble in reply.bubbles:
                result = self._send_with_retry(reply.chat_id, bubble)
                log.info(
                    "send chat=%s state=%s ok=%s reason=%s",
                    reply.chat_id,
                    result.state,
                    result.ok,
                    result.reason,
                )
                if not result.ok:
                    ok = False
                    error = result.reason or result.state or "send failed"
                    if result.state in ("failed", "draft_dirty"):
                        break  # 后面的气泡取消，避免半截
        except Exception as exc:  # noqa: BLE001
            ok = False
            error = f"outbox exception: {exc!r}"
            log.warning("outbox %s error: %r", reply.chat_id, exc)
        finally:
            callback = reply.on_result
            if callback is not None:
                try:
                    callback(ok, error)
                except Exception as exc:  # noqa: BLE001
                    log.warning("outbox callback failed chat=%s: %r", reply.chat_id, exc)

    def _send_with_retry(self, chat_id: str, text: str) -> SendResult:
        sm = StateMachine(TRANSITIONS, SendState.PENDING)
        sm.move(SendState.CLAIMED)
        attempt = 0
        while True:
            attempt += 1
            result = self._driver.send_text(chat_id, text)
            if result.ok:
                sm.move(SendState.CONFIRMED)
                return result
            # 明确失败 → 可重试；但 SUBMITTED/UNCONFIRMED 不重试
            if result.state in ("submitted", "unconfirmed"):
                return SendResult(
                    ok=False,
                    state="unconfirmed",
                    reason=result.reason or "unconfirmed",
                )
            if not self._retry.should_retry(attempt):
                return result
            self._clock.sleep(self._retry.delay(attempt))
