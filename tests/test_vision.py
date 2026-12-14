"""relay 视觉接口的测试。

覆盖今天修的 /api/vision：
  - 空图 → 返回空串（不崩）
  - 找不到 key → 返回空串（不崩）
  - 正常图 → 返回模型描述

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m unittest tests.test_vision -v
"""

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(r"D:\whale-astrbot")


def load_relay():
    spec = importlib.util.spec_from_file_location(
        "relay_vision", ROOT / "whale-relay.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


relay = load_relay()


class FakeHandler:
    """模拟 BaseHTTPRequestHandler 的最小接口。"""

    def __init__(self, body):
        self._body_data = body
        self.headers = {"Content-Length": str(len(str(body)))}
        self.sent = []

    def _body(self):
        return self._body_data

    def _json(self, obj, status=200):
        self.sent.append(obj)

    def log_message(self, *a):
        pass


# 把真实方法挂到假 handler 上
FakeHandler.api_vision = relay.Handler.api_vision


class VisionTest(unittest.TestCase):
    def setUp(self):
        self.patch_log = patch.object(relay, "log", lambda *_a, **_k: None)
        self.patch_log.start()

    def tearDown(self):
        self.patch_log.stop()

    def test_empty_image_returns_empty(self):
        h = FakeHandler({"image": ""})
        h.api_vision()
        self.assertEqual(h.sent[0]["text"], "")

    def test_no_provider_returns_hint(self):
        """没有能看图的模型时，要明说「我看不了」，不能装作识别过。"""
        h = FakeHandler({"image": "abc", "mime": "image/png"})
        with patch.object(relay, "_vision_resolve", return_value=("", "", "")):
            h.api_vision()
        self.assertIn("没有能看图的模型", h.sent[0]["text"])
        self.assertEqual(h.sent[0].get("reason"), "no_vision_provider")

    def test_success_returns_text(self):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "choices": [{"message": {"content": "一只橘猫趴在键盘上"}}]
        }
        h = FakeHandler({"image": "abc", "mime": "image/png", "prompt": "看图"})
        with patch.object(relay, "_vision_resolve", return_value=("https://x/v1", "vm", "sk-x")), patch.object(
            relay.requests, "post", return_value=resp
        ):
            h.api_vision()
        self.assertEqual(h.sent[0]["text"], "一只橘猫趴在键盘上")

    def test_api_error_returns_empty(self):
        """接口报错也不能崩，返回空串让桥接当没识别出来。"""
        h = FakeHandler({"image": "abc"})
        with patch.object(relay, "_vision_resolve", return_value=("https://x/v1", "vm", "sk-x")), patch.object(
            relay.requests, "post", side_effect=RuntimeError("网络炸了")
        ):
            h.api_vision()
        self.assertEqual(h.sent[0]["text"], "")

    def test_response_without_choices_does_not_raise(self):
        """审计 P0-3：视觉服务返回错误结构时，不能 KeyError 吞掉原因。"""
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"error": {"message": "model not found"}}
        h = FakeHandler({"image": "abc", "mime": "image/png"})
        with patch.object(relay, "_vision_resolve", return_value=("https://x/v1", "vm", "sk-x")), patch.object(
            relay.requests, "post", return_value=resp
        ):
            h.api_vision()  # 不抛异常
        self.assertEqual(h.sent[0]["text"], "")

    def test_http_500_returns_empty(self):
        resp = MagicMock()
        resp.status_code = 500
        resp.text = '{"error":"boom"'
        resp.json.side_effect = ValueError("not json")
        h = FakeHandler({"image": "abc"})
        with patch.object(relay, "_vision_resolve", return_value=("https://x/v1", "vm", "sk-x")), patch.object(
            relay.requests, "post", return_value=resp
        ):
            h.api_vision()
        self.assertEqual(h.sent[0]["text"], "")

    def test_non_json_response_returns_empty(self):
        resp = MagicMock()
        resp.status_code = 200
        resp.text = "<html>502 Bad Gateway</html>"
        resp.json.side_effect = ValueError("not json")
        h = FakeHandler({"image": "abc"})
        with patch.object(relay, "_vision_resolve", return_value=("https://x/v1", "vm", "sk-x")), patch.object(
            relay.requests, "post", return_value=resp
        ):
            h.api_vision()
        self.assertEqual(h.sent[0]["text"], "")

    def test_empty_content_returns_empty(self):
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {"choices": [{"message": {"content": None}}]}
        h = FakeHandler({"image": "abc"})
        with patch.object(relay, "_vision_resolve", return_value=("https://x/v1", "vm", "sk-x")), patch.object(
            relay.requests, "post", return_value=resp
        ):
            h.api_vision()
        self.assertEqual(h.sent[0]["text"], "")


class VisionKeyTest(unittest.TestCase):
    def test_picks_image_provider_key(self):
        """从 AstrBot 配置里挑支持 image 的 provider 的 key。"""
        cfg = {
            "provider": [
                {"provider_source_id": "text-only", "modalities": ["text"], "model": "t"},
                {
                    "provider_source_id": "vision-one",
                    "modalities": ["text", "image"],
                    "model": "vl-1",
                },
            ],
            "provider_sources": [
                {"id": "text-only", "key": ["sk-text"], "api_base": "https://t/v1"},
                {
                    "id": "vision-one",
                    "key": ["sk-vision"],
                    "api_base": "https://vl.example/v1",
                },
            ],
        }
        import json
        import tempfile

        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        ) as f:
            json.dump(cfg, f)
            path = f.name
        with patch.object(relay, "ASTRBOT_CFG", Path(path)):
            base, model, key = relay._vision_resolve()
        self.assertEqual(key, "sk-vision")
        self.assertEqual(model, "vl-1")
        self.assertEqual(base, "https://vl.example/v1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
