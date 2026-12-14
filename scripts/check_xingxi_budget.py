"""C2 对拍：两次不同问题，星汐注入内容必须不同，且咖啡题要命中「两瓶」。

用法：
    python scripts/check_xingxi_budget.py "我一周喝几次咖啡？" "测试"

做法：直接 import 插件、绕过 AstrBot 运行时构造 Main，调 build() 两次，diff 结果。
不需要重启 AstrBot，也不打扰主人。
"""

from __future__ import annotations

import asyncio
import difflib
import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_xingxi" / "main.py"


def _stub_astrbot():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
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
    spec = importlib.util.spec_from_file_location("xingxi_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main(argv: list[str] | None = None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    q1 = argv[0] if argv else "我一周喝几次咖啡？"
    q2 = argv[1] if len(argv) > 1 else "测试"

    mod = load_plugin()
    inst = mod.Main.__new__(mod.Main)  # 绕过 __init__（它只要一个 context）
    inst.context = None
    inst._cache = {}
    inst._last_hit = 0.0
    inst._task = None

    a = asyncio.run(inst.build(q1))
    b = asyncio.run(inst.build(q2))

    print(f"[1] query={q1!r} → {len(a)} 字")
    print(f"[2] query={q2!r} → {len(b)} 字")
    same = a == b
    print(f"两次注入相同：{same}")
    print(f"第一次含「两瓶」：{'两瓶' in a}")
    print(f"第一次含「相关旧事」：{'相关旧事' in a}")

    if same:
        print("\n[FAIL] 注入内容与问题无关（C2 反例：换了个姿势丢人）")
        return 1
    if not any(k in a for k in ("两瓶", "一周两瓶", "两次")):
        print("\n[WARN] 检索没命中「两瓶」——看下面候选")
    print("\n---- diff（前 40 行）----")
    diff = list(
        difflib.unified_diff(
            a.splitlines(), b.splitlines(), fromfile=q1, tofile=q2, lineterm="", n=1
        )
    )
    print("\n".join(diff[:40]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
