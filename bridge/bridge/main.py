"""装配点：唯一同时 import 所有实现的地方。

M5 起这里负责：
- 构造依赖图（driver / transport / inbox / outbox / supervisor）
- 按 rollout.mode 决定是否接管
- 提供 run() 主循环（Inbox 轮询 + Supervisor tick）
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from bridge.clock import Clock, RealClock
from bridge.config import Settings
from bridge.database.watermark import Watermark
from bridge.drivers.base import WeChatDriver
from bridge.models import OutboundReply
from bridge.runtime.health import mark_degraded, write_heartbeat
from bridge.runtime.supervisor import Supervisor
from bridge.services.inbox import Inbox
from bridge.services.media import MediaService
from bridge.services.outbox import Outbox
from bridge.services.sticker import StickerService
from bridge.services.voice import VoiceService
from bridge.transport.http import HttpRelay

log = logging.getLogger("bridge.main")
STICKER_DIR = Path(
    r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_sticker\data\stickers"
)


@dataclass
class Components:
    settings: Settings
    clock: Clock
    driver: WeChatDriver
    transport: HttpRelay
    watermark: Watermark
    inbox: Inbox
    outbox: Outbox
    supervisor: Supervisor
    media: MediaService | None = None
    voice: VoiceService | None = None
    sticker: StickerService | None = None


def build(settings: Settings, driver: WeChatDriver, clock: Clock | None = None) -> Components:
    """构造依赖图。driver 由调用方注入（UiaDriver 或 FakeDriver）。"""
    clock = clock or RealClock()
    transport = HttpRelay(settings.relay)
    watermark = Watermark(settings.paths.state_dir / "inbox.json")
    # outbox 必须在 inbox 之前建：inbox 拿到 relay 的回复后要直接 enqueue 发送。
    outbox = Outbox(driver=driver, config=settings.send, clock=clock)
    # C-19：表情包服务；发送聊天文本气泡之后按回调 claim/send/ack。
    sticker = StickerService(
        driver=driver,
        permission=lambda chat_id: transport.send_permission(chat_id),
        allowed_root=STICKER_DIR,
    )
    # 媒体：图片下载解密由 driver 提供，描述走 relay 的 vision
    media = MediaService(
        decrypt=lambda m: driver.download_image(m),  # type: ignore[attr-defined]
        vision=lambda b: transport.vision(b),
    )
    # 语音：转写接口 relay 暂无 ASR，先占位（传 None 由调用方跳过）
    voice = VoiceService(
        download=lambda m: driver.download_voice(m),  # type: ignore[attr-defined]
        transcribe=lambda b: "",
    )
    inbox = Inbox(
        driver=driver,
        transport=transport,
        watermark=watermark,
        config=settings.inbox,
        clock=clock,
        self_wxid=settings.account_id or driver.account().wxid,
        rollout=settings.rollout,
        outbox=outbox,
        media=media,
        voice=voice,
        sticker=sticker,
        retry_path=settings.paths.state_dir / "inbox-retry.json",
    )
    supervisor = Supervisor(
        driver=driver,
        watermark=watermark,
        config=settings.supervisor,
        clock=clock,
        write_heartbeat=lambda s: write_heartbeat(
            # 和旧桥接/watchdog 同一路径：它们按这个文件判断“活没活”
            Path(r"D:\whale-astrbot\bridge-heartbeat.json"), s, clock
        ),
    )
    return Components(
        settings, clock, driver, transport, watermark, inbox, outbox, supervisor,
        media=media, voice=voice, sticker=sticker,
    )


def _check_zstd() -> None:
    """启动自检：没有 zstandard，微信 4.x 的长文本全部解不开（会静默降级）。

    以前这个包缺失是**完全静默**的：vendor 的 `_get_zstd_module` 失败就返回 None，
    content 回落成 "[文本]"，桥接照常把它当正文发出去，三层日志都没痕迹——
    12-13 到 12-14 三天里 80 条消息有 24 条是空占位符，一直没被发现。
    """
    for name in ("zstandard", "zstd"):
        try:
            __import__(name)
        except ImportError:
            continue
        log.info("zstd 可用（%s），长文本能解开", name)
        return
    log.error(
        "缺少 zstandard：微信 4.x 的长文本消息读不出正文（降级成占位符）。"
        "修法：%s -m pip install zstandard",
        sys.executable,
    )
    mark_degraded("missing:zstandard")


def care_tick(
    transport,
    outbox,
    state_file: Path,
    now: float | None = None,
) -> str:
    """主动搭话（care）：问 relay 该不该发 → 生成 → 入 outbox → 记账。

    2026-12-15：旧家的 loop_mixin.care_watch 没被搬过来——relay 的
    /api/care/due、/api/care、/api/care/sent 三个接口一直在，但新桥接没有
    轮询方，结果她再也不会主动找人（主人 12-15 15:26 问「为啥最近都不主动
    找我了」）。这里按旧逻辑补上，判定全在 relay 侧（时间窗/频率/每日上限）。
    """
    import json as _json

    now = time.time() if now is None else now
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    try:
        st = _json.loads(state_file.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        st = {}
    if not isinstance(st, dict):
        st = {}
    last_ts = float(st.get("lastTs") or 0)
    sent = int(st.get("count") or 0) if st.get("day") == today else 0
    decision = transport.care_due(int(last_ts * 1000), sent)
    if not decision or not getattr(decision, "chat_id", ""):
        return "not_due"
    text = transport.care_generate(decision.chat_id)
    if not text:
        return "no_text"

    def _record_sent(ok: bool, error: str) -> None:
        """C-39：只有 outbox 确认发送成功后才回执 relay 并落盘状态。

        以前在 enqueue 后立刻 care_sent + 写 care-state.json：发送失败
        （draft_dirty/chat_not_found/unconfirmed）时主人没收到，但 relay 和
        本地都记成已搭话，当天的次数也被消耗掉。
        """
        if not ok:
            log.warning(
                "主动搭话发送失败，不记账 chat=%s err=%s", decision.chat_id, error
            )
            return
        try:
            transport.care_sent(decision.chat_id, decision.name, text, decision.kind)
        except Exception as exc:  # noqa: BLE001
            log.warning("care 记账失败: %r", exc)
        try:
            state_file.parent.mkdir(parents=True, exist_ok=True)
            state_file.write_text(
                _json.dumps(
                    {"lastTs": now, "day": today, "count": sent + 1},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except OSError as exc:
            log.warning("care 状态保存失败: %r", exc)
        log.info("主动搭话已发送 → %s：%s", decision.name or decision.chat_id, text[:40])

    outbox.enqueue(
        OutboundReply(chat_id=decision.chat_id, bubbles=(text,), on_result=_record_sent)
    )
    log.info("主动搭话入队 → %s：%s", decision.name or decision.chat_id, text[:40])
    return "queued"


def bili_share_tick(transport, outbox) -> str:
    """发送一条她主动排进来的 B站分享；和 care 的每日额度分开算。"""
    due = getattr(transport, "bili_share_due", None)
    ack = getattr(transport, "bili_share_ack", None)
    if not callable(due) or not callable(ack):
        return "unavailable"
    item = due()
    if not item:
        return "none"
    text = str(item.get("text") or "").strip()
    chat_id = str(item.get("chat_id") or "").strip()
    sid = str(item.get("id") or "").strip()
    if not text or not chat_id or not sid:
        return "invalid"

    def _record(ok: bool, error: str) -> None:
        try:
            ack(sid, ok, error)
        except Exception as exc:  # noqa: BLE001
            log.warning("bili share ack failed id=%s: %r", sid, exc)
        log.info(
            "B站分享%s → %s：%s",
            "已发" if ok else "失败",
            item.get("name") or chat_id,
            text[:40],
        )

    outbox.enqueue(
        OutboundReply(chat_id=chat_id, bubbles=(text,), on_result=_record)
    )
    log.info("B站分享入队 → %s：%s", item.get("name") or chat_id, text[:40])
    return "queued"


def reminder_tick(transport, outbox) -> int:
    """领取到点的微信提醒并交给 outbox 发送；发完由 on_result 回执给 relay。

    C-3（2026-12-18）：旧家桥接有 reminder_watch，新家搬家时没带过来，
    所以 12-14 起提醒一直卡在 pending。这里补回轮询/发送/回执：
    relay 的 /api/reminders/due 负责状态机与过期策略，本函数只负责
    「领到点 → 排队发微信 → 按真实发送结果 ack」。
    """
    data = transport.reminders_due()
    if not isinstance(data, dict):
        return 0
    items = data.get("items") or []
    claimed = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("id") or "").strip()
        text = str(item.get("text") or "").strip()
        wxid = str(item.get("wxid") or "").strip()
        if not rid:
            continue
        if not text or not wxid:
            try:
                transport.reminder_ack(rid, False, "提醒缺少内容或会话 ID")
            except Exception as exc:  # noqa: BLE001
                log.warning("reminder ack failed rid=%s: %r", rid, exc)
            continue

        def _ack(ok: bool, error: str, rid: str = rid, transport=transport) -> None:
            try:
                if not transport.reminder_ack(rid, ok, error):
                    log.warning("reminder ack rejected rid=%s ok=%s", rid, ok)
            except Exception as exc:  # noqa: BLE001
                log.warning("reminder ack failed rid=%s: %r", rid, exc)

        outbox.enqueue(
            OutboundReply(chat_id=wxid, bubbles=(text,), on_result=_ack)
        )
        claimed += 1
        log.info("提醒领取 → %s：%s", wxid, text[:40])
    return claimed


def run(components: Components, stop: threading.Event | None = None) -> None:
    """主循环：Inbox 每 poll_interval 扫一轮，Supervisor 每 stall_check 检查一次。"""
    stop = stop or threading.Event()
    cfg = components.settings
    last_sup = 0.0
    last_care = 0.0
    last_bili_share = 0.0
    last_reminder = 0.0
    _check_zstd()
    log.info("bridge started (mode=%s)", cfg.rollout.mode)
    while not stop.is_set():
        # 提醒每 5 秒看一次：到点的提醒由 relay 标记 sending，再由 outbox 发送并 ack。
        if time.time() - last_reminder >= 5:
            try:
                reminder_tick(components.transport, components.outbox)
            except Exception as exc:  # noqa: BLE001
                log.warning("reminder tick failed: %r", exc)
            last_reminder = time.time()
        if time.time() - last_care >= 60:
            try:
                care_tick(
                    components.transport,
                    components.outbox,
                    components.settings.paths.state_dir / "care-state.json",
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("care tick failed: %r", exc)
            last_care = time.time()
        if time.time() - last_bili_share >= 60:
            try:
                bili_share_tick(components.transport, components.outbox)
            except Exception as exc:  # noqa: BLE001
                log.warning("bili share tick failed: %r", exc)
            last_bili_share = time.time()
        try:
            components.inbox.run_once_threadsafe() if hasattr(
                components.inbox, "run_once_threadsafe"
            ) else _run_inbox_sync(components)
        except Exception as exc:  # noqa: BLE001
            log.warning("inbox tick failed: %r", exc)
        if time.time() - last_sup >= cfg.supervisor.stall_check_s:
            try:
                components.supervisor.tick()
            except Exception as exc:  # noqa: BLE001
                log.warning("supervisor tick failed: %r", exc)
            last_sup = time.time()
        stop.wait(cfg.inbox.poll_interval_s)


def _run_inbox_sync(components: Components) -> None:
    import asyncio

    asyncio.run(components.inbox.run_once())
