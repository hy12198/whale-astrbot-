"""收消息：轮询 → 过滤 → 合并连发 → 分派给 relay。

设计要点（全是 12-12 踩过的坑）：
- 自己发的 / 系统 / 过期 / 已见 一律丢
- 同会话连发合并成一条（避免逐条调 AI）
- 水位只在「分派成功」后推进（失败不推进，下次重放）
- reset 可以清零水位（假活恢复）
"""

from __future__ import annotations

import json
import logging
import xml.etree.ElementTree as ET
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path

from bridge.clock import Clock
from bridge.config import InboxConfig
from bridge.database.watermark import Watermark
from bridge.drivers.base import WeChatDriver
from bridge.models import Chat, Message, MessageKind, OutboundReply
from bridge.rollout import should_handle
from bridge.transport.base import RelayTransport

log = logging.getLogger("bridge.inbox")

# 系统会话：不是跟人聊天，转给 relay 只会让她对着自己说话
SYSTEM_CHATS = frozenset({"filehelper", "weixin", "medianote", "floatbottle"})


def _card_text(text: str) -> str:
    """从微信卡片/引用 XML 里抽出能读的部分（C-6）。"""
    raw = str(text or "").strip()
    if not raw.startswith("<"):
        return ""
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return ""
    appmsg = root.find(".//appmsg")
    if appmsg is None:
        return ""
    title = (appmsg.findtext("title") or "").strip()
    descr = (appmsg.findtext("descr") or "").strip()
    url = (appmsg.findtext("url") or "").strip()
    refer = appmsg.find("refermsg")
    rname = rcontent = ""
    if refer is not None:
        rname = (refer.findtext("displayname") or refer.findtext("fromusr") or "").strip()
        rcontent = (refer.findtext("content") or "").strip()
    parts: list[str] = []
    if title:
        parts.append(title)
    if descr and descr != title:
        parts.append(descr)
    if rname or rcontent:
        parts.append(f"引用 {rname}：{rcontent[:200]}")
    if url:
        parts.append(url)
    return "；".join(parts)


