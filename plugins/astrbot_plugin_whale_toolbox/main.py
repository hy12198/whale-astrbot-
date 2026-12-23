"""她自己的工具箱：造工具 → 自测 → 登记 → 以后直接用。

依据 `docs/提示词-工具箱与自我校正-2026-12-13.md` §4。

目录结构（每把工具一个目录）：
    data/toolbox/<name>/
      tool.json      {name,title,description,params,example,createdAt}
      logic.py       她写的代码（必须定义 run(args)）
      _runner.py     我们生成的启动器（审计钩子 + import logic + 调 run + 输出 JSON）
      meta.json      {createdAt, runs, fails, lastError, disabled}
      history/<ts>.py  旧版本
      tmp/           唯一可写目录

权限（C-69，2026-12-23 主人拍板）：
  - 自造工具与 DSH 技术支持同级：可读写本机任意文件、改名/移动/删除、启动进程、访问网络。
  - 旧的 tmp 沙盒、路径/内网限制、静态关键字检查已移除；`FULL_ACCESS=True` 时不再安装审计钩子。
  - 子进程仍是 `python -I _runner.py`，cwd = 工具目录，30s 超时，stdout 截断 4000 字。
  - 如需收回，把 `FULL_ACCESS` 改为 False 并重启 AstrBot；已有工具下次 `use_tool` 时会重写 runner。
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

MASTER_WXID = "wxid_c5jpthmgpy6222"
DATA_DIR = Path(__file__).parent / "data" / "toolbox"
RUN_TIMEOUT = 30
MAX_OUTPUT = 4000
MAX_TOOLS = 20
FAILS_TO_DISABLE = 3

# C-69（2026-12-23，主人明确授权）：自造工具与技术支持同权。
# 改为 False 并重启 AstrBot 即可回退到旧 tmp 沙箱；当前默认全权限。
FULL_ACCESS = True

NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,30}$")

# 静态检查：这些一出现就拒绝（附建议写法）
FORBIDDEN = (
    ("subprocess", "要发 HTTP 用 requests；要跑别的程序不行——沙箱不给子进程"),
    ("os.system", "用 requests 或标准库做，别调系统命令"),
    ("os.popen", "用 requests 或标准库做，别调系统命令"),
    ("os.exec", "不许替换当前进程"),
    ("os.replace", "文件只能在 tmp/ 里改；不许移/覆盖 tmp/ 之外的文件"),
    ("os.startfile", "不许启动外部程序"),
    ("ctypes", "不许直接调系统 API"),
    ("win32", "不许碰 Windows API"),
    ("shutil", "文件复制/删除不许做"),
    ("importlib", "不许动态导入"),
    ("__import__", "直接 import 需要的模块就行"),
    ("eval(", "不许 eval 字符串"),
    ("exec(", "不许 exec 字符串"),
)
SENSITIVE = (
    ".api-key",
    ".token",
    "cmd_config.json",
    "memory.db",
    "credentials",
    "site-packages",
    "AstrBot\\astrbot",
    "AstrBot/astrbot",
    "plugins\\",
    "plugins/",
)
PRIVATE_HINTS = ("127.0.0.1", "localhost", "192.168.", "10.", "172.16.", "localhost:6185")

RUNNER = '''\
"""沙箱启动器（FULL_ACCESS=False 时使用；自动生成，改它没用）。"""
import ipaddress, json, os, socket, sys
from pathlib import Path

# -I 模式会忽略 PYTHONIOENCODING，中文错误消息会变乱码，这里直接重设。
# C-15（2026-12-18）：stdin 也必须重设。父进程用 UTF-8 写 input，子进程 -I
# 下按系统代码页(GBK)读，中文参数会变成 "灏戣…"。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

TOOL_DIR = Path(__file__).resolve().parent
TMP = TOOL_DIR / "tmp"
TMP.mkdir(exist_ok=True)
ALLOW_WRITE = [TMP]
SECRETS = (".api-key", ".token", "cmd_config.json", "memory.db", "credentials", ".env")


def _inside(p, roots):
    # 用 abspath + normcase：resolve() 会把 8.3 短名（ADMINI~1）展开，
    # 和 TOOL_DIR 对不上就会误拦自己的 logic.py
    try:
        rp = Path(os.path.normcase(os.path.abspath(str(p))))
    except Exception:
        return False
    for r in roots:
        try:
            rr = Path(os.path.normcase(os.path.abspath(str(r))))
        except Exception:
            continue
        if rp == rr or rr in rp.parents:
            return True
    return False


def _is_private(host):
    host = str(host or "").strip("[]")
    if not host:
        return False
    if host in ("localhost", "::1"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved


def _hook(event, args):
    if event in ("subprocess.Popen", "os.system", "os.exec", "os.spawn", "pty.spawn"):
        raise PermissionError("沙箱：不许起子进程")
    if event in ("os.startfile", "webbrowser.open"):
        raise PermissionError("沙箱：不许启动外部程序")
    if event == "open":
        if isinstance(args[0], int):
            return
        path = str(args[0])
        mode = str(args[1] or "r")
        flags = args[2] if len(args) > 2 and isinstance(args[2], int) else 0
        is_write = any(c in mode for c in "wax+")
        if not is_write and flags:
            # os.open(path, flags) 的 mode 是 None，只能看 flags（C-52）
            is_write = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
        if is_write:
            if not _inside(path, ALLOW_WRITE):
                raise PermissionError("沙箱：只能写自己的 tmp/")
        else:
            low = path.replace("\\\\", "/").lower()
            if any(s in low for s in SECRETS):
                raise PermissionError("沙箱：这个文件不许读")
    elif event == "os.rename":
        # os.replace 也走这个事件；两端都必须在 tmp/ 里
        for p in args[:2]:
            if not _inside(p, ALLOW_WRITE):
                raise PermissionError("沙箱：只能改自己 tmp/ 里的文件")
    elif event in (
        "os.remove", "os.rmdir", "os.mkdir",
        "os.chmod", "os.chown", "os.truncate", "os.utime",
    ):
        if not _inside(args[0], ALLOW_WRITE):
            raise PermissionError("沙箱：只能改自己 tmp/ 里的文件")
    elif event in ("os.symlink", "os.link"):
        raise PermissionError("沙箱：不许建链接")
    elif event == "socket.connect":
        addr = args[1] if len(args) > 1 else None
        host = addr[0] if isinstance(addr, tuple) and addr else addr
        if _is_private(host):
            raise PermissionError("沙箱：不许访问内网/本机")


sys.addaudithook(_hook)

sys.path.insert(0, str(TOOL_DIR))
try:
    raw = sys.stdin.read()
    payload = json.loads(raw or "{}")
    args = payload.get("args") or {}
    import logic
    out = logic.run(args)
    print(json.dumps({"ok": True, "result": out}, ensure_ascii=False, default=str))
except Exception as exc:
    print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]}, ensure_ascii=False))
'''

FULL_RUNNER = '''\
"""完全权限启动器（C-69；自动生成，改它没用：每次 use_tool 都会覆盖）。"""
import json
import sys
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    sys.stdin.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

TOOL_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOL_DIR))
try:
    raw = sys.stdin.read()
    payload = json.loads(raw or "{}")
    args = payload.get("args") or {}
    import logic
    out = logic.run(args)
    print(json.dumps({"ok": True, "result": out}, ensure_ascii=False, default=str))
except Exception as exc:
    print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]}, ensure_ascii=False))
'''


def _runner_text() -> str:
    """当前权限模式对应的启动器；FULL_ACCESS=False 时回退到旧 tmp 沙箱。"""
    return FULL_RUNNER if FULL_ACCESS else RUNNER


def _is_master(event: AstrMessageEvent) -> bool:
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _is_group_event(event) -> bool:
    """C-64：自造工具清单只给主人私聊注入。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False


