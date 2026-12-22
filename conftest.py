"""根目录 conftest：让 `pytest` 一条命令同时跑 tests/ 与 bridge/tests/。

难点：仓库根有 `bridge/` 目录，`bridge/bridge/` 才是真正的 Python 包。
`python -m pytest` 会把仓库根放进 sys.path；rootdir 下有 `pytest.ini` 时，
pytest 处理 `bridge/tests` 的 conftest 会先把根目录的 `bridge` 当成 namespace package
缓存进 sys.modules，于是测试里的 `import bridge.drivers` 解析到 `bridge/drivers`（不存在）。
所以在收集发生前：把 `bridge/` 插到 sys.path 最前，并提前 import 一次真正的包，
让 regular package 先占住 sys.modules 里的 `bridge`。
"""
import sys
from pathlib import Path

_BRIDGE = str(Path(__file__).resolve().parent / "bridge")
if _BRIDGE not in sys.path:
    sys.path.insert(0, _BRIDGE)

try:
    import bridge  # noqa: F401  # 提前占住 sys.modules['bridge']，防止 namespace package 抢位
except Exception:  # pragma: no cover - 路径异常时让收集阶段照常报真实错
    pass
