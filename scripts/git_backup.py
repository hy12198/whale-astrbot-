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

# C-53（2026-12-22）：github.com 直连偶发失败（12-14/12-17/12-19 日志：Failed to connect /
# Connection was reset → 写 ALERT、本地提交滞留；同一天也有直连成功，属间歇性网络问题）。
# 失败后换已知可达的 GitHub IP 逐个重试；curloptResolve 只覆盖解析，TLS 仍按 github.com 校验。
# 说明：2026-12-22 复核 57.155.223.240 有 TLS 200，不是「假 IP」——此前的 DNS 污染猜测作废。
GITHUB_FALLBACK_IPS = (
    "140.82.112.3",
    "140.82.113.3",
    "140.82.114.3",
    "140.82.116.3",
    "140.82.121.3",
)

# C-54（audit-ops）：兜底只对连接类失败做，限次数/单次超时/总预算，
# 别把一次失败放大成 6 次全超时（旧实现 push 6×300s = 30 分钟）。
NET_RETRY_LIMIT = 3
NET_RETRY_TIMEOUT_S = 60
NET_RETRY_BUDGET_S = 120
NET_RETRY_MARKERS = (
    "failed to connect",
    "connection was reset",
    "connection reset",
    "could not resolve host",
    "recv failure",
    "connection timed out",
    "operation timed out",
    "timeout after",
    "empty reply from server",
    "rpc failed",
    "expected flush after ref listing",
    "early eof",
    "the remote end hung up unexpectedly",
)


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
        # C-54：和其它告警来源共用 ALERT.txt，必须追加，不能覆盖别人的。
        with ALERT.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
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


def _is_retryable_net_error(out: str) -> bool:
    text = (out or "").lower()
    return any(m in text for m in NET_RETRY_MARKERS)


def _git_net(*args: str, timeout: int = 300) -> tuple[int, str]:
    """要走网络的 git（fetch/push）：直连失败且是连接类错误时，限次用已知 IP 兜底。"""
    code, out = _git(*args, timeout=timeout)
    if code == 0:
        return code, out
    if not _is_retryable_net_error(out):
        return code, out
    first_out = out
    deadline = time.monotonic() + NET_RETRY_BUDGET_S
    tried = 0
    for ip in GITHUB_FALLBACK_IPS:
        if tried >= NET_RETRY_LIMIT or time.monotonic() >= deadline:
            break
        per = int(min(timeout, NET_RETRY_TIMEOUT_S, max(5, deadline - time.monotonic())))
        tried += 1
        code2, out2 = _git(
            "-c", f"http.curloptResolve=github.com:443:{ip}", *args, timeout=per
        )
        if code2 == 0:
            _log(f"直连失败（{args[0]}），用 curloptResolve={ip} 重试成功")
            return code2, out2
    return code, f"{first_out}；curloptResolve 兜底（尝试 {tried} 次）也失败"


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
        _log("没有新改动")
    else:
        msg = "auto backup " + time.strftime("%Y-%m-%d %H:%M")
        code, out = _git("-c", "user.name=whale-backup", "-c", "user.email=backup@local",
                         "commit", "-m", msg)
        if code != 0:
            _alert(f"commit 失败：{out[:300]}")
            return 1
        _log(f"已提交 {msg}")

    # 2026-12-14 补：以前「没有改动」就直接 return 了——**上次推送失败留下的本地
    # 提交永远不会被补推**（今天 43d911a 就被网络卡在本地两小时）。这里改成：
    # 不管有没有新提交，只要本地领先 origin/main 就推。
    fetch_code, fetch_out = _git_net("fetch", "origin", timeout=120)
    if fetch_code != 0:
        _log(f"fetch 失败，用本地 origin/main 判断：{fetch_out[:120]}")
    code, out = _git("rev-list", "--count", "origin/main..HEAD")
    if code != 0:
        # C-54：以前这里会把 ahead 当 0，然后静默成功返回；现在必须报出来。
        _alert(f"rev-list 失败：{out[:300]}")
        return 1
    try:
        ahead = int(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        _alert(f"rev-list 输出看不懂：{out[:300]}")
        return 1
    if ahead <= 0:
        if fetch_code != 0:
            _alert(f"fetch 失败，无法确认远端状态：{fetch_out[:300]}")
            return 1
        _log("与 origin/main 一致，不用推")
        return 0

    code, out = _git_net("push", "origin", "HEAD:main")
    if code != 0:
        _alert(f"push 失败：{out[:300]}")
        return 1
    if fetch_code != 0:
        _log(f"fetch 失败但 push 成功：{fetch_out[:120]}")
    _log(f"已推送 {ahead} 个提交到 origin/main")
    return 0


if __name__ == "__main__":
    sys.exit(main())
