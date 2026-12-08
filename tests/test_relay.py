"""relay 核心逻辑测试（不依赖 AstrBot，不需要网络）。

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m unittest tests.test_relay -v
"""

import importlib.util
import unittest
from pathlib import Path

RELAY = Path(r"D:\whale-astrbot\whale-relay.py")


def load_relay():
    spec = importlib.util.spec_from_file_location("whale_relay", RELAY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # 只执行模块级定义，不会启动服务器
    return mod


relay = load_relay()


class TestWindow(unittest.TestCase):
    def test_parse_window_ok(self):
        self.assertEqual(relay._parse_window("09:00-12:00"), (540, 720))

    def test_parse_window_cross_day(self):
        # 跨天窗口用 start > end 表示（_in_windows 里有专门分支处理）
        start, end = relay._parse_window("22:00-02:00")
        self.assertGreater(start, end)
        self.assertEqual(start, 1320)
        self.assertEqual(end, 120)

    def test_parse_window_bad(self):
        self.assertIsNone(relay._parse_window("abc"))
        self.assertIsNone(relay._parse_window("25:00-26:00"))


class TestInWindows(unittest.TestCase):
    def test_inside(self):
        self.assertTrue(relay._in_windows(600, [(540, 720)]))

    def test_outside(self):
        self.assertFalse(relay._in_windows(800, [(540, 720)]))

    def test_empty(self):
        self.assertFalse(relay._in_windows(600, []))


class TestStickerMark(unittest.TestCase):
    def test_match(self):
        m = relay.STICKER_MARK.search("今天好累 [[sticker:无语]] 真的")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "无语")

    def test_match_with_space(self):
        m = relay.STICKER_MARK.search("[[sticker: 开心 ]]")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "开心")

    def test_no_mark(self):
        self.assertIsNone(relay.STICKER_MARK.search("没有标记"))

    def test_strip(self):
        text = relay.STICKER_STRIP.sub("", "今天好累 [[sticker:无语]] 真的")
        self.assertNotIn("sticker", text)
        self.assertIn("今天好累", text)


class TestCareDue(unittest.TestCase):
    def test_no_due_when_already_sent(self):
        # 今天已经发过（sent_today >= maxPerDay）→ 不该再发
        due = relay._care_due(0, 99)
        self.assertFalse(due.get("due"))

    def test_due_when_never_sent(self):
        due = relay._care_due(0, 0)
        # 是否 due 取决于当前时间窗口，至少结构要对
        self.assertIn("due", due)


if __name__ == "__main__":
    unittest.main(verbosity=2)
