"""多源检索 + 预算制 + 诚实失败（提示词·工具箱 阶段 1）。"""

import asyncio
import importlib.util
import socket
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_search" / "main.py"


def _stub_astrbot():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = object
    event.filter = _Filter()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = object
    pkg.api = api
    for name, mod in {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider,
    }.items():
        sys.modules.setdefault(name, mod)


def load_plugin():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("search_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


search = load_plugin()


def _items(*urls, snippet="", title="t"):
    return [
        {"title": title, "url": u, "snippet": snippet}
        for u in urls
    ]


class SearchMultiTest(unittest.TestCase):
    def test_collects_from_multiple_sources_and_records_attempts(self):
        def ok_src(_q):
            return {"ok": True, "items": _items("https://a.com/1", "https://a.com/2")}

        def bad_src(_q):
            return {"ok": False, "items": [], "error": "验证码"}

        with patch.object(search, "SOURCES", (("ddg", bad_src), ("bing", ok_src))):
            res = search.search_multi("无名 技能", budget=4)

        self.assertTrue(res["ok"])
        self.assertEqual(len(res["items"]), 2)
        self.assertEqual([a["source"] for a in res["attempts"]], ["ddg", "bing"])
        self.assertFalse(res["attempts"][0]["ok"])
        self.assertIn("验证码", res["attempts"][0]["error"])

    def test_dedupes_same_url(self):
        def src(_q):
            return {"ok": True, "items": _items("https://a.com/1", "https://a.com/1")}

        with patch.object(search, "SOURCES", (("s", src),)):
            res = search.search_multi("x", budget=2)
        self.assertEqual(len(res["items"]), 1)

    def test_source_exception_is_recorded_not_raised(self):
        def boom(_q):
            raise RuntimeError("网络炸了")

        with patch.object(search, "SOURCES", (("s", boom),)):
            res = search.search_multi("x", budget=2)
        self.assertFalse(res["ok"])
        self.assertEqual(res["attempts"][0]["error"], "RuntimeError")

    def test_budget_limits_number_of_sources(self):
        calls = []

        def src(_q):
            calls.append(1)
            return {"ok": True, "items": []}

        with patch.object(search, "SOURCES", tuple((f"s{i}", src) for i in range(6))):
            search.search_multi("x", budget=2)
        self.assertEqual(len(calls), 2)


class CrossValidateTest(unittest.TestCase):
    def test_same_number_on_two_domains_is_confirmed(self):
        items = [
            {"title": "无名 大招 25 秒", "url": "https://a.com/x", "snippet": "冷却 25 秒"},
            {"title": "静默行动 25 秒", "url": "https://b.com/y", "snippet": "持续 25 秒"},
        ]
        confirmed, _ = search._cross_validate(items)
        self.assertTrue(any("25" in c["fact"] for c in confirmed))

    def test_single_domain_is_not_confirmed(self):
        items = [
            {"title": "25 秒", "url": "https://a.com/1", "snippet": ""},
            {"title": "25 秒", "url": "https://a.com/2", "snippet": ""},
        ]
        confirmed, _ = search._cross_validate(items)
        self.assertEqual(confirmed, [])


class ReportTest(unittest.TestCase):
    def test_failure_report_lists_attempts(self):
        res = {
            "ok": False,
            "query": "不存在的东西",
            "attempts": [
                {"source": "ddg", "ok": False, "n": 0, "ms": 10, "error": "验证码"},
                {"source": "bing", "ok": True, "n": 2, "ms": 20, "error": ""},
            ],
            "items": [],
        }
        text = search.format_report(res)
        self.assertIn("我走了这些路", text)
        self.assertIn("ddg", text)
        self.assertIn("验证码", text)
        self.assertIn("没拿到结果", text)

    def test_success_report_warns_when_unconfirmed(self):
        res = {
            "ok": True,
            "query": "x",
            "attempts": [{"source": "bing", "ok": True, "n": 1, "ms": 5, "error": ""}],
            "items": [{"title": "t", "url": "https://a.com/1", "snippet": "s"}],
        }
        text = search.format_report(res)
        self.assertIn("未证实", text)


class VariantsTest(unittest.TestCase):
    def test_strips_question_tail(self):
        vs = search._variants("无名的大招持续多久？")
        self.assertEqual(vs[0], "无名的大招持续多久？")
        self.assertTrue(any("多久" not in v for v in vs[1:]) or len(vs) == 1)

    def test_adds_plain_without_quotes(self):
        vs = search._variants("“静默行动” 冷却")
        self.assertTrue(any("“" not in v for v in vs))


class BudgetTest(unittest.TestCase):
    def _event(self, msg_id="m1", umo="webchat:private:u1"):
        return types.SimpleNamespace(
            unified_msg_origin=umo,
            message_obj=types.SimpleNamespace(message_id=msg_id),
        )

    def test_budget_decreases_and_blocks(self):
        search._BUDGET.clear()
        ev = self._event()
        self.assertEqual(search._budget_left(ev), search.SEARCH_BUDGET)
        self.assertTrue(search._consume_budget(ev, 5))
        self.assertEqual(search._budget_left(ev), search.SEARCH_BUDGET - 5)
        self.assertFalse(search._consume_budget(ev, search.SEARCH_BUDGET))

    def test_new_turn_resets_budget(self):
        search._BUDGET.clear()
        ev1 = self._event(msg_id="m1")
        search._consume_budget(ev1, search.SEARCH_BUDGET)
        self.assertEqual(search._budget_left(ev1), 0)
        ev2 = self._event(msg_id="m2")
        self.assertEqual(search._budget_left(ev2), search.SEARCH_BUDGET)


class InjectGateTest(unittest.TestCase):
    def test_group_rule_injection_is_skipped(self):
        ev = types.SimpleNamespace(
            unified_msg_origin="webchat:GroupMessage:webchat!group:1",
            get_sender_id=lambda: search.MASTER_WXID,
        )
        req = types.SimpleNamespace(system_prompt="SYS")
        asyncio.run(search.Main.__new__(search.Main).inject_rule(ev, req))
        self.assertEqual(req.system_prompt, "SYS")


class UrlGuardTest(unittest.TestCase):
    """C-51：SSRF —— 域名要解析后校验，重定向要逐跳重新校验。"""

    def _addrinfo(self, *ips):
        return [
            (
                socket.AF_INET if ":" not in ip else socket.AF_INET6,
                socket.SOCK_STREAM,
                6,
                "",
                (ip, 0) if ":" not in ip else (ip, 0, 0, 0),
            )
            for ip in ips
        ]

    def test_trailing_dot_localhost_rejected(self):
        with patch.object(search.socket, "getaddrinfo") as gai:
            self.assertFalse(search._safe_url("http://localhost./"))
            self.assertFalse(search._safe_url("http://LOCALHOST./"))
        gai.assert_not_called()

    def test_domain_resolving_to_loopback_rejected(self):
        with patch.object(
            search.socket, "getaddrinfo", return_value=self._addrinfo("127.0.0.1")
        ):
            self.assertFalse(search._safe_url("http://127.0.0.1.nip.io/"))

    def test_domain_resolving_to_private_rejected(self):
        with patch.object(
            search.socket, "getaddrinfo", return_value=self._addrinfo("10.0.0.5")
        ):
            self.assertFalse(search._safe_url("http://intranet.example/"))

    def test_any_private_resolution_rejects(self):
        with patch.object(
            search.socket,
            "getaddrinfo",
            return_value=self._addrinfo("93.184.216.34", "192.168.1.2"),
        ):
            self.assertFalse(search._safe_url("http://dual.example/"))

    def test_public_domain_allowed(self):
        with patch.object(
            search.socket, "getaddrinfo", return_value=self._addrinfo("93.184.216.34")
        ):
            self.assertTrue(search._safe_url("https://example.com/page"))

    def test_read_url_refuses_redirect_to_loopback(self):
        class Resp:
            status_code = 302
            headers = {"Location": "http://127.0.0.1:6185/"}

        calls = []

        def fake_get(url, **kwargs):
            calls.append((url, kwargs.get("allow_redirects")))
            return Resp()

        with patch.object(
            search.socket, "getaddrinfo", return_value=self._addrinfo("93.184.216.34")
        ), patch.object(search.requests, "get", side_effect=fake_get):
            out = search.read_url("https://example.com/redirect")
        self.assertFalse(out["ok"])
        self.assertIn("不允许", out["error"])
        # 只发了第一跳；302 之后那跳在校验阶段就被拒，绝不发出去
        self.assertEqual(len(calls), 1)
        self.assertFalse(calls[0][1])

    def test_read_url_follows_public_redirect(self):
        class Resp:
            def __init__(self, code, headers=None, text=""):
                self.status_code = code
                self.headers = headers or {}
                self.text = text
                self.content = text.encode("utf-8")
                self.encoding = "utf-8"
                self.apparent_encoding = "utf-8"

        def fake_get(url, **kwargs):
            self.assertEqual(kwargs.get("allow_redirects"), False)
            if url.endswith("/old"):
                return Resp(301, {"Location": "https://example.com/new"})
            return Resp(200, text="<p>这是一段足够长的正文内容，用来满足提取规则。</p>")

        with patch.object(
            search.socket, "getaddrinfo", return_value=self._addrinfo("93.184.216.34")
        ), patch.object(search.requests, "get", side_effect=fake_get):
            out = search.read_url("https://example.com/old")
        self.assertTrue(out["ok"])
        self.assertIn("足够长", out["text"])


if __name__ == "__main__":
    unittest.main()