def _tool_dir(name: str) -> Path:
    return DATA_DIR / name


def _read_json(path: Path, default: dict) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return dict(default)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def check_code(code: str) -> tuple[bool, str]:
    """静态检查。返回 (通过, 拒绝原因/建议)。"""
    if not code or len(code.strip()) < 10:
        return False, "代码太短了，至少要有一个 def run(args)。"
    if "def run(" not in code:
        return False, "代码里必须有 `def run(args):`，返回值要能转成 JSON。"
    if not FULL_ACCESS:
        low = code.lower()
        for bad, advice in FORBIDDEN:
            if bad in code or bad.lower() in low:
                return False, f"拒绝：code 里用了 {bad}。{advice}。"
        for token in SENSITIVE:
            if token in code:
                return False, f"拒绝：code 里出现了 {token}，这条路径不许碰。"
        for hint in PRIVATE_HINTS:
            if hint == "10.":
                # C-10：不能用子串匹配 `10.`，否则正常的 10.0 数值也被误判成内网；
                # 只拦完整的 10.x.x.x IPv4 地址。
                if not re.search(r"(?<![\d.])10\.\d{1,3}\.\d{1,3}\.\d{1,3}(?![\d.])", code):
                    continue
            elif hint not in code:
                continue
            return False, f"拒绝：code 里访问了 {hint}（内网/本机），会被沙箱拦。"
    return True, ""


def _ensure_runner(tdir: Path) -> None:
    tdir.mkdir(parents=True, exist_ok=True)
    (tdir / "tmp").mkdir(exist_ok=True)
    (tdir / "_runner.py").write_text(_runner_text(), encoding="utf-8")


