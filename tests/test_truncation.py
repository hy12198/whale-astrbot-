"""relay 的「半截回复」检测测试。

覆盖今天修的两个点：
  - 没收到 complete 事件 → 抛异常（不发半句）
  - ask_astrobot 分类重试：连接类 5 次（等重启）、内容类 3 次

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m unittest tests.test_truncation -v
"""

import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(r"D:\whale-astrbot")


def load_relay():
    spec = importlib.util.spec_from_file_location(
        "relay_trunc", ROOT / "whale-relay.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


relay = load_relay()
# 测试不写生产 relay.log（否则 monitor 的失败统计会被测试污染）
relay.log = lambda msg: None


class FakeResp:
    """模拟 requests 的流式响应。"""

    def __init__(self, events, status=200):
        self.status_code = status
        self._events = events
        self.text = ""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_lines(self, decode_unicode=False):
        for ev in self._events:
            yield "data: " + json.dumps(ev, ensure_ascii=False)


class TruncationTest(unittest.TestCase):
    def test_complete_event_accepted(self):
        """正常结束（有 complete）→ 正常返回。"""
        events = [
            {"type": "plain", "chain_type": None, "data": "你好"},
            {"type": "plain", "chain_type": None, "data": "呀"},
            {"type": "complete"},
            {"type": "end"},
        ]
        with patch.object(relay.requests, "post", return_value=FakeResp(events)):
            out = relay._ask_once("在吗", "u", "s")
        self.assertEqual(out, "你好呀")

    def test_missing_complete_raises(self):
        """没有 complete（流被掐断）→ 抛异常，不发半句。"""
        events = [
            {"type": "plain", "chain_type": None, "data": "我说了一半"},
            {"type": "end"},  # 有 end 但没 complete
        ]
        with patch.object(relay.requests, "post", return_value=FakeResp(events)):
            with self.assertRaises(RuntimeError) as ctx:
                relay._ask_once("在吗", "u", "s")
        self.assertIn("truncated", str(ctx.exception))

    def test_reasoning_filtered(self):
        """reasoning / tool 流不进正文。"""
        events = [
            {"type": "plain", "chain_type": "reasoning", "data": "思考中"},
            {"type": "plain", "chain_type": "tool_call", "data": "调工具"},
            {"type": "plain", "chain_type": None, "data": "真正的话"},
            {"type": "complete"},
        ]
        with patch.object(relay.requests, "post", return_value=FakeResp(events)):
            out = relay._ask_once("在吗", "u", "s")
        self.assertEqual(out, "真正的话")


class RetryTest(unittest.TestCase):
    def setUp(self):
        # relay.log 是生产日志：测试跑出来的「转述失败」会混进真实统计，
        # 让 monitor 的失败率变成假的（今天就被污染了 7 条）。
        self.patch_log = patch.object(relay, "log", lambda *_a, **_k: None)
        self.patch_log.start()

    def tearDown(self):
        self.patch_log.stop()

    def test_retries_three_times(self):
        """连续失败 → 试 3 次。"""
        calls = []

        def boom(*a, **kw):
            calls.append(1)
            raise RuntimeError("断连")

        with patch.object(relay, "_ask_once", side_effect=boom), patch.object(
            relay.time, "sleep"
        ):
            with self.assertRaises(RuntimeError):
                relay.ask_astrobot("在吗", "u", "s")
        self.assertEqual(len(calls), 3)

    def test_conn_error_retries_five_times(self):
        """连接类失败（10054）→ AstrBot 可能正在重启，试 5 次（1+4 退避）。"""
        calls = []

        def boom(*a, **kw):
            calls.append(1)
            raise ConnectionResetError(
                10054, "远程主机强迫关闭了一个现有的连接。"
            )

        with patch.object(relay, "_ask_once", side_effect=boom), patch.object(
            relay.time, "sleep"
        ):
            with self.assertRaises(ConnectionResetError):
                relay.ask_astrobot("在吗", "u", "s")
        self.assertEqual(len(calls), 5)

    def test_succeeds_on_second_try(self):
        """第二次成功 → 返回结果，不再重试。"""
        results = [RuntimeError("断连"), "成功了"]

        def flaky(*a, **kw):
            r = results.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        with patch.object(relay, "_ask_once", side_effect=flaky), patch.object(
            relay.time, "sleep"
        ):
            out = relay.ask_astrobot("在吗", "u", "s")
        self.assertEqual(out, "成功了")

    def test_conn_exhausted_writes_alert(self):
        """审计 P1-6：连接类重试耗尽后不能只有 relay.log，要落 ALERT.txt。"""

        def boom(*a, **kw):
            raise ConnectionResetError(10054, "远程主机强迫关闭了一个现有的连接。")

        with patch.object(relay, "_ask_once", side_effect=boom), patch.object(
            relay.time, "sleep"
        ), patch.object(relay, "_alert") as alert:
            with self.assertRaises(ConnectionResetError):
                relay.ask_astrobot("在吗", "u", "s")
        alert.assert_called_once()
        self.assertIn("AstrBot", alert.call_args[0][0])

    def test_content_error_does_not_alert(self):
        """内容类失败不是「AstrBot 不在」，不该发 ALERT。"""

        def boom(*a, **kw):
            raise RuntimeError("stream truncated (no complete event), got 0 chars")

        with patch.object(relay, "_ask_once", side_effect=boom), patch.object(
            relay.time, "sleep"
        ), patch.object(relay, "_alert") as alert:
            with self.assertRaises(RuntimeError):
                relay.ask_astrobot("在吗", "u", "s")
        alert.assert_not_called()

    def test_alert_writes_file(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "ALERT.txt"
            with patch.object(relay, "ALERT_FILE", target):
                relay._alert("测试告警")
            self.assertIn("测试告警", target.read_text(encoding="utf-8"))

    def test_alert_appends_shared_file(self):
        """C-54：ALERT.txt 共用，relay 只能追加，不能盖掉别人的告警。"""
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            target = Path(d) / "ALERT.txt"
            target.write_text("[monitor] 服务不在\n", encoding="utf-8")
            with patch.object(relay, "ALERT_FILE", target):
                relay._alert("测试告警")
            txt = target.read_text(encoding="utf-8")
            self.assertIn("[monitor] 服务不在", txt)
            self.assertIn("测试告警", txt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