class Inbox:
    def __init__(
        self,
        driver: WeChatDriver,
        transport: RelayTransport,
        watermark: Watermark,
        config: InboxConfig,
        clock: Clock,
        self_wxid: str,
        seen_capacity: int = 2000,
        rollout=None,
        skip_history: bool = True,
        outbox=None,
        media=None,
        voice=None,
        sticker=None,
        retry_path: Path | None = None,
    ) -> None:
        self._driver = driver
        self._transport = transport
        self._watermark = watermark
        self._config = config
        self._clock = clock
        self._self_wxid = self_wxid
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._seen_capacity = seen_capacity
        self._rollout = rollout
        self._skip_history = skip_history
        self._outbox = outbox
        self._media = media
        self._voice = voice
        self._sticker = sticker
        self._retry_path = Path(retry_path) if retry_path else None
        # C-16：分派失败的消息 id。即使超过 stale_after_s 也允许重读，
        # 不再因「relay 断连超过 120 秒」被静默过滤掉。
        self._retry_ids: set[str] = set()
        self._load_retry_ids()
        self.shadow_log: list[dict] = []

    # ---------- 分派失败后的重试保护 ----------
    def _load_retry_ids(self) -> None:
        if self._retry_path is None:
            return
        try:
            raw = json.loads(self._retry_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, list):
            self._retry_ids = {str(x) for x in raw if x}

    def _save_retry_ids(self) -> None:
        if self._retry_path is None:
            return
        try:
            self._retry_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._retry_path.with_suffix(self._retry_path.suffix + ".tmp")
            tmp.write_text(
                json.dumps(sorted(self._retry_ids), ensure_ascii=False),
                encoding="utf-8",
            )
            tmp.replace(self._retry_path)
        except OSError as exc:
            log.warning("保存 retry ids 失败: %r", exc)

    def _remember_retry_ids(self, ids: list[str]) -> None:
        before = len(self._retry_ids)
        self._retry_ids.update(i for i in ids if i)
        if len(self._retry_ids) != before:
            self._save_retry_ids()

    def _sticker_callback(self, reply: OutboundReply):
        """C-19：文本气泡发送完后，按 reply.sticker_id 领取并发送表情包。"""
        def _send(ok: bool, error: str) -> None:
            sid = str(reply.sticker_id or "")
            if not sid:
                return
            ack = getattr(self._transport, "sticker_ack", None)
            claim = getattr(self._transport, "sticker_claim", None)
            if not ok:
                if ack is not None:
                    try:
                        ack(sid, "failed", error or "text send failed")
                    except Exception as exc:  # noqa: BLE001
                        log.warning("sticker ack failed id=%s: %r", sid, exc)
                return
            if claim is None or ack is None or self._sticker is None:
                log.warning("sticker callback unavailable id=%s", sid)
                return
            try:
                item = claim(sid)
            except Exception as exc:  # noqa: BLE001
                log.warning("sticker claim failed id=%s: %r", sid, exc)
                return
            if not item:
                return
            path = str(item.get("path") or "")
            chat_id = str(item.get("chat") or reply.chat_id)
            if not path:
                try:
                    ack(sid, "failed", "sticker path missing")
                except Exception:  # noqa: BLE001
                    pass
                return
            try:
                result = self._sticker.send(chat_id, Path(path))
            except Exception as exc:  # noqa: BLE001
                result = None
                log.warning("sticker send failed id=%s: %r", sid, exc)
            if result is not None and result.ok:
                status, reason = "confirmed", ""
            elif result is not None and result.state in ("submitted", "unconfirmed"):
                status, reason = "unconfirmed", result.reason or ""
            else:
                status = "failed"
                reason = getattr(result, "reason", "") if result is not None else "exception"
            try:
                ack(sid, status, reason)
            except Exception as exc:  # noqa: BLE001
                log.warning("sticker ack failed id=%s: %r", sid, exc)
            log.info("sticker id=%s state=%s reason=%s", sid, status, reason)

        return _send

    # ---------- 过滤 ----------
    def _accept(self, msg: Message) -> bool:
        if not msg.id:
            return False
        if msg.sender_id and msg.sender_id == self._self_wxid:
            return False
        # 会话本身就是「自己」：发给自己/文件传输助手，不该回
        if msg.chat_id and msg.chat_id == self._self_wxid:
            return False
        if msg.chat_id in SYSTEM_CHATS:
            return False
        if msg.kind is MessageKind.SYSTEM:
            return False
        now = self._clock.now()
        # 曾经分派失败、还没送出去的消息不受 stale 限制（C-16）
        if (
            msg.id not in self._retry_ids
            and msg.created_at
            and now - msg.created_at > self._config.stale_after_s
        ):
            return False
        if msg.id in self._seen:
            return False
        return True

    def _mark_seen(self, msg: Message) -> None:
        self._seen[msg.id] = None
        while len(self._seen) > self._seen_capacity:
            self._seen.popitem(last=False)

    # ---------- 富媒体 ----------
    def _enrich(self, msg: Message) -> Message:
        """图片/表情/语音先转成文字，再交给 relay。

        2026-12-13（任务书 D4）：MediaService/VoiceService 早就构造好了，但
        Inbox 从来没调过，所以发图过去 relay 收到的是图片 XML——她「看不懂」。
        """
        if msg.kind is MessageKind.IMAGE and self._media is not None:
            desc = self._media.describe(msg)
            text = f"（发了一张图片：{desc}）" if desc else "（发了一张图片，没识别出来）"
            return replace(msg, text=text)
        if msg.kind is MessageKind.EMOJI and self._media is not None:
            desc = self._media.describe(msg)
            text = f"（发了个表情包：{desc}）" if desc else "（发了个表情包）"
            return replace(msg, text=text)
        if msg.kind is MessageKind.VOICE and self._voice is not None:
            said = self._voice.transcribe(msg)
            text = f"（发了一条语音：{said}）" if said else "（发了一条语音，没转写出来）"
            return replace(msg, text=text)
        if msg.kind is MessageKind.CARD:
            card = _card_text(msg.text)
            if card:
                return replace(msg, text=f"（卡片消息：{card}）")
            return replace(msg, text="（卡片消息，内容没解析）")
        if msg.kind is MessageKind.FILE:
            return replace(msg, text="（文件消息，内容没解析）")
        return msg

    # ---------- 合并 ----------
    def _merge(self, msgs: list[Message]) -> list[Message]:
        """同会话连发的纯文本合成一条；非文本原样保留。"""
        merged: list[Message] = []
        for msg in msgs:
            gap_ms = (
                (msg.created_at - merged[-1].created_at) * 1000 if merged else None
            )
            if (
                merged
                and msg.kind is MessageKind.TEXT
                and merged[-1].kind is MessageKind.TEXT
                and gap_ms is not None
                # 只合并「后一条晚于前一条、且在窗口内」的；负间隔（库里乱序）不合并
                and 0 <= gap_ms <= self._config.merge_window_ms
            ):
                prev = merged[-1]
                merged[-1] = Message(
                    id=prev.id + "|" + msg.id,
                    chat_id=prev.chat_id,
                    sender_id=prev.sender_id,
                    kind=MessageKind.TEXT,
                    text=prev.text + "\n" + msg.text,
                    created_at=msg.created_at,
                    seq=max(prev.seq, msg.seq),
                )
                continue
            merged.append(msg)
        return merged

    # ---------- 主流程 ----------
    async def run_once(self) -> int:
        """扫一轮所有会话，返回成功分派的条数。"""
        dispatched = 0
        for chat in self._driver.sessions():
            if not chat.id:
                continue
            # 2026-12-13 线上 P0：机器人自己的会话（发给文件传输助手/自己）也在
            # sessions 里，被当成"主人发来的"转给 relay，回复再拿自己的 wxid 去
            # 微信搜索框里搜——搜不到，还把输入框占了。这里直接跳过。
            if chat.id == self._self_wxid:
                log.debug("跳过自己的会话 chat=%s", chat.id)
                continue
            if chat.id in SYSTEM_CHATS:
                log.debug("跳过系统会话 chat=%s", chat.id)
                continue
            since = self._watermark.get(chat.id)
            if since == 0 and self._skip_history:
                # 首次启动：跳到最新，不重放历史（vendor 的 new_messages 从 since 起
                # 只返回最老的一批，从 0 开始会先处理几周前的消息）
                latest = self._driver.messages(chat.id, limit=1)
                if latest:
                    self._watermark.set(chat.id, latest[-1].seq)
                    log.info(
                        "首启跳到最新 chat=%s seq=%s（不重放历史）",
                        chat.id,
                        latest[-1].seq,
                    )
                    continue
            fresh = [m for m in self._driver.new_messages(chat.id, since) if self._accept(m)]
            if not fresh:
                continue
            for msg in self._merge(fresh):
                msg = self._enrich(msg)
                # 2026-12-13：以前收消息全静默，出事只能靠水位反推。
                log.info(
                    "收到 chat=%s seq=%s 合并后 %d 字",
                    chat.id,
                    msg.seq,
                    len(msg.text),
                )
                if self._rollout is not None and not should_handle(self._rollout, chat.id):
                    # shadow：只记录「本来会分派什么」，不调 relay
                    self.shadow_log.append(
                        {"chat_id": chat.id, "seq": msg.seq, "text": msg.text[:120]}
                    )
                    log.info("shadow 跳过 chat=%s seq=%s", chat.id, msg.seq)
                    continue
                try:
                    reply: OutboundReply | None = await self._transport.deliver(msg)
                except Exception as exc:  # noqa: BLE001
                    log.warning("deliver failed chat=%s: %r", chat.id, exc)
                    # C-16：记下这些 id，下一轮即使超过 stale_after_s 也允许重读。
                    # 水位仍不推进（保持「分派成功才推水位」的既有契约）。
                    self._remember_retry_ids([m.id for m in fresh])
                    break
                removed = False
                for m in fresh:
                    if m.seq <= msg.seq:
                        self._mark_seen(m)
                        if m.id in self._retry_ids:
                            self._retry_ids.discard(m.id)
                            removed = True
                if removed:
                    self._save_retry_ids()
                self._watermark.set(chat.id, msg.seq)
                dispatched += 1
                if reply is not None:
                    # 2026-12-13：这里以前只写日志，reply 直接扔掉——桥接 full 跑着、
                    # relay 也转述了，但没人发送，用户看到的就是「她不回」。
                    if self._outbox is not None:
                        if reply.sticker_id and reply.on_result is None:
                            reply = replace(
                                reply, on_result=self._sticker_callback(reply)
                            )
                        self._outbox.enqueue(reply)
                    log.info(
                        "分派完成 chat=%s seq=%s → %d 条气泡",
                        msg.chat_id,
                        msg.seq,
                        len(reply.bubbles),
                    )
                else:
                    log.info("分派完成 chat=%s seq=%s → 无回复", msg.chat_id, msg.seq)
        self._watermark.save()
        return dispatched
