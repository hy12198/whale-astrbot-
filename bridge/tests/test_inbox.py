"""M1 Inbox 测试：过滤 / 合并 / 水位 / 假活恢复。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from bridge.clock import FakeClock
from bridge.config import InboxConfig
from bridge.database.watermark import Watermark
from bridge.drivers.base import Account
from bridge.drivers.fake import FakeDriver
from bridge.models import Chat, Message, MessageKind
from bridge.services.inbox import Inbox
from bridge.transport.fake import FakeTransport


def _msg(mid: str, seq: int, text: str, *, at: float, sender: str = "u1") -> Message:
    return Message(
        id=mid,
        chat_id="c1",
        sender_id=sender,
        kind=MessageKind.TEXT,
        text=text,
        created_at=at,
        seq=seq,
    )


def _inbox(tmp_path: Path, driver, transport, clock) -> Inbox:
    return Inbox(
        driver=driver,
        transport=transport,
        watermark=Watermark(tmp_path / "wm.json"),
        config=InboxConfig(poll_interval_s=0.1, merge_window_ms=1500, stale_after_s=120),
        clock=clock,
        self_wxid="me",
        skip_history=False,
    )


class TestFilters:
    def test_drop_self_and_stale(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("m1", 1, "hi", at=900.0, sender="me"))       # 自己发的
        driver.add_message(_msg("m2", 2, "old", at=100.0))                   # 过期
        driver.add_message(_msg("m3", 3, "fresh", at=999.0))                 # 应保留
        transport = FakeTransport()
        inbox = _inbox(tmp_path, driver, transport, clock)

        n = asyncio.run(inbox.run_once())

        assert n == 1
        assert [m.text for m in transport.delivered] == ["fresh"]


class TestSelfSession:
    """2026-12-13 线上 P0：机器人自己的会话不能进 relay。"""

    def test_own_session_is_skipped(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="me", name="me"))  # 自己的会话（文件传输助手那种）
        msg = Message(
            id="m1", chat_id="me", sender_id="other", kind=MessageKind.TEXT,
            text="发给自己的", created_at=999.0, seq=1,
        )
        driver.add_message(msg)
        transport = FakeTransport()
        inbox = _inbox(tmp_path, driver, transport, clock)

        n = asyncio.run(inbox.run_once())

        assert n == 0
        assert transport.delivered == []
        assert inbox._watermark.get("me") == 0  # 水位不推进

    def test_system_session_is_skipped(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="filehelper", name="文件传输助手"))
        driver.add_message(
            Message(
                id="m2", chat_id="filehelper", sender_id="u1", kind=MessageKind.TEXT,
                text="x", created_at=999.0, seq=2,
            )
        )
        transport = FakeTransport()
        inbox = _inbox(tmp_path, driver, transport, clock)

        assert asyncio.run(inbox.run_once()) == 0
        assert transport.delivered == []

    def test_accept_rejects_own_chat_id(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        inbox = _inbox(tmp_path, driver, FakeTransport(), clock)
        msg = Message(
            id="m3", chat_id="me", sender_id="u1", kind=MessageKind.TEXT,
            text="hi", created_at=999.0, seq=3,
        )
        assert inbox._accept(msg) is False


class TestMediaEnrich:
    """任务书 D4：图片/语音要先转成文字再交给 relay。"""

    def _rich(self, tmp_path, kind, media=None, voice=None):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(
            Message(
                id="m1", chat_id="c1", sender_id="u1", kind=kind,
                text="<xml>raw</xml>", created_at=999.0, seq=1,
            )
        )
        transport = FakeTransport()
        inbox = Inbox(
            driver=driver, transport=transport,
            watermark=Watermark(tmp_path / "wm.json"),
            config=InboxConfig(poll_interval_s=0.1, merge_window_ms=1500, stale_after_s=120),
            clock=clock, self_wxid="me", skip_history=False,
            media=media, voice=voice,
        )
        asyncio.run(inbox.run_once())
        return transport

    def test_image_described(self, tmp_path):
        class FakeMedia:
            def describe(self, msg):
                return "一只橘猫趴在键盘上"

        t = self._rich(tmp_path, MessageKind.IMAGE, media=FakeMedia())
        assert "一只橘猫趴在键盘上" in t.delivered[0].text
        assert "<xml>" not in t.delivered[0].text

    def test_image_without_recognizer_still_readable(self, tmp_path):
        class FakeMedia:
            def describe(self, msg):
                return ""

        t = self._rich(tmp_path, MessageKind.IMAGE, media=FakeMedia())
        assert "图片" in t.delivered[0].text
        assert "<xml>" not in t.delivered[0].text

    def test_voice_transcribed(self, tmp_path):
        class FakeVoice:
            def transcribe(self, msg):
                return "今天好累"

        t = self._rich(tmp_path, MessageKind.VOICE, voice=FakeVoice())
        assert "今天好累" in t.delivered[0].text

    def test_voice_without_asr_readable(self, tmp_path):
        class FakeVoice:
            def transcribe(self, msg):
                return ""

        t = self._rich(tmp_path, MessageKind.VOICE, voice=FakeVoice())
        assert "语音" in t.delivered[0].text

    def test_no_services_does_not_crash(self, tmp_path):
        t = self._rich(tmp_path, MessageKind.IMAGE)
        assert len(t.delivered) == 1


class TestMerge:
    def test_consecutive_text_merged(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("m1", 1, "第一句", at=999.0))
        driver.add_message(_msg("m2", 2, "第二句", at=999.5))
        driver.add_message(_msg("m3", 3, "隔了一会儿", at=997.0))
        transport = FakeTransport()
        inbox = _inbox(tmp_path, driver, transport, clock)

        n = asyncio.run(inbox.run_once())

        assert n == 2
        assert transport.delivered[0].text == "第一句\n第二句"
        assert transport.delivered[1].text == "隔了一会儿"


class TestWatermark:
    def test_advances_and_persists(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("m1", 7, "hi", at=999.0))
        transport = FakeTransport()
        inbox = _inbox(tmp_path, driver, transport, clock)

        asyncio.run(inbox.run_once())
        wm_file = tmp_path / "wm.json"
        assert wm_file.exists()

        wm2 = Watermark(wm_file)
        assert wm2.get("c1") == 7

    def test_reset_clears(self, tmp_path):
        wm = Watermark(tmp_path / "wm.json")
        wm.set("c1", 42)
        wm.save(force=True)
        wm.reset("c1")
        assert wm.get("c1") == 0

    def test_deliver_failure_does_not_advance(self, tmp_path):
        clock = FakeClock(start=1000.0)
        driver = FakeDriver(Account(wxid="me", name="me"))
        driver.add_chat(Chat(id="c1", name="c1"))
        driver.add_message(_msg("m1", 9, "hi", at=999.0))

        class BoomTransport(FakeTransport):
            async def deliver(self, message):
                raise RuntimeError("relay down")

        inbox = _inbox(tmp_path, driver, BoomTransport(), clock)
        n = asyncio.run(inbox.run_once())

        assert n == 0
        assert inbox._watermark.get("c1") == 0
