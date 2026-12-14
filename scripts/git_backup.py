"""每天把 D:\\whale-astrbot 提交并推到 GitHub（G-1，2026-12-14）。

为什么是每天一次：这个项目一天几十次改动，每小时跑一遍 commit 全是噪音；
架构/人设级别的改动另外手动提交。

跑法（Windows 计划任务每天 03:00）：
    D:\\whale-astrbot\\venv\\Scripts\\python.exe D:\\whale-astrbot\\scripts\\git_backup.py

失败写 ALERT.txt（和 relay/monitor 共用一份），并写 logs\\git-backup.log。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
GIT = ROOT / "runtime" / "git" / "cmd" / "git.exe"
LOG = ROOT / "logs" / "git-backup.log"
ALERT = ROOT / "ALERT.txt"


def _log(line: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {line}\n")
    except OSError:
        pass


def _alert(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 每日 git 备份失败：{msg}"
    try:
        ALERT.write_text(line + "\n", encoding="utf-8")
    except OSError:
        pass
    _log("ALERT " + msg)


def _git(*args: str, timeout: int = 300) -> tuple[int, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"  # 不许卡在交互式登录上
    env["GCM_INTERACTIVE"] = "never"
    try:
        proc = subprocess.run(
            [str(GIT), "-C", str(ROOT), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
        )
    except subprocess.TimeoutExpired:
        return 124, f"timeout after {timeout}s: git {' '.join(args)}"
    return proc.returncode, ((proc.stdout or "") + (proc.stderr or "")).strip()


def main() -> int:
    if not GIT.exists():
        _alert(f"找不到 git：{GIT}")
        return 1

    code, out = _git("add", "-A")
    if code != 0:
        _alert(f"git add 失败：{out[:300]}")
        return 1
    # 0 = 暂存区没变化，今天没东西可提交
    code, out = _git("diff", "--cached", "--quiet")
    if code == 0:
        _log("没有改动，跳过")
        return 0

    msg = "auto backup " + time.strftime("%Y-%m-%d %H:%M")
    code, out = _git("-c", "user.name=whale-backup", "-c", "user.email=backup@local",
                     "commit", "-m", msg)
    if code != 0:
        _alert(f"commit 失败：{out[:300]}")
        return 1
    _log(f"已提交 {msg}")

    code, out = _git("push", "origin", "HEAD:main")
    if code != 0:
        _alert(f"push 失败：{out[:300]}")
        return 1
    _log("已推送 origin/main")
    return 0


if __name__ == "__main__":
    sys.exit(main())
