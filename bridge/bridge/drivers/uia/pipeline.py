"""发送流程编排：清空检查 → 伪造焦点 → 打字 → 回读校验 → Enter → 确认。

全部依赖注入，所以整条流程可以离线单测；真机只负责把 UIA 的
`post_message` / `Composer` / `hwnd` / `control` 传进来。

失败语义（继承旧桥接）：
- 框里有草稿 → DRAFT_DIRTY（**绝不清空主人正在打的字**）
- 打完回读不一致 → 清空重试一次；仍不一致 → DRAFT_DIRTY
- Enter 之后框没清空 → UNCONFIRMED（可能被微信吞了，不重试）
"""

from __future__ import annotations

from typing import Callable

from bridge.clock import Clock
from bridge.drivers.uia.composer import Composer
from bridge.drivers.uia.encoding import encode
from bridge.drivers.uia.focus import set_focus
from bridge.models import SendResult

WM_CHAR = 0x0102
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101


class SendPipeline:
    def __init__(
        self,
        post: Callable[[int, int, int, int], None],
        composer: Composer,
        clock: Clock,
        char_gap_ms: int = 30,
        verify_timeout_s: float = 1.0,
    ) -> None:
        self._post = post
        self._composer = composer
        self._clock = clock
        self._gap = max(0, char_gap_ms) / 1000.0
        self._verify_timeout = verify_timeout_s

    def send_text(
        self,
        hwnd: int,
        text: str,
        mode: str,
        *,
        control_handle: int = 0,
    ) -> SendResult:
        if not text:
            return SendResult(ok=False, state="failed", reason="empty_text")
        if not self._composer.is_blank():
            # 主人正在打字：绝不清空，交给人处理
            return SendResult(ok=False, state="draft_dirty", reason="input_not_empty")

        for attempt in range(2):
            set_focus(self._post, hwnd, control_handle)
            for unit in encode(text, mode):
                self._post(hwnd, WM_CHAR, unit, 0)
                if self._gap:
                    self._clock.sleep(self._gap)
            got = self._composer.read()
            if got == text:
                return self._submit(hwnd, text)
            # 回读不一致：清掉重试一次；清不干净就停
            if not self._composer.clear():
                return SendResult(
                    ok=False, state="draft_dirty", reason="content_mismatch_clear_failed"
                )
        return SendResult(ok=False, state="draft_dirty", reason="content_mismatch")

    def _submit(self, hwnd: int, text: str) -> SendResult:
        self._post(hwnd, WM_KEYDOWN, 0x0D, 0)
        self._post(hwnd, WM_KEYUP, 0x0D, 0)
        # 回读清空：微信收下了（不等于真发出去，那要看数据库/对方）
        deadline = self._clock.now() + self._verify_timeout
        while self._clock.now() < deadline:
            if self._composer.read().strip() == "":
                return SendResult(ok=True, state="submitted")
            self._clock.sleep(0.05)
        return SendResult(ok=False, state="unconfirmed", reason="composer_not_cleared")
