"""M3 骨架测试：窗口定位与键盘输入（都可注入，不需要 pywin32）。"""

from __future__ import annotations

from bridge.drivers.uia.input import press_enter, type_units
from bridge.drivers.uia.window import find_main_windows


class TestFindWindow:
    def test_matches_main_class(self):
        classes = {1: "mmui::MainWindow", 2: "Notepad", 3: "WeChatMainWndForPC"}

        def enum(cb, _):
            for hwnd in classes:
                cb(hwnd, None)

        def get_class(hwnd):
            return classes[hwnd]

        def get_title(hwnd):
            return "微信"

        assert find_main_windows(enum, get_class, get_title) == [1, 3]

    def test_empty(self):
        def enum(cb, _):
            cb(1, None)

        def get_class(hwnd):
            return "Notepad"

        def get_title(hwnd):
            return "记事本"

        assert find_main_windows(enum, get_class, get_title) == []


class TestTypeUnits:
    def test_posts_each_char(self):
        calls = []

        def post(hwnd, msg, wparam, lparam):
            calls.append((hwnd, msg, chr(wparam)))

        n = type_units(post, 100, "ab", char_gap_s=0)
        assert n == 2
        assert [c[2] for c in calls] == ["a", "b"]

    def test_newline_becomes_space(self):
        calls = []

        def post(hwnd, msg, wparam, lparam):
            calls.append(chr(wparam))

        type_units(post, 100, "a\nb", char_gap_s=0)
        assert calls == ["a", " ", "b"]

    def test_enter(self):
        calls = []

        def post(hwnd, msg, wparam, lparam):
            calls.append(msg)

        press_enter(post, 100)
        assert calls == [0x0100, 0x0101]
