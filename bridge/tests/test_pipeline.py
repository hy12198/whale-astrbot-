"""发送流程单测：用假 post + 假输入框跑完整编排。"""

from __future__ import annotations

from bridge.clock import FakeClock
from bridge.drivers.uia.composer import Composer
from bridge.drivers.uia.pipeline import SendPipeline


class FakeComposer:
    """模拟输入框：收集 WM_CHAR，Enter 后清空。"""

    def __init__(self) -> None:
        self.value = ""
        self.mode = "utf16"

    def install(self, pipeline: SendPipeline) -> None:
        pipeline._composer = Composer(lambda: self.value, lambda v: setattr(self, "value", v))

    def handle(self, hwnd, msg, wparam, lparam) -> None:
        from bridge.drivers.uia.pipeline import WM_CHAR, WM_KEYDOWN
        import bridge.drivers.uia.encoding as enc

        if msg == WM_CHAR:
            self.value += chr(wparam)
        elif msg == WM_KEYDOWN:
            self.value = ""  # Enter 之后输入框清空


def _pipeline(composer: FakeComposer) -> SendPipeline:
    p = SendPipeline(
        post=composer.handle,
        composer=Composer(lambda: composer.value, lambda v: setattr(composer, "value", v)),
        clock=FakeClock(),
        char_gap_ms=0,
        verify_timeout_s=0.2,
    )
    return p


class TestPipeline:
    def test_normal_send(self):
        c = FakeComposer()
        p = _pipeline(c)
        result = p.send_text(100, "hi", "utf16")
        assert result.ok is True
        assert result.state == "submitted"

    def test_draft_blocks_send(self):
        c = FakeComposer()
        c.value = "主人的草稿"
        p = _pipeline(c)
        result = p.send_text(100, "hi", "utf16")
        assert result.ok is False
        assert result.state == "draft_dirty"
        assert c.value == "主人的草稿"  # 没被清掉

    def test_empty_text_rejected(self):
        c = FakeComposer()
        p = _pipeline(c)
        result = p.send_text(100, "", "utf16")
        assert result.ok is False
        assert result.reason == "empty_text"
