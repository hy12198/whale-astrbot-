"""HTTP 传输：同步 requests 实现（UIA 本身是阻塞的，不做伪异步）。"""

from __future__ import annotations

import logging
import time
from typing import Any

import requests

from bridge.config import RelayConfig
from bridge.models import Message, OutboundReply
from bridge.transport.base import CareDecision, HealthStatus

log = logging.getLogger("bridge.transport.http")


class RelayUnavailable(RuntimeError):
    """relay 连不上 / 返回非 200 / 返回的不是 JSON。

    2026-12-13（任务书 D3）：以前这类失败只 log 一行、返回 None，Inbox 当成
    「relay 说没回复」照样推水位——消息就静默丢了。现在抛出去，Inbox 不推水位，
    下一轮重试。注意 `stale_after_s` 兜底：超过 120 秒的旧消息仍会被丢弃。
    """


class HttpRelay:
    """调 relay 的 /webhook/wechat。"""

    def __init__(
        self, config: RelayConfig, session: requests.Session | None = None
    ) -> None:
        self._config = config
        self._session = session or requests.Session()

    def _post(
        self, path: str, body: dict[str, Any], *, strict: bool = False
    ) -> dict[str, Any] | None:
        url = self._config.base_url.rstrip("/") + path
        try:
            resp = self._session.post(url, json=body, timeout=self._config.timeout_s)
        except requests.RequestException as exc:
            log.warning("relay %s failed: %r", path, exc)
            if strict:
                raise RelayUnavailable(str(exc)) from exc
            return None
        if resp.status_code != 200:
            log.warning("relay %s status=%s", path, resp.status_code)
            if strict:
                raise RelayUnavailable(f"http {resp.status_code}")
            return None
        try:
            data = resp.json()
        except ValueError:
            if strict:
                raise RelayUnavailable("not json")
            return None
        return data if isinstance(data, dict) else None

    async def deliver(self, message: Message) -> OutboundReply | None:
        # Inbox 用 await 调；同步 requests 放线程里，别堵事件循环
        import asyncio

        return await asyncio.to_thread(self._deliver_sync, message)

    def _deliver_sync(self, message: Message) -> OutboundReply | None:
        data = self._post(
            "/webhook/wechat",
            {
                "text": message.text,
                "chat_id": message.chat_id,
                "user_id": message.sender_id,
                "message_id": message.id,
                "nickname": "",
                "chat_type": "group" if message.chat_id.endswith("@chatroom") else "private",
            },
            strict=True,  # relay 不可达要抛，别让 Inbox 当成「没回复」推水位
        )
        if not data or data.get("action") != "reply":
            return None
        bubbles = data.get("bubbles") or [data.get("reply") or ""]
        cleaned = tuple(str(b) for b in bubbles if str(b).strip())
        if not cleaned:
            return None
        sticker = data.get("sticker")
        return OutboundReply(
            chat_id=message.chat_id,
            bubbles=cleaned,
            sticker_id=str(sticker.get("id")) if isinstance(sticker, dict) else None,
        )

    def heartbeat(self, status: HealthStatus) -> None:
        self._post(
            "/api/bridge/heartbeat",
            {
                "account": status.account,
                "listener": status.listener,
                "inboxLag": status.inbox_lag_s,
                "outboxPending": status.outbox_pending,
            },
        )

    def send_permission(self, chat_id: str) -> bool:
        data = self._post("/api/wechat/send-permission", {"chat_id": chat_id})
        return bool(data and data.get("allowed") is True)

    def _get(
        self, path: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        url = self._config.base_url.rstrip("/") + path
        try:
            resp = self._session.get(url, params=params or {}, timeout=self._config.timeout_s)
        except requests.RequestException as exc:
            log.warning("relay %s failed: %r", path, exc)
            return None
        if resp.status_code != 200:
            log.warning("relay %s status=%s", path, resp.status_code)
            return None
        try:
            data = resp.json()
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def care_due(self, last_ms: int = 0, sent_today: int = 0) -> CareDecision | None:
        """问 relay：现在该主动搭话吗（时间窗/频率/每日上限都在 relay 侧判）。"""
        data = self._get(
            "/api/care/due", {"last": int(last_ms), "sentToday": int(sent_today)}
        )
        if not data or not data.get("due"):
            return None
        target = data.get("target") or {}
        chat_id = str(target.get("wxid") or "").strip()
        if not chat_id:
            return None
        return CareDecision(
            chat_id=chat_id,
            name=str(target.get("name") or ""),
            kind=str(target.get("kind") or "private"),
        )

    def care_generate(self, chat_id: str) -> str:
        """让 relay 生成那句主动搭话（有分享素材会用素材）。"""
        data = self._get("/api/care", {"chat": chat_id})
        return str((data or {}).get("text") or "").strip()

    def care_sent(
        self, chat_id: str, name: str, text: str, kind: str = "private"
    ) -> None:
        """记账：这句主动搭话已经发出去了（relay 用来补记忆/算次数）。"""
        self._post(
            "/api/care/sent",
            {
                "chatId": chat_id,
                "name": name,
                "text": text,
                "sentAt": int(time.time() * 1000),
                "chatType": "group" if kind == "group" else "private",
            },
        )

    def bili_share_due(self) -> dict[str, Any] | None:
        """领取一条待发的 B站主动分享；空队列返回 None。"""
        data = self._get("/api/bili_share/due")
        if not data:
            return None
        item = data.get("item")
        if not isinstance(item, dict):
            return None
        target = data.get("target") if isinstance(data.get("target"), dict) else {}
        chat_id = str(target.get("wxid") or "").strip()
        text = str(item.get("text") or "").strip()
        sid = str(item.get("id") or "").strip()
        if not chat_id or not text or not sid:
            return None
        return {
            "id": sid,
            "text": text,
            "chat_id": chat_id,
            "name": str(target.get("name") or ""),
        }

    def bili_share_ack(self, share_id: str, ok: bool, error: str = "") -> None:
        self._post(
            "/api/bili_share/ack",
            {"id": str(share_id), "ok": bool(ok), "error": str(error or "")[:200]},
        )

    def reminders_due(self) -> dict[str, Any] | None:
        """领取到点的提醒（relay 侧把它标成 sending）。"""
        return self._get("/api/reminders/due")

    def reminder_ack(self, rid: str, ok: bool, error: str = "") -> bool:
        """回执提醒发送结果；失败时 relay 会安排重试/最终 failed。

        注意：本方法由 outbox 的工作线程调用，不复用 self._session（requests.Session
        不保证跨线程安全），用一次性的短超时请求。
        """
        url = self._config.base_url.rstrip("/") + "/api/reminders/ack"
        try:
            resp = requests.post(
                url,
                json={"id": rid, "ok": bool(ok), "error": str(error or "")},
                timeout=min(self._config.timeout_s, 30),
            )
        except requests.RequestException as exc:
            log.warning("relay /api/reminders/ack failed: %r", exc)
            return False
        if resp.status_code != 200:
            log.warning("relay /api/reminders/ack status=%s", resp.status_code)
            return False
        try:
            data = resp.json()
        except ValueError:
            return False
        return bool(isinstance(data, dict) and data.get("ok"))

    def sticker_claim(self, job_id: str) -> dict[str, Any] | None:
        """领取一个表情包任务（C-19）。"""
        url = self._config.base_url.rstrip("/") + "/api/stickers/claim"
        try:
            resp = requests.post(
                url,
                json={"id": str(job_id)},
                timeout=min(self._config.timeout_s, 15),
            )
        except requests.RequestException as exc:
            log.warning("relay /api/stickers/claim failed: %r", exc)
            return None
        if resp.status_code != 200:
            return None
        try:
            data = resp.json()
        except ValueError:
            return None
        item = data.get("item") if isinstance(data, dict) else None
        return item if isinstance(item, dict) else None

    def sticker_ack(self, job_id: str, status: str, error: str = "") -> bool:
        url = self._config.base_url.rstrip("/") + "/api/stickers/ack"
        try:
            resp = requests.post(
                url,
                json={"id": str(job_id), "status": str(status), "error": str(error or "")},
                timeout=min(self._config.timeout_s, 15),
            )
            return resp.status_code == 200
        except requests.RequestException as exc:
            log.warning("relay /api/stickers/ack failed: %r", exc)
            return False

    def vision(self, image: bytes, mime: str = "image/jpeg") -> str:
        import base64

        # relay 的 /api/vision 要 base64，不是 hex（2026-12-13 修）
        payload = base64.b64encode(image).decode("ascii")
        data = self._post("/api/vision", {"image": payload, "mime": mime})
        return str((data or {}).get("text") or "")

    def contacts_sync(self, contacts: list) -> None:
        self._post(
            "/api/wechat/contacts/sync",
            {"contacts": [{"id": c.id, "name": c.name, "isGroup": c.is_group} for c in contacts]},
        )
