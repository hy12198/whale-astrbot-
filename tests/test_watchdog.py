"""watchdog 判死逻辑测试。

覆盖 2026-12-13 审计里的两条：
  - P0-1：拉起桥接必须带 --mode full（config 被改回 shadow 也不会静默降级）
  - P1-7：判死主依据改成心跳文件；日志静默不再单独判死，
          且「心跳上报失败」证据必须限时（旧记录不能当永久罪证）

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m unittest tests.test_watchdog -v
"""

import importlib.util
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(r"D:\whale-astrbot")


def load_watchdog():
    spec = importlib.util.spec_from_file_location("wd_under_test", ROOT / "watchdog.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wd = load_watchdog()


class WatchdogArgsTest(unittest.TestCase):
    def test_launch_args_include_mode_full(self):
        args = wd.BRIDGE_ARGS
        self.assertIn("--mode", args)
        self.assertEqual(args[args.index("--mode") + 1], "full")

    def test_launch_args_include_config(self):
        self.assertIn("--config", wd.BRIDGE_ARGS)


class BridgeStuckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.hb = self.dir / "hb.json"
        self.log = self.dir / "bridge.log"
        self.log.write_text("", encoding="utf-8")
        self._patches = [
            patch.object(wd, "HB_PATH", self.hb),
            patch.object(wd, "LOG", self.log),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self.tmp.cleanup()

    # ---------- 心跳判据 ----------

    def _write_hb(self, age_s: float, listener=True):
        self.hb.write_text(
            json.dumps({"at": int((time.time() - age_s) * 1000), "listener": listener}),
            encoding="utf-8",
        )

    def test_fresh_heartbeat_is_alive(self):
        self._write_hb(10)
        stuck, why = wd._bridge_stuck(age=3600)  # 日志极旧也不判死
        self.assertFalse(stuck, why)

    def test_fresh_heartbeat_but_dead_listener(self):
        self._write_hb(10, listener=False)
        stuck, why = wd._bridge_stuck(age=10)
        self.assertTrue(stuck)
        self.assertIn("listener", why)

    def test_stale_heartbeat_but_under_stall_threshold(self):
        self._write_hb(wd.HB_STALL_S - 50)
        stuck, why = wd._bridge_stuck(age=10)
        self.assertFalse(stuck, why)
        self.assertIn("偏旧", why)

    def test_heartbeat_over_stall_threshold_is_dead(self):
        self._write_hb(wd.HB_STALL_S + 60)
        stuck, why = wd._bridge_stuck(age=10)
        self.assertTrue(stuck)
        self.assertIn("没更新", why)

    def test_corrupt_heartbeat_falls_back_to_log(self):
        self.hb.write_text("{not json", encoding="utf-8")
        self.log.write_text("x\n", encoding="utf-8")
        stuck, _ = wd._bridge_stuck(age=wd.STALL_SECONDS + 10)
        self.assertFalse(stuck)  # 无证据，不杀

    # ---------- 日志兜底（心跳文件缺失时） ----------

    def _append_fail(self, minutes_ago: float):
        ts = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime(time.time() - minutes_ago * 60)
        )
        with self.log.open("a", encoding="utf-8") as f:
            f.write(f"{ts} [bridge] [WARNING] 心跳上报失败：timeout\n")

    def test_no_heartbeat_file_quiet_log_is_alive(self):
        stuck, _ = wd._bridge_stuck(age=wd.STALL_SECONDS - 10)
        self.assertFalse(stuck)

    def test_no_heartbeat_file_old_log_but_no_failure_evidence(self):
        stuck, why = wd._bridge_stuck(age=wd.STALL_SECONDS + 60)
        self.assertFalse(stuck, why)

    def test_old_failure_evidence_does_not_convict(self):
        """昨天的心跳失败不能变成永久罪证（老代码就是这么误杀的）。"""
        self._append_fail(minutes_ago=wd.FAIL_EVIDENCE_MIN + 120)
        stuck, why = wd._bridge_stuck(age=wd.STALL_SECONDS + 60)
        self.assertFalse(stuck, why)

    def test_recent_failure_evidence_convicts(self):
        self._append_fail(minutes_ago=1)
        stuck, why = wd._bridge_stuck(age=wd.STALL_SECONDS + 60)
        self.assertTrue(stuck, why)
        self.assertIn("失败", why)


class AstrBotBootRaceTest(unittest.TestCase):
    """2026-12-21 开机：start-all 先拉起 AstrBot，watchdog 看到端口还没开又拉一个。"""

    def test_skips_spawn_when_process_is_starting(self):
        with patch.object(wd, "port_up", return_value=False), patch.object(
            wd, "astrbot_pids", return_value=[18000]
        ), patch.object(wd, "spawn") as spawn:
            msg = wd.ensure_astrbot()
        self.assertIn("跳过拉起", msg)
        spawn.assert_not_called()

    def test_spawns_when_no_process_and_port_down(self):
        with patch.object(wd, "port_up", return_value=False), patch.object(
            wd, "astrbot_pids", return_value=[]
        ), patch.object(wd, "spawn") as spawn:
            msg = wd.ensure_astrbot()
        self.assertIn("拉起", msg)
        spawn.assert_called_once()

    def test_ok_when_port_up(self):
        with patch.object(wd, "port_up", return_value=True), patch.object(
            wd, "spawn"
        ) as spawn:
            self.assertEqual(wd.ensure_astrbot(), "AstrBot 正常")
            spawn.assert_not_called()


if __name__ == "__main__":
    unittest.main()
