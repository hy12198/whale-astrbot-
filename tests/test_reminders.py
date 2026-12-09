"""relay 提醒状态机测试（纯内存，不碰网络和真实文件）。

覆盖昨天修的三个坑：
  - sending 卡死 3 分钟后回收为 failed
  - 重试 3 次后放弃
  - 过点 5 分钟后标 expired，不补发

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m unittest tests.test_reminders -v
"""

import importlib.util
import json
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(r"D:\whale-astrbot")


def load_relay():
    spec = importlib.util.spec_from_file_location(
        "relay_rem", ROOT / "whale-relay.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


relay = load_relay()


class ReminderStateTest(unittest.TestCase):
    def setUp(self):
        self.items = []
        # 把文件读写换成人造存储，避免碰真实 reminders.json
        self.patch_load = patch.object(
            relay, "_load_reminders", side_effect=lambda: [dict(i) for i in self.items]
        )
        self.patch_save = patch.object(relay, "_save_reminders", side_effect=self._save)
        self.patch_lock = patch.object(relay, "_reminders_lock")
        self.patch_load.start()
        self.patch_save.start()
        mock_lock = self.patch_lock.start()
        mock_lock.__enter__ = lambda *a: None
        mock_lock.__exit__ = lambda *a: None

    def tearDown(self):
        self.patch_load.stop()
        self.patch_save.stop()
        self.patch_lock.stop()

    def _save(self, items):
        self.items = [dict(i) for i in items]

    def _add(self, **kw):
        base = {
            "id": "r1",
            "text": "测试",
            "at": int(time.time() * 1000),
            "status": "pending",
            "createdAt": int(time.time() * 1000),
        }
        base.update(kw)
        self.items.append(base)
        return base

    def test_due_marks_sending(self):
        self._add()
        out = relay._due_reminders()
        self.assertEqual(len(out["items"]), 1)
        self.assertEqual(self.items[0]["status"], "sending")

    def test_expired_over_five_minutes(self):
        """过点超过 5 分钟不补发，标 expired。"""
        old = int(time.time() * 1000) - 10 * 60 * 1000
        self._add(at=old, createdAt=old)
        out = relay._due_reminders()
        self.assertEqual(out["items"], [])
        self.assertEqual(self.items[0]["status"], "expired")

    def test_sending_stuck_recycled(self):
        """sending 卡死 3 分钟以上回收为 failed。"""
        old = int(time.time() * 1000) - 10 * 60 * 1000
        self._add(status="sending", createdAt=old, at=old)
        relay._due_reminders()
        self.assertEqual(self.items[0]["status"], "failed")
        self.assertIn("超时", self.items[0].get("error", ""))

    def test_ack_ok_marks_done(self):
        self._add(status="sending")
        relay._ack_reminder("r1", True)
        self.assertEqual(self.items[0]["status"], "done")

    def test_ack_fail_retries(self):
        self._add(status="sending")
        relay._ack_reminder("r1", False, "微信发送失败")
        self.assertEqual(self.items[0]["status"], "retrying")
        self.assertEqual(self.items[0]["attempts"], 1)

    def test_ack_fail_three_times_gives_up(self):
        self._add(status="sending")
        for _ in range(3):
            self.items[0]["status"] = "sending"
            relay._ack_reminder("r1", False, "微信发送失败")
        self.assertEqual(self.items[0]["status"], "failed")
        self.assertIn("放弃", self.items[0].get("error", ""))

    def test_future_not_due(self):
        self._add(at=int(time.time() * 1000) + 60_000)
        out = relay._due_reminders()
        self.assertEqual(out["items"], [])
        self.assertGreater(out["nextDueAt"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
