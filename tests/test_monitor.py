"""monitor 的告警判据（任务书 D5）。"""

import importlib.util
import unittest
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")


def load_monitor():
    spec = importlib.util.spec_from_file_location("monitor_under_test", ROOT / "monitor.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


monitor = load_monitor()


class TestAlertOwnership(unittest.TestCase):
    """C-54：monitor 恢复时只清自己的告警，不删其它来源的 ALERT.txt 内容。"""

    def test_does_not_clear_other_sources(self):
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ALERT.txt"
            p.write_text(
                "[2026-12-22 03:00:00] 每日 git 备份失败：push 失败\n",
                encoding="utf-8",
            )
            old = monitor.ALERT
            monitor.ALERT = p
            try:
                with patch.object(monitor.subprocess, "run"):
                    monitor.raise_alert("服务不在：relay")
                self.assertIn("[monitor]", p.read_text(encoding="utf-8"))
                monitor.clear_own_alert()
                txt = p.read_text(encoding="utf-8")
                self.assertIn("每日 git 备份失败", txt)
                self.assertNotIn("[monitor]", txt)
            finally:
                monitor.ALERT = old

    def test_clears_only_own_line(self):
        import tempfile
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ALERT.txt"
            old = monitor.ALERT
            monitor.ALERT = p
            try:
                with patch.object(monitor.subprocess, "run"):
                    monitor.raise_alert("消息失败偏多：今天失败 3/10 条")
                monitor.clear_own_alert()
                self.assertFalse(p.exists())
            finally:
                monitor.ALERT = old


class TestDownUnits(unittest.TestCase):
    def test_all_up(self):
        self.assertEqual(monitor.down_units(True, True, True), [])

    def test_bridge_down_is_reported(self):
        # D5 的核心：bridge 挂了以前完全不告警
        self.assertEqual(monitor.down_units(True, True, False), ["bridge"])

    def test_multiple_down(self):
        self.assertEqual(monitor.down_units(False, True, False), ["relay", "bridge"])

    def test_astrbot_down(self):
        self.assertEqual(monitor.down_units(True, False, True), ["astrbot"])


if __name__ == "__main__":
    unittest.main()
