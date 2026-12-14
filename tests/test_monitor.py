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
