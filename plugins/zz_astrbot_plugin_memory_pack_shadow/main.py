"""C-75：线上 Memory Broker 影子日志（只写 pack，不注入）。

- 挂在 ``on_llm_request``（priority=-10，排在 context-bus 之后）；只处理主人私聊/非群聊。
- 每请求只读构造一份 memory pack，追加到 ``state/memory-pack-live-YYYYMMDD.jsonl``。
- 不修改 ``req.system_prompt``、不写数据库、不改任何生产记忆注入。
- 开关：``state/memory_pack_shadow.json`` 的 ``enabled``；文件缺失/为 false 时静默跳过。
- 失败只记 warning，必须不影响主链路。

记录到的是 context-bus 去重/裁预算后的最终 system prompt 字数（只记长度，不保存正文）。
owner WebChat 也允许写，用于同题 A/B；群聊/陌生人一律跳过。
"""

from __future__ import annotations

import asyncio
import json
import sys
import threading
import time
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

ROOT = Path(r"D:\whale-astrbot")
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

try:
    import memory_pack_shadow as broker
except Exception as exc:  # noqa: BLE001 - plugin must not break AstrBot startup
    broker = None
    _BROKER_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"
else:
    _BROKER_IMPORT_ERROR = ""

MASTER_WXID = "wxid_c5jpthmgpy6222"
CONFIG_FILE = ROOT / "state" / "memory_pack_shadow.json"
LOG_DIR = ROOT / "state"
_APPEND_LOCK = threading.Lock()


def _read_settings() -> dict:
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {"enabled": False}
    return data if isinstance(data, dict) else {"enabled": False}


def _is_group_event(event: AstrMessageEvent) -> bool:
    try:
        if event.get_group_id():
            return True
    except Exception:  # noqa: BLE001, S110 - fall through to UMO check
        pass
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return True


def _eligible(event: AstrMessageEvent) -> bool:
    """主人私聊；群聊/陌生人跳过。owner WebChat 允许（用于 A/B）。"""
    try:
        if str(event.get_sender_id() or "") != MASTER_WXID:
            return False
    except Exception:  # noqa: BLE001
        return False
    return not _is_group_event(event)


def _session_kind(event: AstrMessageEvent) -> str:
    try:
        umo = str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return "owner_private_other"
    if "wechat:private:" in umo or umo.endswith(f"!wechat:private:{MASTER_WXID}"):
        return "wechat_private"
    if "FriendMessage" in umo or "webchat" in umo.lower():
        return "webchat_owner"
    return "owner_private_other"


def _append_record(record: dict) -> Path:
    path = LOG_DIR / f"memory-pack-live-{time.strftime('%Y%m%d')}.jsonl"
    line = json.dumps(record, ensure_ascii=False) + "\n"
    with _APPEND_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)
    return path


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        settings = _read_settings()
        logger.info(
            f"[memory-pack-shadow] loaded; enabled={settings.get('enabled', False)}; "
            f"config={CONFIG_FILE}; broker={'ok' if broker is not None else _BROKER_IMPORT_ERROR}"
        )

    @filter.on_llm_request(priority=-10)
    async def shadow(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        try:
            settings = _read_settings()
            if not settings.get("enabled"):
                return
            if not _eligible(event):
                return
            if broker is None:
                logger.warning(f"[memory-pack-shadow] broker unavailable: {_BROKER_IMPORT_ERROR}")
                return
            prompt = str(getattr(req, "prompt", "") or "").strip()
            if not prompt:
                return
            # 只读长度，不落 system prompt 正文；本插件不修改 req。
            system_prompt = str(getattr(req, "system_prompt", "") or "")
            umo = str(getattr(event, "unified_msg_origin", "") or "")
            started = time.perf_counter()
            pack = await asyncio.to_thread(broker.build_pack, prompt)
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
            record = dict(pack)
            record["live"] = {
                "trigger": "on_llm_request",
                "plugin": __name__,
                "umo": umo,
                "session_kind": _session_kind(event),
                "system_prompt_chars": len(system_prompt),
                "system_prompt_stage": "after_context_bus",
                "hook_elapsed_ms": elapsed_ms,
                "received_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "request_id": id(req),
                "scope": "owner_private",
                "no_injection": True,
            }
            await asyncio.to_thread(_append_record, record)
            logger.debug(
                f"[memory-pack-shadow] wrote qtype={record.get('query_type')} "
                f"chars={record.get('used_chars')} elapsed={elapsed_ms}ms"
            )
        except Exception as exc:  # noqa: BLE001 - shadow logging must never block the LLM
            logger.warning(
                "[memory-pack-shadow] skipped: %s: %s",
                type(exc).__name__,
                str(exc)[:300],
            )
