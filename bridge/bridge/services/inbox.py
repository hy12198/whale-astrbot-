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
        # C-35：失败批次冻结期间被跳过的新消息 id。它们没有投递失败，不能当成
        # 「失败批」立刻重试（要保留 C-28 的安静期），但同样需要 stale 豁免。
        self._deferred_ids: set[str] = set()
        self._load_retry_ids()
        self.shadow_log: list[dict] = []
        # C-28：还没到安静期的连发消息（按 chat 存），以及它们最后一次被看到的时间。
        self._pending: dict[str, list[Message]] = {}
        self._pending_ids: set[str] = set()
        self._pending_at: dict[str, float] = {}
        # 失败等重试的批次：期间新消息不能并进来，否则 C-26 的 message_id 变了会再跑一轮。
        self._pending_frozen: dict[str, bool] = {}
        if self._config.debounce_ms > 0:
            log.info("C-28 连发去抖已启用 debounce_ms=%s", self._config.debounce_ms)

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
        elif isinstance(raw, dict):
            # C-35 起文件是 {"retry": [...], "deferred": [...]}（旧文件仍是 list）
            self._retry_ids = {str(x) for x in (raw.get("retry") or []) if x}
            self._deferred_ids = {str(x) for x in (raw.get("deferred") or []) if x}

    def _save_retry_ids(self) -> None:
        if self._retry_path is None:
            return
        try:
            self._retry_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._retry_path.with_suffix(self._retry_path.suffix + ".tmp")
            # 没有 deferred 时仍写旧的 list 格式（向后兼容，方便人/脚本直接读）
            payload = (
                sorted(self._retry_ids)
                if not self._deferred_ids
                else {
                    "retry": sorted(self._retry_ids),
                    "deferred": sorted(self._deferred_ids),
                }
            )
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False),
                encoding="utf-8",
            )
            tmp.replace(self._retry_path)
        except OSError as exc:
            log.warning("保存 retry ids 失败: %r", exc)

    def _remember_retry_ids(self, ids: list[str], deferred: bool = False) -> None:
        target = self._deferred_ids if deferred else self._retry_ids
        before = (len(self._retry_ids), len(self._deferred_ids))
        target.update(i for i in ids if i)
        if (len(self._retry_ids), len(self._deferred_ids)) != before:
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
        # 曾经分派失败、还没送出去的消息不受 stale 限制（C-16）；
        # 失败批冻结期间跳过的消息同理（C-35）
        if (
            msg.id not in self._retry_ids
            and msg.id not in self._deferred_ids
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

    def _ack_batch(self, chat_id: str, batch: list[Message], seq: int) -> None:
        """这批消息已完成（送达/确认不触发/shadow 记录）：记已见并推水位。"""
        removed = False
        for m in batch:
            self._mark_seen(m)
            if m.id in self._retry_ids:
                self._retry_ids.discard(m.id)
                removed = True
            if m.id in self._deferred_ids:
                self._deferred_ids.discard(m.id)
                removed = True
        if removed:
            self._save_retry_ids()
        self._forget_pending(chat_id, batch)
        self._watermark.set(chat_id, seq)

    def _forget_pending(self, chat_id: str, batch: list[Message]) -> None:
        for m in batch:
            self._pending_ids.discard(m.id)
        self._pending.pop(chat_id, None)
        self._pending_at.pop(chat_id, None)
        self._pending_frozen.pop(chat_id, None)

    def _coalesce(self, msgs: list[Message]) -> Message | None:
        """把同一轮连发并成一次交付。

        C-28：表情包是「用户发了个表情」这个上下文，不单独触发一轮；
        全是表情包时返回 None（只记已读，不回）。有文字/图片/语音时，
        表情包并入同一条输入，避免「去睡觉 + 表情包」回两次。
        """
        ordered = sorted(msgs, key=lambda m: (m.created_at, m.seq))
        if not ordered:
            return None
        if all(m.kind is MessageKind.EMOJI for m in ordered):
            return None
        pieces = self._merge(ordered)
        if len(pieces) == 1 and pieces[0].kind is not MessageKind.EMOJI:
            return pieces[0]
        text = "\n".join(m.text for m in pieces if m.text.strip())
        if not text:
            return None
        return Message(
            id="|".join(m.id for m in ordered),
            chat_id=ordered[0].chat_id,
            sender_id=ordered[0].sender_id,
            kind=MessageKind.TEXT,
            text=text,
            created_at=ordered[-1].created_at,
            seq=max(m.seq for m in ordered),
        )

    def _enqueue_reply(self, msg: Message, reply: OutboundReply | None) -> None:
        """把 relay 的回复交给 outbox；没回复也留一行分派完成日志。"""
        if reply is None:
            log.info("分派完成 chat=%s seq=%s → 无回复", msg.chat_id, msg.seq)
            return
        # 2026-12-13：这里以前只写日志，reply 直接扔掉——桥接 full 跑着、
        # relay 也转述了，但没人发送，用户看到的就是「她不回」。
        if self._outbox is not None:
            if reply.sticker_id and reply.on_result is None:
                reply = replace(reply, on_result=self._sticker_callback(reply))
            self._outbox.enqueue(reply)
        log.info(
            "分派完成 chat=%s seq=%s → %d 条气泡",
            msg.chat_id,
            msg.seq,
            len(reply.bubbles),
        )

    # ---------- 主流程 ----------
    async def run_once(self) -> int:
        """扫一轮所有会话，返回成功分派的条数。"""
        if self._config.debounce_ms > 0:
            return await self._run_once_debounced()
        return await self._run_once_immediate()

    async def _run_once_immediate(self) -> int:
        """debounce_ms=0 时的旧路径：同一轮扫到的消息立刻合并/分派。"""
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
                self._enqueue_reply(msg, reply)
        self._watermark.save()
        return dispatched

    async def _run_once_debounced(self) -> int:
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
            now = self._clock.now()
            batch = self._pending.get(chat.id, [])
            frozen = self._pending_frozen.get(chat.id, False)
            if not batch and not frozen and fresh:
                # 进程重启后 rediscover 上次失败的那批：只重试它们，别掺进新消息。
                retry = [m for m in fresh if m.id in self._retry_ids]
                if retry:
                    batch = retry
                    frozen = True
                    self._pending[chat.id] = batch
                    self._pending_ids.update(m.id for m in batch)
                    self._pending_frozen[chat.id] = True
                    # 重试不再等安静期（失败前已经等过了）
                    self._pending_at[chat.id] = now - self._config.debounce_ms / 1000.0
            added = False
            skipped_while_frozen: list[str] = []
            for m in fresh:
                # 失败的批次冻结重试：新消息等它送完再处理，别改掉 C-26 的 message_id。
                if m.id in self._pending_ids:
                    continue
                if frozen:
                    # C-35：冻结期间跳过的消息必须记进 retry_ids。否则等冻结批次
                    # 送完、水位推上去后，它们可能已超过 stale_after_s，被 _accept
                    # 以「过期」永久拒收（静默丢消息，id 还留在 pending 外没人管）。
                    skipped_while_frozen.append(m.id)
                    continue
                batch.append(m)
                self._pending_ids.add(m.id)
                added = True
            if skipped_while_frozen:
                self._remember_retry_ids(skipped_while_frozen, deferred=True)
                log.info(
                    "冻结重试期间跳过新消息 chat=%s ids=%s（已记 deferred，恢复后不会因 stale 被丢）",
                    chat.id,
                    skipped_while_frozen,
                )
            if added:
                self._pending[chat.id] = batch
                self._pending_at[chat.id] = now
            if not batch:
                continue
            # 还没安静下来：等下一轮再看；期间新消息会续上这个窗口。
            if (
                self._config.debounce_ms > 0
                and (now - self._pending_at.get(chat.id, now)) * 1000
                < self._config.debounce_ms
            ):
                continue

            enriched = [self._enrich(m) for m in batch]
            msg = self._coalesce(enriched)
            if msg is None:
                # 只有表情包：当上下文留白，不启动模型，也不回。
                self._ack_batch(chat.id, batch, max(m.seq for m in batch))
                log.info("只收到表情包 chat=%s → 不触发", chat.id)
                continue
            # 2026-12-13：以前收消息全静默，出事只能靠水位反推。
            log.info(
                "收到 chat=%s seq=%s 合并后 %d 字（%d 条）",
                chat.id,
                msg.seq,
                len(msg.text),
                len(batch),
            )
            if self._rollout is not None and not should_handle(self._rollout, chat.id):
                # shadow：只记录「本来会分派什么」，不调 relay
                self.shadow_log.append(
                    {"chat_id": chat.id, "seq": msg.seq, "text": msg.text[:120]}
                )
                log.info("shadow 跳过 chat=%s seq=%s", chat.id, msg.seq)
                self._ack_batch(chat.id, batch, msg.seq)
                continue
            try:
                reply: OutboundReply | None = await self._transport.deliver(msg)
            except Exception as exc:  # noqa: BLE001
                log.warning("deliver failed chat=%s: %r", chat.id, exc)
                # C-16：记下这些 id，下一轮即使超过 stale_after_s 也允许重读。
                # C-28：冻结这批，重试期间新消息不并进来（message_id 要稳定）。
                # 水位仍不推进（保持「分派成功才推水位」的既有契约）。
                self._pending_frozen[chat.id] = True
                self._remember_retry_ids([m.id for m in batch])
                continue
            self._ack_batch(chat.id, batch, msg.seq)
            dispatched += 1
            self._enqueue_reply(msg, reply)
        self._watermark.save()
        return dispatched
