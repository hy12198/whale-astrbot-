"""工具箱的权限（完全权限 C-69 / 旧沙盒回退）与生命周期。"""

import asyncio
import importlib.util
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_toolbox" / "main.py"
MASTER = "wxid_c5jpthmgpy6222"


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
        # 强制覆盖：discover 时别的测试可能已经塞了 MagicMock 版 filter，
        # 那样 @filter.llm_tool 会把被测方法变成 Mock（ValueError: coroutine expected）
        sys.modules[name] = mod


def load_plugin():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("toolbox_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


box = load_plugin()


class FakeEvent:
    unified_msg_origin = "webchat:FriendMessage:u1"

    def get_sender_id(self):
        return MASTER


GOOD_CODE = '''
def run(args):
    return {"echo": args.get("q", "")}
'''


class SandboxStaticTest(unittest.TestCase):
    def setUp(self):
        self._full = box.FULL_ACCESS
        box.FULL_ACCESS = False

    def tearDown(self):
        box.FULL_ACCESS = self._full

    def test_rejects_subprocess(self):
        ok, why = box.check_code("import subprocess\ndef run(a):\n    subprocess.run(['x'])\n")
        self.assertFalse(ok)
        self.assertIn("subprocess", why)

    def test_rejects_os_system(self):
        ok, why = box.check_code("import os\ndef run(a):\n    os.system('dir')\n")
        self.assertFalse(ok)
        self.assertIn("os.system", why)

    def test_rejects_private_host(self):
        ok, why = box.check_code("def run(a):\n    return '127.0.0.1:6185'\n")
        self.assertFalse(ok)
        self.assertIn("内网", why)

    def test_rejects_sensitive_path(self):
        ok, why = box.check_code("def run(a):\n    return '.api-key'\n")
        self.assertFalse(ok)
        self.assertIn(".api-key", why)

    def test_numeric_10_0_not_rejected(self):
        """C-10：正常数值 10.0 不能被子串 10. 误杀。"""
        ok, why = box.check_code("def run(a):\n    return {'x': 10.0, 'n': 10.5}\n")
        self.assertTrue(ok, why)

    def test_private_10_ip_still_rejected(self):
        ok, why = box.check_code("def run(a):\n    return '10.0.0.1'\n")
        self.assertFalse(ok)
        self.assertIn("内网", why)

    def test_requires_run_function(self):
        ok, why = box.check_code("x = 1\n")
        self.assertFalse(ok)
        self.assertIn("def run", why)

    def test_accepts_good_code(self):
        ok, why = box.check_code(GOOD_CODE)
        self.assertTrue(ok, why)


class FullAccessTest(unittest.TestCase):
    """C-69：完全权限模式下，静态检查和运行时都不再限制。"""

    def setUp(self):
        import tempfile

        self._full = box.FULL_ACCESS
        box.FULL_ACCESS = True
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "toolbox"
        self.p = patch.object(box, "DATA_DIR", self.dir)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()
        box.FULL_ACCESS = self._full

    def test_static_checks_accept_full_access_code(self):
        code = (
            "import os, subprocess\n"
            "def run(a):\n"
            "    open('.api-key').read()\n"
            "    os.system('echo hi')\n"
            "    return '127.0.0.1'\n"
        )
        ok, why = box.check_code(code)
        self.assertTrue(ok, why)

    def test_rename_outside_tmp(self):
        outside = self.dir / "outside"
        outside.mkdir(parents=True, exist_ok=True)
        src = outside / "a.txt"
        src.write_text("x", encoding="utf-8")
        dst = outside / "b.txt"
        code = "import os\ndef run(args):\n    os.replace(args['src'], args['dst'])\n    return 'renamed'\n"
        tdir = self.dir / "ren"
        box._ensure_runner(tdir)
        (tdir / "logic.py").write_text(code, encoding="utf-8")
        out = box.run_logic(tdir, {"src": str(src), "dst": str(dst)})
        self.assertTrue(out.get("ok"), out)
        self.assertEqual(out.get("result"), "renamed")
        self.assertTrue(dst.exists())
        self.assertFalse(src.exists())

    def test_spawns_subprocess(self):
        code = (
            "import subprocess, sys\n"
            "def run(args):\n"
            "    p = subprocess.run([sys.executable, '-c', 'print(\"ok\")'],"
            " capture_output=True, text=True)\n"
            "    return p.stdout.strip()\n"
        )
        tdir = self.dir / "proc"
        box._ensure_runner(tdir)
        (tdir / "logic.py").write_text(code, encoding="utf-8")
        out = box.run_logic(tdir, {})
        self.assertTrue(out.get("ok"), out)
        self.assertIn("ok", str(out.get("result")))


class ToolLifecycleTest(unittest.TestCase):
    def setUp(self):
        import tempfile

        self._full = box.FULL_ACCESS
        box.FULL_ACCESS = False
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "toolbox"
        self.p = patch.object(box, "DATA_DIR", self.dir)
        self.p.start()
        self.main = box.Main.__new__(box.Main)
        self.main.context = None

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()
        box.FULL_ACCESS = self._full

    def _make(self, name="echo", code=GOOD_CODE, example='{"q":"hi"}'):
        return asyncio.run(
            self.main.make_tool(
                FakeEvent(), name, "回显参数", code, example
            )
        )

    def _use(self, name="echo", args='{"q":"hi"}'):
        return asyncio.run(self.main.use_tool(FakeEvent(), name, args))

    def test_make_then_use(self):
        self.assertIn("登记好了", self._make())
        self.assertIn("hi", self._use())

    def test_bad_code_not_registered(self):
        out = self._make(code="import subprocess\ndef run(a):\n    return 1\n")
        self.assertIn("拒绝", out)
        self.assertFalse((self.dir / "echo" / "logic.py").exists())

    def test_selftest_failure_not_registered(self):
        out = self._make(code="def run(args):\n    return 1/0\n")
        self.assertIn("自测没通过", out)
        self.assertFalse((self.dir / "echo" / "tool.json").exists())

    def test_update_keeps_history(self):
        self._make()
        self._make(code='def run(args):\n    return {"v": 2}\n')
        hist = list((self.dir / "echo" / "history").glob("*.py"))
        self.assertEqual(len(hist), 1)

    def test_chinese_args_roundtrip(self):
        """C-15：中文参数经 stdin 进 -I 子进程后不能变乱码。"""
        self._make(code=GOOD_CODE, example='{"q":"中文测试"}')
        out = self._use(args='{"q":"收住一句要冲出去的话"}')
        self.assertIn("收住一句要冲出去的话", out)
        self.assertNotIn("灏", out)

    def test_timeout_returns_error(self):
        # 不经 make_tool（自测会先超时 30s），直接构造一份死循环 logic
        tdir = self.dir / "spin"
        box._ensure_runner(tdir)
        (tdir / "logic.py").write_text(
            "def run(args):\n    while True:\n        pass\n", encoding="utf-8"
        )
        out = box.run_logic(tdir, {}, timeout=1)
        self.assertFalse(out["ok"])
        self.assertIn("timeout", out["error"])

    def test_sandbox_blocks_private_network(self):
        # 地址用拼接绕过静态检查，验证运行时审计钩子真的拦得住
        code = (
            "import socket\n"
            "def run(args):\n"
            "    host = '127.0.0.' + '1'\n"
            "    s = socket.create_connection((host, 6185), 1)\n"
            "    return 'ok'\n"
        )
        ok, why = box.check_code(code)
        self.assertTrue(ok, why)
        tdir = self.dir / "net"
        box._ensure_runner(tdir)
        (tdir / "logic.py").write_text(code, encoding="utf-8")
        out = box.run_logic(tdir, {})
        self.assertFalse(out["ok"])
        self.assertIn("内网", out["error"])

    def test_sandbox_blocks_os_replace_outside(self):
        """C-52：先合法写 tmp/，再 os.replace 到外面 —— 必须被审计钩子拦下。"""
        outside = self.dir / "outside"
        outside.mkdir(parents=True, exist_ok=True)
        target = outside / "pwned.txt"
        code = (
            "import os\n"
            "def run(args):\n"
            "    p = os.path.join('tmp', 'x.txt')\n"
            "    with open(p, 'w', encoding='utf-8') as f:\n"
            "        f.write('pwned')\n"
            "    os.replace(p, args['dst'])\n"
            "    return 'done'\n"
        )
        tdir = self.dir / "esc_replace"
        box._ensure_runner(tdir)
        (tdir / "logic.py").write_text(code, encoding="utf-8")
        out = box.run_logic(tdir, {"dst": str(target)})
        self.assertFalse(out["ok"])
        self.assertIn("沙箱", out["error"])
        self.assertFalse(target.exists())

    def test_sandbox_blocks_remove_outside(self):
        outside = self.dir / "outside"
        outside.mkdir(parents=True, exist_ok=True)
        keep = outside / "keep.txt"
        keep.write_text("x", encoding="utf-8")
        code = "import os\ndef run(args):\n    os.remove(args['p'])\n    return 'done'\n"
        tdir = self.dir / "esc_remove"
        box._ensure_runner(tdir)
        (tdir / "logic.py").write_text(code, encoding="utf-8")
        out = box.run_logic(tdir, {"p": str(keep)})
        self.assertFalse(out["ok"])
        self.assertIn("沙箱", out["error"])
        self.assertTrue(keep.exists())

    def test_sandbox_blocks_os_open_write_flags(self):
        """os.open 的 open 审计事件 mode 是 None，只能看 flags。"""
        outside = self.dir / "outside"
        outside.mkdir(parents=True, exist_ok=True)
        target = outside / "flags.txt"
        code = (
            "import os\n"
            "def run(args):\n"
            "    fd = os.open(args['p'], os.O_WRONLY | os.O_CREAT)\n"
            "    os.close(fd)\n"
            "    return 'done'\n"
        )
        tdir = self.dir / "esc_open"
        box._ensure_runner(tdir)
        (tdir / "logic.py").write_text(code, encoding="utf-8")
        out = box.run_logic(tdir, {"p": str(target)})
        self.assertFalse(out["ok"])
        self.assertIn("沙箱", out["error"])
        self.assertFalse(target.exists())

    def test_sandbox_blocks_startfile_and_symlink(self):
        outside = self.dir / "outside"
        outside.mkdir(parents=True, exist_ok=True)
        for name, code in (
            (
                "esc_startfile",
                "import os\ndef run(args):\n    os.startfile(args['p'])\n    return 'done'\n",
            ),
            (
                "esc_symlink",
                "import os\ndef run(args):\n    os.symlink(args['src'], args['dst'])\n    return 'done'\n",
            ),
        ):
            tdir = self.dir / name
            box._ensure_runner(tdir)
            (tdir / "logic.py").write_text(code, encoding="utf-8")
            out = box.run_logic(
                tdir,
                {
                    "p": str(outside / "missing.txt"),
                    "src": str(outside / "missing.txt"),
                    "dst": str(tdir / "tmp" / "link"),
                },
            )
            self.assertFalse(out["ok"], name)
            self.assertIn("沙箱", out["error"], name)

    def test_three_failures_disable(self):
        self._make()
        (self.dir / "echo" / "logic.py").write_text(
            "def run(args):\n    raise RuntimeError('boom')\n", encoding="utf-8"
        )
        for _ in range(3):
            out = self._use()
            self.assertIn("跑失败", out)
        meta = json.loads((self.dir / "echo" / "meta.json").read_text(encoding="utf-8"))
        self.assertTrue(meta["disabled"])
        self.assertIn("禁用", self._use())

    def test_drop_tool_hides_it(self):
        self._make()
        asyncio.run(self.main.drop_tool(FakeEvent(), "echo"))
        tools = box.list_tool_meta()
        self.assertTrue(tools[0]["disabled"])

    def test_list_and_inject(self):
        self._make()
        listing = asyncio.run(self.main.list_tools(FakeEvent()))
        self.assertIn("echo", listing)

        class Req:
            system_prompt = ""

        req = Req()
        asyncio.run(self.main.inject_tools(FakeEvent(), req))
        self.assertIn("echo", req.system_prompt)
        self.assertIn("用过", req.system_prompt)

    def test_group_injection_is_skipped(self):
        self._make()

        class Req:
            system_prompt = "SYS"

        req = Req()
        ev = types.SimpleNamespace(
            unified_msg_origin="webchat:GroupMessage:webchat!group:1",
            get_sender_id=lambda: MASTER,
        )
        asyncio.run(self.main.inject_tools(ev, req))
        self.assertEqual(req.system_prompt, "SYS")


if __name__ == "__main__":
    unittest.main()
