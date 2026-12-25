"""Voice fast path: let short owner social turns bypass the full main brain.

The handler runs at the *message event* layer, not on ``on_llm_request``.
Stopping an LLM request there prevents the scheduler from reaching
ResultDecorateStage/RespondStage, so no reply would reach the user (and memory
hooks would not run).  Here we instead yield a normal MessageEventResult and
set ``event.should_call_llm(True)`` so the default LLM request is skipped while
the established result-decoration, memory, and sending path still runs.

Only the owner's non-group, text-only, short, tool-free turns in a narrow
allowlist are handled.  Everything else stays on the normal AstrBot agent path.
The feature is off by default and can be toggled live with ``/voicefast on|off``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_PLUGIN_DIR = Path(__file__).resolve().parent
if str(_PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_DIR))
import voice_mouth as vm
from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter

try:
    from astrbot.core.star.filter.command import GreedyStr
except Exception:  # noqa: BLE001 - unit tests do not have AstrBot core
    GreedyStr = str

MASTER_WXID = "wxid_c5jpthmgpy6222"


def _is_master(event: AstrMessageEvent) -> bool:
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _is_group_event(event: AstrMessageEvent) -> bool:
    try:
        group_id = event.get_group_id()
        if group_id:
            return True
    except Exception:  # noqa: BLE001, S110 - fall through to the UMO check
        pass
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return True


def _is_text_only(event: AstrMessageEvent) -> bool:
    try:
        components = list(event.get_messages())
    except Exception:  # noqa: BLE001
        return False
    if not components:
        return False
    return all(comp.__class__.__name__ == "Plain" for comp in components)


def _has_command_handler(event: AstrMessageEvent) -> bool:
    """The fast path must not steal a command (for example /voicefast)."""
    try:
        from astrbot.core.star.filter.command import CommandFilter
    except Exception:  # noqa: BLE001
        return False
    try:
        handlers = event.get_extra("activated_handlers") or []
    except Exception:  # noqa: BLE001
        return False
    for handler in handlers:
        for event_filter in getattr(handler, "event_filters", None) or []:
            if isinstance(event_filter, CommandFilter):
                return True
    return False


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self._config_path = vm.config_path()
        logger.info(
            f"[voice-fastpath] loaded; enabled={vm.load_settings(self._config_path).get('enabled')}; "
            f"config={self._config_path}"
        )

    async def _conversation_context(
        self, event: AstrMessageEvent
    ) -> tuple[str | None, list]:
        """Return the selected conversation and its history (creating one if needed)."""
        manager = getattr(self.context, "conversation_manager", None)
        if manager is None:
            return None, []
        umo = str(event.unified_msg_origin or "")
        platform_id = str(event.get_platform_id() or "")
        cid = await manager.get_curr_conversation_id(umo)
        if not cid:
            cid = await manager.new_conversation(umo, platform_id)
        conversation = await manager.get_conversation(umo, cid)
        if conversation is None:
            cid = await manager.new_conversation(umo, platform_id)
            conversation = await manager.get_conversation(umo, cid)
        history = []
        if conversation is not None:
            raw = getattr(conversation, "history", "")
            if isinstance(raw, str):
                try:
                    history = json.loads(raw or "[]")
                except Exception:  # noqa: BLE001
                    history = []
            elif isinstance(raw, list):
                history = raw
        if not isinstance(history, list):
            history = []
        return cid, history

    async def _persist_turn(self, cid: str, user_text: str, reply_text: str) -> bool:
        manager = getattr(self.context, "conversation_manager", None)
        add_pair = getattr(manager, "add_message_pair", None)
        if add_pair is None:
            return False
        await add_pair(
            cid,
            {"role": "user", "content": user_text},
            {"role": "assistant", "content": reply_text},
        )
        return True

    @filter.event_message_type(filter.EventMessageType.PRIVATE_MESSAGE, priority=10)
    async def fast_mouth(self, event: AstrMessageEvent):
        settings = vm.load_settings(self._config_path)
        if not settings.get("enabled"):
            return
        try:
            if not _is_master(event) or _is_group_event(event):
                return
            if _has_command_handler(event):
                return
            text = str(getattr(event, "message_str", "") or "").strip()
            if not text or text.startswith(("/", "!", "#")):
                return
            try:
                max_input = int(
                    settings.get("max_input_chars")
                    or vm.DEFAULT_SETTINGS["max_input_chars"]
                )
            except Exception:  # noqa: BLE001
                max_input = int(vm.DEFAULT_SETTINGS["max_input_chars"])
            if len(text) > max_input:
                return
            if not _is_text_only(event):
                return

            category = vm.classify(text, settings)
            if not category:
                vm.append_log(
                    settings,
                    {"decision": "skip", "reason": "not_casual", "chars": len(text)},
                )
                return

            cid, history = await self._conversation_context(event)
            if not cid:
                return
            if vm.context_needs_main(history, category):
                vm.append_log(
                    settings,
                    {
                        "decision": "skip",
                        "reason": "risky_context",
                        "category": category,
                        "chars": len(text),
                    },
                )
                return
            result = await vm.complete(
                settings,
                text,
                history,
                category=category,
                system_prompt="",
            )
            reply = str(result.get("text") or "")
            ok, reasons = vm.validate_reply(reply, settings)
            if not ok:
                vm.append_log(
                    settings,
                    {
                        "decision": "gate_reject",
                        "category": category,
                        "chars": len(text),
                        "reply_chars": len(reply),
                        "prefix": result.get("prefix") or "",
                        "reasons": reasons,
                        "latency_s": result.get("latency_s"),
                        "usage": result.get("usage") or {},
                    },
                )
                return

            persisted = False
            try:
                persisted = await self._persist_turn(cid, text, reply)
                if not persisted:
                    logger.warning(
                        "[voice-fastpath] fast reply could not be written into conversation history"
                    )
            except Exception as exc:  # noqa: BLE001 - never lose a valid fast reply
                logger.warning(
                    "[voice-fastpath] conversation write failed: %s: %s",
                    type(exc).__name__,
                    str(exc)[:200],
                )

            # Skip the default LLM request but let ResultDecorateStage and
            # RespondStage handle this yielded result normally.
            event.should_call_llm(True)
            vm.append_log(
                settings,
                {
                    "decision": "fast",
                    "category": category,
                    "chars": len(text),
                    "reply_chars": len(reply),
                    "prefix": result.get("prefix") or "",
                    "latency_s": result.get("latency_s"),
                    "usage": result.get("usage") or {},
                    "persisted": persisted,
                },
            )
            yield event.plain_result(reply)
        except Exception as exc:  # noqa: BLE001 - any fast-path problem falls back to main
            logger.warning(
                "[voice-fastpath] fallback to main: %s: %s",
                type(exc).__name__,
                str(exc)[:300],
            )
            vm.append_log(
                settings,
                {
                    "decision": "error",
                    "chars": len(str(getattr(event, "message_str", "") or "")),
                    "error": f"{type(exc).__name__}: {str(exc)[:300]}",
                },
            )

    @filter.command("voicefast")
    async def voicefast(self, event: AstrMessageEvent, args: GreedyStr):
        if not _is_master(event) or _is_group_event(event):
            yield event.plain_result("这个只对主人开放。")
            return
        arg = str(args or "").strip().lower()
        settings = vm.load_settings(self._config_path)
        if arg in {"on", "off", "enable", "disable"}:
            settings["enabled"] = arg in {"on", "enable"}
            vm.save_settings(settings, self._config_path)
            state = "开" if settings["enabled"] else "关"
            yield event.plain_result(f"快速嘴：{state}（下一句起生效）")
            return
        if arg in {"prefix on", "prefix off"}:
            settings["prefix"] = arg.endswith("on")
            vm.save_settings(settings, self._config_path)
            yield event.plain_result(
                "前缀续写：" + ("开" if settings["prefix"] else "关")
            )
            return
        if arg in {"comment on", "comment off", "comments on", "comments off"}:
            settings["comment_rewrite"] = arg.endswith("on")
            vm.save_settings(settings, self._config_path)
            yield event.plain_result(
                "评论鱼八股门禁：" + ("开" if settings["comment_rewrite"] else "关")
            )
            return
        if arg in {"share on", "share off", "shares on", "shares off"}:
            settings["share_rewrite"] = arg.endswith("on")
            vm.save_settings(settings, self._config_path)
            yield event.plain_result(
                "分享鱼八股门禁：" + ("开" if settings["share_rewrite"] else "关")
            )
            return
        if arg in {"care on", "care off", "cares on", "cares off"}:
            settings["care_rewrite"] = arg.endswith("on")
            vm.save_settings(settings, self._config_path)
            yield event.plain_result(
                "搭话鱼八股门禁：" + ("开" if settings["care_rewrite"] else "关")
            )
            return
        enabled = "开" if settings.get("enabled") else "关"
        prefix = "开" if settings.get("prefix") else "关"
        comment = "开" if settings.get("comment_rewrite") else "关"
        share = "开" if settings.get("share_rewrite") else "关"
        care = "开" if settings.get("care_rewrite") else "关"
        yield event.plain_result(
            f"快速嘴：{enabled}｜前缀续写：{prefix}｜评论门禁：{comment}｜"
            f"分享门禁：{share}｜搭话门禁：{care}｜模型：{settings.get('model')}｜"
            f"入口：{settings.get('provider_source_id')}｜"
            f"长度≤{settings.get('max_input_chars')} 字"
        )
