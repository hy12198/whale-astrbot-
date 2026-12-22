"""C-54 运维脚本：安装注册齐全、回滚停新桥接/禁 watchdog、pwsh 语法。"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(r"D:\whale-astrbot")


def test_install_registers_all_tasks_and_dependency_files():
    text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert r"AstrBot\requirements.txt" in text
    assert "requirements-ops.txt" in text
    assert "$LASTEXITCODE" in text
    for task in (
        "WhaleAstrBot Autostart",
        "WhaleAstrBot Backup",
        "WhaleAstrBot Git Backup",
        "WhaleAstrBot Watchdog",
        "Whale WeChat Memory Export",
    ):
        assert task in text


def test_rollback_disables_new_tasks_and_stops_new_bridge():
    text = (ROOT / "rollback.ps1").read_text(encoding="utf-8")
    assert "Disable-ScheduledTask" in text
    assert "WhaleAstrBot Watchdog" in text
    assert "WhaleAstrBot Autostart" in text
    assert "-m\\s+bridge" in text
    assert "whale-astrbot[\\\\/]bridge" in text
    assert "wechatauto_bridge" in text
    assert "Wait-PortsFree" in text
    assert "Get-NewBridgeProcs" in text


@pytest.mark.parametrize("name", ["install.ps1", "rollback.ps1"])
def test_powershell_scripts_parse(name):
    pwsh = shutil.which("pwsh")
    if not pwsh:
        pytest.skip("没有 pwsh，跳过 PowerShell 语法检查")
    script = (
        "$t=$null; $e=$null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile("
        f"'{ROOT / name}', [ref]$t, [ref]$e); "
        "if ($e) { $e | ForEach-Object { $_.Message }; exit 1 }"
    )
    proc = subprocess.run(
        [pwsh, "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
