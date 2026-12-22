"""C-55 本地 smart-compact fork：DSH 0.2 提醒注入 + 2 次外来压缩兜底换窗。

Node 侧用例在 `dsh-plugins/whale-smart-compact/test/*.test.mjs`，这里只做
仓库侧入口：找 Node（优先 DSH 自带 Electron 的 Node 模式），跑通就通过；
没有 Node 的机器跳过，不把插件单测伪装成 Python 单测。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FORK = ROOT / "dsh-plugins" / "whale-smart-compact"


def _find_node() -> tuple[str, dict[str, str]] | None:
    exe = os.environ.get("DSH_NODE_EXECUTABLE")
    if exe and Path(exe).exists():
        return exe, {"ELECTRON_RUN_AS_NODE": "1"}
    node = shutil.which("node")
    if node:
        return node, {}
    return None


def test_fork_manifest_and_patch_target_the_fork_row():
    pkg = json.loads((FORK / "package.json").read_text(encoding="utf-8"))
    assert pkg["name"] == "@local/whale-smart-compact"
    assert pkg["version"].startswith("0.6.3-whale")
    assert pkg["dsh"]["bundle"]["patch"] == "./cordis.patch.yml"

    patch = (FORK / "cordis.patch.yml").read_text(encoding="utf-8")
    assert "id: whale-smart-compact" in patch
    assert "name: '@local/whale-smart-compact'" in patch
    # 上游 id 不能被 fork 重复插入，否则 compaction 单槽会冲突。
    assert "id: dsh-smart-compact" not in patch
    assert "thresholdRatio: 0.9" in patch


def test_fork_reminder_and_insurance_units():
    found = _find_node()
    if found is None:
        pytest.skip("no Node runtime (DSH_NODE_EXECUTABLE / node on PATH)")
    node, extra_env = found
    env = dict(os.environ)
    env.update(extra_env)
    tests = [
        FORK / "test" / "reminder.test.mjs",
        FORK / "test" / "foreign-insurance.test.mjs",
    ]
    proc = subprocess.run(
        [node, "--test", *map(str, tests)],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
    )
    assert proc.returncode == 0, (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert "fail 0" in (proc.stdout or "")