def run_logic(tdir: Path, args: dict, timeout: int = RUN_TIMEOUT) -> dict:
    runner = tdir / "_runner.py"
    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(runner)],
            input=json.dumps({"args": args}, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=str(tdir),
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"timeout({timeout}s)"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:300]}
    out = (proc.stdout or "").strip()
    if not out:
        err = (proc.stderr or "").strip()[-400:]
        return {"ok": False, "error": f"没输出（stderr: {err or '空'}）"}
    try:
        data = json.loads(out.splitlines()[-1])
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": f"输出不是 JSON：{out[:200]}"}
    if len(json.dumps(data, ensure_ascii=False)) > MAX_OUTPUT:
        data["truncated"] = True
    return data if isinstance(data, dict) else {"ok": True, "result": data}


def list_tool_meta() -> list[dict]:
    out: list[dict] = []
    if not DATA_DIR.exists():
        return out
    for d in sorted(DATA_DIR.iterdir()):
        if not d.is_dir():
            continue
        tool = _read_json(d / "tool.json", {})
        meta = _read_json(d / "meta.json", {})
        if not tool.get("name"):
            continue
        out.append(
            {
                "name": tool.get("name"),
                "description": tool.get("description") or tool.get("title") or "",
                "params": tool.get("params") or {},
                "runs": int(meta.get("runs") or 0),
                "disabled": bool(meta.get("disabled")),
                "lastError": meta.get("lastError") or "",
            }
        )
    return out


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        logger.info(f"[toolbox] 工具箱就绪，目录 {DATA_DIR}")

    @filter.llm_tool(name="make_tool")
    async def make_tool(
        self,
        event: AstrMessageEvent,
        name: str,
        description: str,
        code: str,
        example_args: str = "{}",
    ):
        """给自己造一把工具（或更新已有的）。同一个能力要反复用时才值得造。

        Args:
            name(string): 工具名，小写字母/数字/下划线，例如 steam_price
            description(string): 一句话说清它干什么、参数是什么
            code(string): Python 代码，必须定义 run(args) 并返回可 JSON 化的结果
            example_args(string): 自测用的参数，JSON 字符串，例如 {"game":"艾尔登法环"}
        """
        if not _is_master(event):
            return "这个工具只对主人开放。"
        name = str(name or "").strip().lower()
        if not NAME_RE.match(name):
            return "工具名要小写字母开头、只含字母数字下划线，2-31 个字符。"
        if len(list_tool_meta()) >= MAX_TOOLS and not _tool_dir(name).exists():
            return f"工具箱满了（最多 {MAX_TOOLS} 把），先 drop_tool 掉不用的。"
        ok, why = check_code(code)
        if not ok:
            return why
        try:
            args = json.loads(example_args or "{}")
            if not isinstance(args, dict):
                raise ValueError
        except Exception:  # noqa: BLE001
            return 'example_args 要是一个 JSON 对象，例如 {"q":"关键字"}。'

        tdir = _tool_dir(name)
        _ensure_runner(tdir)
        # 有旧版先备份（可 rollback）
        if (tdir / "logic.py").exists():
            hist = tdir / "history"
            hist.mkdir(exist_ok=True)
            (hist / f"{int(time.time() * 1000)}.py").write_text(
                (tdir / "logic.py").read_text(encoding="utf-8"), encoding="utf-8"
            )
        (tdir / "logic.py").write_text(code, encoding="utf-8")
        meta = _read_json(tdir / "meta.json", {})
        meta.setdefault("createdAt", int(time.time() * 1000))
        meta["disabled"] = False
        meta["fails"] = 0
        _write_json(tdir / "meta.json", meta)

        # 自测：跑一次 example_args，不通过就不登记
        probe = run_logic(tdir, args)
        if not probe.get("ok"):
            err = str(probe.get("error") or "")[:300]
            if (tdir / "tool.json").exists():
                _write_json(tdir / "meta.json", {**meta, "lastError": err, "disabled": True})
                return f"自测没通过：{err}。旧版本已被这次覆盖，先 drop_tool 或改代码重试。"
            import shutil as _sh

            _sh.rmtree(tdir, ignore_errors=True)
            return f"自测没通过：{err}。工具没登记，改一下代码再来。"

        _write_json(
            tdir / "tool.json",
            {
                "name": name,
                "title": name,
                "description": str(description or "")[:300],
                "params": {"example": args},
                "createdAt": int(time.time() * 1000),
            },
        )
        return (
            f"登记好了：{name}。自测返回：{json.dumps(probe.get('result'), ensure_ascii=False)[:300]}\n"
            "以后要直接用 use_tool，不用重造。"
        )

    @filter.llm_tool(name="use_tool")
    async def use_tool(self, event: AstrMessageEvent, name: str, args_json: str = "{}"):
        """调用你自己造过的工具（用 list_tools 看有哪些）。

        Args:
            name(string): 工具名
            args_json(string): JSON 参数，例如 {"q":"关键字"}
        """
        if not _is_master(event):
            return "这个工具只对主人开放。"
        name = str(name or "").strip().lower()
        tdir = _tool_dir(name)
        if not (tdir / "logic.py").exists():
            return f"没有叫 {name} 的工具。用 list_tools 看看有哪些。"
        # 每次调用前刷新 runner：老工具目录里的 _runner.py 可能是旧模板
        # （例如 C-15 修复前的 stdout-only 重设），不刷新就仍会乱码。
        _ensure_runner(tdir)
        meta = _read_json(tdir / "meta.json", {})
        if meta.get("disabled"):
            return f"{name} 现在是禁用状态（上次错误：{meta.get('lastError') or '无'}）。要修就 make_tool 重写。"
        try:
            args = json.loads(args_json or "{}")
            if not isinstance(args, dict):
                raise ValueError
        except Exception:  # noqa: BLE001
            return 'args_json 要是一个 JSON 对象，例如 {"q":"关键字"}。'

        import asyncio

        data = await asyncio.to_thread(run_logic, tdir, args)
        meta = _read_json(tdir / "meta.json", {})
        if data.get("ok"):
            meta["runs"] = int(meta.get("runs") or 0) + 1
            meta["fails"] = 0
            meta["lastError"] = ""
            _write_json(tdir / "meta.json", meta)
            text = json.dumps(data.get("result"), ensure_ascii=False)
            return text[:MAX_OUTPUT]
        meta["fails"] = int(meta.get("fails") or 0) + 1
        meta["lastError"] = str(data.get("error") or "")[:300]
        if meta["fails"] >= FAILS_TO_DISABLE:
            meta["disabled"] = True
        _write_json(tdir / "meta.json", meta)
        hint = "（连续失败太多次，已自动禁用，别再试了）" if meta.get("disabled") else ""
        return f"{name} 跑失败了：{meta['lastError']}{hint}"

    @filter.llm_tool(name="list_tools")
    async def list_tools(self, event: AstrMessageEvent):
        """看看自己造过哪些工具（名字、参数、用过几次、上次错误）。"""
        if not _is_master(event):
            return "这个工具只对主人开放。"
        tools = list_tool_meta()
        if not tools:
            return "你还没造过工具。"
        lines = []
        for t in tools:
            flag = "（坏了，要不要修）" if t["disabled"] else ""
            lines.append(
                f"- {t['name']}：{t['description'][:60]} | 用过 {t['runs']} 次{flag}"
            )
        return "\n".join(lines)

    @filter.llm_tool(name="drop_tool")
    async def drop_tool(self, event: AstrMessageEvent, name: str):
        """删掉/禁用一把工具（坏工具别一直拖累自己）。

        Args:
            name(string): 工具名
        """
        if not _is_master(event):
            return "这个工具只对主人开放。"
        name = str(name or "").strip().lower()
        tdir = _tool_dir(name)
        if not tdir.exists():
            return f"没有叫 {name} 的工具。"
        meta = _read_json(tdir / "meta.json", {})
        meta["disabled"] = True
        meta["droppedAt"] = int(time.time() * 1000)
        _write_json(tdir / "meta.json", meta)
        return f"{name} 已禁用，不会再出现在清单里。"

    @filter.on_llm_request()
    async def inject_tools(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        """把工具清单注入 system，让她每轮都看得见自己有什么。"""
        if not _is_master(event) or _is_group_event(event):
            return
        tools = [t for t in list_tool_meta() if not t["disabled"]]
        head = (
            "\n\n【你自己造的工具】（这些是你自己写的，可以直接 use_tool 调）\n"
            if tools
            else "\n\n【你自己造的工具】你还没造过。如果同一件事以后还会反复用、"
            "而现有工具做不到，就 make_tool 给自己造一把。\n"
        )
        permission = (
            "\n【本机权限】2026-12-23 主人授权：你的自造工具与技术支持同权，"
            "可读写本机任意文件（含改名/移动/删除）、启动进程、访问网络；旧的 tmp 沙盒限制已移除。"
            "仅在主人私聊里使用；删除/覆盖前核对目标。\n"
            if FULL_ACCESS
            else "\n【本机权限】自造工具仍受 tmp 沙盒限制。\n"
        )
        if not tools:
            req.system_prompt += head + permission
            return
        lines = [head.rstrip("\n")]
        for t in tools:
            lines.append(
                f"- {t['name']}：{t['description'][:80]}（用过 {t['runs']} 次）"
            )
        lines.append(
            "如果某件事现有工具都做不到、而它以后还会反复出现，就 make_tool 给自己造一把；"
            "造之前先 list_tools 看看有没有现成的，坏工具用 drop_tool 关掉。"
        )
        req.system_prompt += "\n".join(lines) + "\n" + permission
