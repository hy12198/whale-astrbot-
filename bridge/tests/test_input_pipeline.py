"""M3.5 输入通道单测：编码 / 伪造焦点 / 屏幕外中转 / 输入框。"""

from __future__ import annotations

from bridge.drivers.uia.composer import Composer
from bridge.drivers.uia.encoding import (
    PROBE_TEXT,
    detect_char_mode,
    encode,
    encode_gbk,
    encode_utf16,
)
from bridge.drivers.uia.focus import WM_SETFOCUS, set_focus
from bridge.drivers.uia.parking import WindowRect, park, restore


class TestEncoding:
    def test_utf16_units(self):
        assert encode_utf16("鲸") == [0x9CB8]
        assert encode_utf16("AB") == [0x41, 0x42]

    def test_gbk_bytes(self):
        assert encode_gbk("鲸") == [0xBE, 0xA8]  # GBK: BEA8

    def test_encode_dispatch(self):
        assert encode("A", "utf16") == [0x41]
        assert encode("A", "gbk") == [0x41]

    def test_detect_prefers_matching(self):
        def probe(mode, text):
            return text if mode == "gbk" else "乱码"

        assert detect_char_mode(probe) == "gbk"

    def test_detect_fallback_utf16(self):
        assert detect_char_mode(lambda m, t: "") == "utf16"

    def test_probe_text_is_han(self):
        assert PROBE_TEXT == "鲸"


class TestFocus:
    def test_posts_setfocus_only(self):
        calls = []

        def post(hwnd, msg, wparam, lparam):
            calls.append((hwnd, msg, wparam))

        set_focus(post, 100, control_handle=555)
        assert calls == [(100, WM_SETFOCUS, 555)]


class TestParking:
    def test_park_and_restore(self):
        rect = WindowRect(10, 20, 700, 500)
        moved = []

        def set_pos(x, y):
            moved.append((x, y))

        original = park(lambda: rect, set_pos, screen_width=1920)
        assert moved == [(10 + 1920 + 120, 20)]
        restore(original, set_pos)
        assert moved[-1] == (10, 20)


class TestComposer:
    def test_blank_and_clear(self):
        state = {"v": "草稿"}

        def read():
            return state["v"]

        def write(v):
            state["v"] = v

        c = Composer(read, write)
        assert c.is_blank() is False
        assert c.clear() is True
        assert c.is_blank() is True
