"""UiaDriver：WeChatDriver 的 Windows 实现（D1 方案）。

分工（2026-12-12 真机定案）：
- **vendor `WeChatUIA`**：完整物化 + 找聊天输入框（`mmui::ChatInputField`）+ 切会话
  —— 这套物化链路 vendor 已经踩平（SPI 单独做不够，实测 EditControl=0）
- **我们自己的通道**：`WM_CHAR` 打字 + `WM_KEYDOWN/WM_KEYUP` Enter
  —— 零焦点，不用 vendor 会抢前台的 `send_msg`

可靠性（2026-12-12 真机验收 15/20 后补）：
- `open_chat` 失败最多重试 2 次（首次物化/搜索框残留会导致失败）
- 打字回读不一致 → 报 draft_dirty，不再重打

2026-12-13 线上 P0（回复时搜到自己 + 打字打飞）之后补的闸：
- 自己/系统会话在 Inbox 就挡掉，不进 relay
- 拿不到会话名（`_chat_name` → None）直接拒绝发送，绝不退回「在当前会话打」
- `open_chat` 成功、焦点、当前会话标题三道闸，任何一道不过就不打字
- 打字只打一次（`TYPE_RETRIES = 1`），失败留现场日志
"""

from __future__ import annotations

import logging
import re
import threading
import time
from functools import wraps
from pathlib import Path

from bridge.database.reader import WeChatDBReader
from bridge.drivers.base import Account, AttachmentKind, Contact
from bridge.drivers.uia.attachment_window import (
    WindowState,
    capture_window_state,
    make_attachment_gui,
    release_foreground,
)
from bridge.drivers.uia.composer_focus import focus_composer_by_click
from bridge.drivers.uia.encoding import encode_utf16
from bridge.drivers.uia.window import find_main_windows, window_alive, window_title
from bridge.models import Chat, Message, SendResult

log = logging.getLogger("bridge.uia.driver")

WM_CHAR = 0x0102
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
VK_RETURN = 0x0D
VK_BACK = 0x08
_SCAN_ENTER = 0x001C0001
_SCAN_BACK = 0x000E0001


def _serialized(method):
    """会碰微信窗口/输入框的入口必须串行（C-34）。

    Outbox 每个会话一个 worker 线程，但所有会话共用同一个微信窗口、同一个
    输入框。两个线程同时 open_chat/打字会互相切会话：A 过了「当前会话=A」
    的闸之后 B 切到 B，A 的字就落进 B 的输入框（串台/丢消息/草稿污染）。
    这里用可重入锁把发送路径串起来（RLock 允许方法内部再次调用被装饰方法）。
    """

    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._send_lock:
            return method(self, *args, **kwargs)

    return wrapper


class UiaDriverNotReady(RuntimeError):
    """pywin32 没装 / 窗口没找到 / 物化失败。"""


class UiaDriver:
    OPEN_CHAT_RETRIES = 2
    # 打字只打一次：打不进去就报，不反复清空重打——用户看到的就是「字反复消失」
    TYPE_RETRIES = 1
    # C-41：会话名缓存有效期（联系人改备注/群改名后最终能刷新）
    NAME_CACHE_TTL_S = 600.0

    def __init__(
        self,
        account: Account,
        db=None,
        char_gap_ms: int = 30,
    ) -> None:
        if db is not None and (not account.wxid or account.wxid in ("self", "")):
            # 账号为空时从数据库取真实 wxid——否则 Inbox 会把鲸鲸自己发的
            # 消息（content="[文本]"）当成用户消息转发出去
            try:
                info = db.get_self_info() or {}
                real = str(info.get("username") or "")
                if real:
                    account = Account(
                        wxid=real,
                        name=str(info.get("nickname") or account.name or ""),
                        window_handle=account.window_handle,
                    )
            except Exception:  # noqa: BLE001
                pass
        self._account = account
        self._db = db
        self._reader = WeChatDBReader(db) if db is not None else None
        self._char_gap_s = max(0, char_gap_ms) / 1000.0
        self._hwnd = account.window_handle or 0
        self._uia = None
        self._gui = None
        self._downloader = None
        # chat_id -> (微信搜索框认的名字, 解析时间戳)。C-41：带 TTL，不再永不失效
        self._name_cache: dict[str, tuple[str, float]] = {}
        # C-34：所有发送入口共用一把可重入锁（Outbox 每会话一个 worker 线程）
        self._send_lock = threading.RLock()
        # C-40：清框失败时留下的「桥接自己敲进去的残字」，按 chat_id 记着，
        # 下次发送可识别并尝试清掉，避免会话永久卡在 input_not_empty
        self._own_residue: dict[str, str] = {}

    # ---- 账号 / 窗口 ----
    def account(self) -> Account:
        return self._account

    def window_alive(self) -> bool:
        if not self._hwnd:
            try:
                self._hwnd = self._locate()
            except UiaDriverNotReady:
                return False
        return window_alive(self._hwnd)

    def _locate(self) -> int:
        handles = find_main_windows()
        if not handles:
            raise UiaDriverNotReady("没找到微信主窗口（微信没开？）")
        hwnd = int(handles[0])
        if self._hwnd and hwnd != self._hwnd:
            # C-37：微信重启/重开换了句柄。旧 UIA、GUI 都绑在死窗口上，
            # 不清掉的话后续发送会一直「看起来活着」但 chat_input_not_found。
            log.info(
                "wechat main window changed: hwnd %s -> %s（清掉 UIA/GUI/名称缓存）",
                self._hwnd,
                hwnd,
            )
            self._uia = None
            self._gui = None
            self._name_cache.clear()
            self._own_residue.clear()
        # 记住找到的句柄：附件收尾要用它判断该最小化哪个窗口。以前只 return
        # 不落 self._hwnd，导致首次发图时 cleanup 拿到 hwnd=0、微信无法收尾。
        self._hwnd = hwnd
        log.info("wechat main window: hwnd=%s title=%r", self._hwnd, window_title(self._hwnd))
        return self._hwnd

    def _ensure_uia(self):
        if self._uia is not None:
            # 真机 UIA 一定会挂 _win；纯单测的假 UIA 没有，直接信任缓存。
            win = getattr(self._uia, "_win", None)
            if win is None or (self._hwnd and window_alive(self._hwnd)):
                return self._uia
            # C-37：缓存的 UIA 绑的窗口已经没了（微信重启），重建
            log.info("uia 缓存窗口已失效（hwnd=%s），重建", self._hwnd)
            self._hwnd = 0
            self._uia = None
            self._gui = None
            self._name_cache.clear()
        try:
            from wechatauto.uia_driver import WeChatUIA
        except ImportError as exc:  # noqa: BLE001
            raise UiaDriverNotReady(f"wechatauto 没装：{exc!r}") from exc

        # 微信 4.2.1+ 会同时存在两个主窗（一个物化失败），
        # 必须逐个试到能物化的那个，不能只取第一个。
        #
        # C-23：不要调用 vendor 的 ensure_window()。它内部会走 _activate()，
        # 用 SetForegroundWindow/SetActive 把微信抢到前台；纯文字发送必须能在
        # 后台完成。这里只做只读的找窗 + 物化（ensure_materialized 不置前），
        # 成功后自己把 _win 挂上。
        candidates = [self._hwnd] if self._hwnd else []
        candidates += [h for h in find_main_windows() if h not in candidates]
        last_err = ""
        for hwnd in candidates:
            try:
                uia = WeChatUIA(hwnd=hwnd)
                win = uia._find_main()
                if win is None:
                    uia.ensure_materialized(timeout=6.0)
                    win = uia._find_main()
                if win is not None:
                    uia._win = win
                    self._hwnd = hwnd
                    self._uia = uia
                    log.info("uia ready (后台物化，不置前): hwnd=%s", hwnd)
                    return uia
            except Exception as exc:  # noqa: BLE001
                last_err = repr(exc)
                continue
        raise UiaDriverNotReady(f"所有候选窗口都无法物化（{last_err or 'ensure_window=False'}）")

    def ensure_foreground(self) -> None:
        """把微信拉到前台。仅表情包等必须场景调用（用户允许的这一处）。"""
        import win32gui

        if not self._hwnd:
            self._hwnd = self._locate()
        try:
            win32gui.ShowWindow(self._hwnd, 9)  # SW_RESTORE
            win32gui.SetForegroundWindow(self._hwnd)
        except Exception as exc:  # noqa: BLE001
            log.warning("ensure_foreground failed: %r", exc)

    # ---- 读 ----
    def sessions(self, limit: int = 500) -> list[Chat]:
        self._require_reader()
        return self._reader.sessions(limit)

    def messages(self, chat_id: str, limit: int = 20) -> list[Message]:
        self._require_reader()
        return self._reader.messages(chat_id, limit)

    def new_messages(self, chat_id: str, since_seq: int) -> list[Message]:
        self._require_reader()
        return self._reader.new_messages(chat_id, since_seq)

    def contacts(self) -> list[Contact]:
        self._require_reader()
        return self._reader.contacts()

    # ---- 发 ----
    def _chat_name(self, chat_id: str) -> str | None:
        """把 chat_id 翻成微信搜索框认的名字（昵称/备注）。

        2026-12-13 线上 P0：以前匹配不到就回退 `chat_id` 原文，于是
        `open_chat("wxid_jppgc42b71m222")` 把 wxid 打进搜索框——vendor 自己写着
        「微信搜索框不认 wxid」。现在匹配不到就返回 None，由调用方拒绝发送。

        另一层坑：`sessions()` 以前不带昵称，Chat.name 本身就是 wxid，
        所以「匹配到了」也还是 wxid。这里对「name == chat_id」也当成没匹配到，
        再去问一次 `get_nickname()`。
        """
        cached = self._name_cache.get(chat_id)
        if cached:
            cached_name, cached_at = cached
            if time.time() - cached_at < self.NAME_CACHE_TTL_S:
                return cached_name
            self._name_cache.pop(chat_id, None)
        name = ""
        try:
            for chat in self.sessions():
                if chat.id == chat_id:
                    name = (chat.name or "").strip()
                    break
        except Exception as exc:  # noqa: BLE001
            log.warning("_chat_name sessions() failed: %r", exc)
        if not name or name == chat_id or name.startswith("wxid_"):
            fallback = self._nickname(chat_id)
            if fallback and fallback != chat_id:
                name = fallback
        if not name or name == chat_id:
            return None
        self._name_cache[chat_id] = (name, time.time())
        return name

    def _nickname(self, chat_id: str) -> str:
        if self._db is None:
            return ""
        try:
            return str(self._db.get_nickname(chat_id) or "").strip()
        except Exception as exc:  # noqa: BLE001
            log.debug("get_nickname(%s) failed: %r", chat_id, exc)
            return ""

    @staticmethod
    def _current_title(uia) -> str:
        """当前打开的会话标题；读不到返回空串（由调用方决定怎么处理）。"""
        try:
            return str(uia.current_chat() or "").strip()
        except Exception as exc:  # noqa: BLE001
            log.debug("current_chat 读不到: %r", exc)
            return ""

    def _chat_guard(self, uia, name: str, chat_id: str, prefix: str = "wrong_chat") -> str | None:
        """切会话/点聚焦后的强守卫（C-36）：标题必须读得到且是目标才许打字。

        以前是 ``if current and not _same_chat(...)``：`current_chat()` 偶发
        返回 None 或抛异常时标题为空，守卫被直接绕过，字会打进当时显示的
        任意会话（12-13 已发生过的 P0）。宁可不发，也不能串台。
        返回 None=通过；否则返回拒绝原因。
        """
        current = self._current_title(uia)
        for _ in range(2):
            if current:
                break
            time.sleep(0.15)
            current = self._current_title(uia)
        if not current:
            log.warning(
                "send 拒绝：会话标题读不到（%s）期望=%r chat=%s", prefix, name, chat_id
            )
            return f"{prefix}:unreadable"
        if not _same_chat(current, name):
            log.warning(
                "send 拒绝：会话不对（%s）期望=%r 当前=%r chat=%s",
                prefix,
                name,
                current,
                chat_id,
            )
            return f"{prefix}:{current}"
        return None

    def _open_chat_with_retry(self, uia, name: str) -> bool:
        for attempt in range(1, self.OPEN_CHAT_RETRIES + 1):
            try:
                if uia.open_chat(name):
                    log.info("open_chat 成功 name=%r（第 %d 次）", name, attempt)
                    return True
            except Exception as exc:  # noqa: BLE001
                log.warning("open_chat attempt %d failed name=%r: %r", attempt, name, exc)
            time.sleep(0.4 * attempt)
        log.warning("open_chat 全部失败 name=%r（%d 次）", name, self.OPEN_CHAT_RETRIES)
        return False

    @_serialized
    def send_text(self, chat_id: str, text: str, *, quote: str | None = None) -> SendResult:
        if not text:
            return SendResult(ok=False, state="failed", reason="empty_text")
        try:
            uia = self._ensure_uia()
        except Exception as exc:  # noqa: BLE001
            return SendResult(ok=False, state="failed", reason=f"uia_not_ready:{exc!r}")

        name = self._chat_name(chat_id)
        log.info(
            "send chat=%s name=%r 字数=%d 前台=%r",
            chat_id,
            name,
            len(text),
            _foreground_title(),
        )
        # 拿不到会话名 = 不知道该切到哪，绝不能退回"在当前会话直接打"
        if not name:
            log.warning("send 拒绝：chat_not_found chat=%s", chat_id)
            return SendResult(ok=False, state="failed", reason="chat_not_found")

        # 当前会话已经是目标就跳过搜索：open_chat 要 4 秒，而且 vendor 的
        # 搜索+点击会抢前台、挪鼠标（2026-12-13 D2 实测）。连续跟同一个人的
        # 对话因此完全不碰窗口；换会话才付一次代价（invoke 只选中、Enter 会
        # 弹独立窗，都切不了会话，实测无更优路径）。
        current = self._current_title(uia)
        reopened = False
        if current and current == name:
            log.info("当前会话已是 %r，跳过 open_chat", name)
        else:
            reopened = True
            if not self._open_chat_with_retry(uia, name):
                # C-41：联系人改备注/群改名后缓存还是旧名。清掉该会话的缓存
                # 重新解析一次；只有真的拿到不同名字才值得再搜一次。
                self._name_cache.pop(chat_id, None)
                fresh = self._chat_name(chat_id)
                if fresh and fresh != name and self._open_chat_with_retry(uia, fresh):
                    log.info("open_chat 用新会话名重试成功 chat=%s %r -> %r", chat_id, name, fresh)
                    name = fresh
                else:
                    return SendResult(ok=False, state="failed", reason=f"open_chat_failed:{name}")
            time.sleep(0.3)
            # 会话闸（C-36 强化）：切过去后标题必须读得到且是目标；读不到/不对都拒绝
            guard_reason = self._chat_guard(uia, name, chat_id, "wrong_chat")
            if guard_reason:
                return SendResult(ok=False, state="failed", reason=guard_reason)

        box = uia._chat_input()
        if box is None:
            return SendResult(ok=False, state="failed", reason="chat_input_not_found")

        # C-23 焦点策略：
        # - 输入框已有键盘焦点时绝不调用 SetFocus —— 实测它会把最小化/后台的
        #   微信激活到前台。已有焦点时 WM_CHAR / Enter 不需要它，也能后台完成。
        # - 同一会话但输入框没焦点：先用 PostMessage 鼠标点击拿焦点，窗口临时显示
        #   后再恢复最小化/隐藏，全程不改前台（实测 SW_SHOWNOACTIVATE 不置前）。
        # - 经过 open_chat 或点击聚焦失败，才回退旧路径 box.SetFocus()（可能激活
        #   微信），并记日志。
        had_focus = _box_has_keyboard_focus(box)
        no_set_focus = had_focus
        if had_focus:
            try:
                _read_box_strict(box)
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "send 拒绝：focus_lost chat=%s name=%r err=%r", chat_id, name, exc
                )
                return SendResult(ok=False, state="failed", reason=f"focus_lost:{exc!r}")
            if reopened:
                log.info(
                    "send 输入框已有焦点，跳过 SetFocus（本次经过 open_chat）"
                    " chat=%s name=%r",
                    chat_id,
                    name,
                )
            else:
                log.info(
                    "send 零前台：同一会话输入框已有键盘焦点，不调用 SetFocus"
                    " chat=%s name=%r 前台=%r",
                    chat_id,
                    name,
                    _foreground_title(),
                )
        else:
            focused_by_click = False
            if not reopened:
                try:
                    focused_by_click = focus_composer_by_click(uia, self._hwnd)
                except Exception as exc:  # noqa: BLE001
                    log.warning(
                        "send 后台点击聚焦异常 chat=%s name=%r err=%r",
                        chat_id,
                        name,
                        exc,
                    )
                if focused_by_click:
                    box = uia._chat_input()
                    if box is None:
                        return SendResult(
                            ok=False, state="failed", reason="chat_input_not_found"
                        )
                    if not _box_has_keyboard_focus(box):
                        log.warning(
                            "send 后台点击聚焦后焦点丢失，回退 SetFocus"
                            " chat=%s name=%r",
                            chat_id,
                            name,
                        )
                        focused_by_click = False
                    else:
                        # C-36：点完聚焦同样要求标题读得到且是目标（以前读不到就放行）
                        guard_reason = self._chat_guard(
                            uia, name, chat_id, "wrong_chat_after_focus"
                        )
                        if guard_reason:
                            return SendResult(
                                ok=False,
                                state="failed",
                                reason=guard_reason,
                            )
                        try:
                            _read_box_strict(box)
                        except Exception as exc:  # noqa: BLE001
                            log.warning(
                                "send 拒绝：focus_lost chat=%s name=%r err=%r",
                                chat_id,
                                name,
                                exc,
                            )
                            return SendResult(
                                ok=False, state="failed", reason=f"focus_lost:{exc!r}"
                            )
                        no_set_focus = True
                        log.info(
                            "send 零前台：输入框原无焦点，后台点击已聚焦，不调用 SetFocus"
                            " chat=%s name=%r 前台=%r",
                            chat_id,
                            name,
                            _foreground_title(),
                        )
            if not focused_by_click:
                try:
                    box = uia._chat_input()
                    if box is None:
                        return SendResult(
                            ok=False, state="failed", reason="chat_input_not_found"
                        )
                    box.SetFocus()
                    time.sleep(0.15)
                    _read_box_strict(box)
                except Exception as exc:  # noqa: BLE001
                    log.warning(
                        "send 拒绝：focus_lost chat=%s name=%r err=%r",
                        chat_id,
                        name,
                        exc,
                    )
                    return SendResult(
                        ok=False, state="failed", reason=f"focus_lost:{exc!r}"
                    )
                log.warning(
                    "send 输入框没有键盘焦点，回退 SetFocus（可能激活微信）"
                    " chat=%s name=%r 前台=%r",
                    chat_id,
                    name,
                    _foreground_title(),
                )

        before = _read_box(box)
        if before.strip():
            own = self._own_residue.get(chat_id)
            if own and _looks_like_own_residue(own, before):
                # C-40：输入框里是上一次桥接自己没清干净的残字（不是主人的草稿）。
                # 只有确认是自己的才尝试清掉；清不掉就继续拒绝，绝不动主人的草稿。
                if _box_has_keyboard_focus(box):
                    cleared_own = _clear_box_with_backspace(self._hwnd, box, own, before)
                    if cleared_own:
                        log.info("send 清掉上次桥接残留的字 chat=%s", chat_id)
                        self._own_residue.pop(chat_id, None)
                        before = _read_box(box)
                if before.strip():
                    log.warning(
                        "send 拒绝：input_not_empty（自己残留清不掉）chat=%s 残字=%r",
                        chat_id,
                        before[:40],
                    )
                    return SendResult(ok=False, state="draft_dirty", reason="input_not_empty")
            else:
                return SendResult(ok=False, state="draft_dirty", reason="input_not_empty")
        else:
            self._own_residue.pop(chat_id, None)

        import win32api  # 延迟导入

        # no_set_focus 已在焦点决策里设置：有焦点/后台点击成功=True；回退 SetFocus=False

        head = text.strip()[:8]
        for attempt in range(1, self.TYPE_RETRIES + 1):
            for unit in encode_utf16(text):
                win32api.PostMessage(self._hwnd, WM_CHAR, unit, 0)
                if self._char_gap_s:
                    time.sleep(self._char_gap_s)
            time.sleep(0.25)
            typed = _read_box(box)
            if _composer_text_matches(text, typed):
                break
            # 回读不一致：这条一定发不出去，别反复清空重打（用户看到的就是字反复消失）
            log.warning(
                "打字回读不一致 chat=%s name=%r 期望前8字=%r 实际=%r",
                chat_id,
                name,
                head,
                typed[:50],
            )
            if no_set_focus:
                # 零前台路径不能退回 box.SetValue("")：UIA SetValue 会把微信
                # 拉到前台。只发退格键（PostMessage），且焦点不在输入框时不动。
                if _box_has_keyboard_focus(box):
                    cleared_ok = _clear_box_with_backspace(
                        self._hwnd, box, text, typed
                    )
                    if not cleared_ok:
                        log.warning(
                            "send 零前台退格清框未清干净 chat=%s name=%r",
                            chat_id,
                            name,
                        )
                else:
                    log.warning(
                        "send 零前台回读不一致且输入框已失焦，未清框 chat=%s name=%r",
                        chat_id,
                        name,
                    )
            else:
                _write_box(box, "")
            time.sleep(0.2)
            if attempt >= self.TYPE_RETRIES:
                # C-40：记下我们没清干净、留在输入框里的残字，下次发送可识别并清掉
                leftover = _read_box(box).strip()
                if leftover:
                    self._own_residue[chat_id] = leftover
                    log.warning(
                        "send 留下自己敲的残字，已记录待下次清理 chat=%s 残字=%r",
                        chat_id,
                        leftover[:40],
                    )
                else:
                    self._own_residue.pop(chat_id, None)
                return SendResult(ok=False, state="draft_dirty", reason="content_mismatch")

        win32api.PostMessage(self._hwnd, WM_KEYDOWN, VK_RETURN, _SCAN_ENTER)
        time.sleep(0.05)
        win32api.PostMessage(self._hwnd, WM_KEYUP, VK_RETURN, _SCAN_ENTER | 0xC0000000)
        time.sleep(0.8)

        after = _read_box(box)
        if after.strip():
            return SendResult(ok=False, state="unconfirmed", reason="composer_not_cleared")
        return SendResult(ok=True, state="submitted")

    @_serialized
    def send_attachment(
        self, chat_id: str, path: Path, kind: AttachmentKind
    ) -> SendResult:
        """C-22：附件发图短时借前台，不最小化其他窗口，发完收尾。

        2026-12-19 真机 0 号门结论：WeChatUIA 的 ``SetFocus/SendKeys`` 会把
        微信激活到前台（即使复用 driver 的 UIA 也一样）。所以附件没有可用的
        “纯后台”路线，按主人接受的方案执行：只把微信提上来，发图后无论成功
        失败都取消置顶、最小化微信，再把焦点还给发图前的窗口。

        这里不再提前调 ``_ensure_uia()``：vendor 的 ensure_window/SetFocus 会
        抢前台，必须在收尾 try/finally 之内发生。只有文字通道已经初始化过
        UIA 时才用它核对当前会话，避免为了附件再激活一次窗口。
        """
        if not path.is_file():
            return SendResult(ok=False, state="failed", reason="file_missing")
        name = self._chat_name(chat_id)
        if not name:
            log.warning("attachment 拒绝：chat_not_found chat=%s", chat_id)
            return SendResult(ok=False, state="failed", reason="chat_not_found")

        try:
            hwnd = int(self._hwnd or self._locate())
        except Exception as exc:  # noqa: BLE001
            return SendResult(
                ok=False, state="failed", reason=f"attachment_window_missing:{exc!r}"
            )
        self._hwnd = hwnd

        # 先留好发图前的现场（前台窗口、微信是否最小化）；后面的 UIA/GUI
        # 操作可能会改变前台，收尾只按这里的快照还原。快照要在 UIA/GUI 之前。
        try:
            state = capture_window_state(hwnd)
        except Exception as exc:  # noqa: BLE001
            log.warning("attachment 窗口状态快照失败: %r", exc)
            state = WindowState(
                hwnd=hwnd,
                foreground=0,
                foreground_title="",
                minimized=False,
            )

        try:
            if self._gui is None:
                self._gui = make_attachment_gui(hwnd, uia=self._uia)
            elif self._uia is not None:
                # gui 可能是上次 UIA 还没就绪时建的；现在补绑 driver 的 UIA，
                # 避开 vendor 自己初始化 UIA 时的抢前台。
                try:
                    self._gui.attach_shared_uia(self._uia)
                except Exception:  # noqa: BLE001
                    log.debug("attachment 共享 UIA 绑定失败", exc_info=True)
        except ImportError:
            return SendResult(ok=False, state="failed", reason="wechatauto_missing")
        except Exception as exc:  # noqa: BLE001
            return SendResult(ok=False, state="failed", reason=f"attachment_error:{exc!r}")

        gui = self._gui
        if self._uia is not None:
            try:
                current = self._current_title(self._uia)
                same_chat = bool(current and _same_chat(current, name))
            except Exception:  # noqa: BLE001
                same_chat = False
        else:
            # 不知道当前会话时宁可让 vendor 自己打开，也不要在错误会话里粘贴。
            same_chat = False
        try:
            gui.set_current_chat(name if same_chat else "")
        except Exception:  # noqa: BLE001
            pass

        # 附件一律走前台借用；0 号门已否掉纯后台。
        result = self._send_attachment_via_gui(
            gui, name, path, kind, "foreground", state=state
        )

        # 第一次附件可能由 GUI 自己初始化好了 UIA（它没有 driver 共享 UIA）。
        # 交给 driver 复用，后续附件就能核对当前会话、少一次 open_chat。
        if self._uia is None:
            gui_uia = getattr(gui, "_uia", None)
            if gui_uia is not None:
                try:
                    win = getattr(gui_uia, "_win", None)
                    if win is not None and int(win.NativeWindowHandle) == self._hwnd:
                        self._uia = gui_uia
                except Exception:  # noqa: BLE001
                    log.debug("attachment 复用 vendor UIA 失败", exc_info=True)
        return result

    def _send_attachment_via_gui(
        self,
        gui,
        name: str,
        path: Path,
        kind: AttachmentKind,
        mode: str,
        state: WindowState | None = None,
    ) -> SendResult:
        """执行一次附件发送；foreground 成功/失败都保证收尾。"""
        if state is None:
            try:
                state = capture_window_state(self._hwnd)
            except Exception as exc:  # noqa: BLE001
                log.warning("attachment 窗口状态快照失败: %r", exc)
                state = WindowState(
                    hwnd=int(self._hwnd or 0),
                    foreground=0,
                    foreground_title="",
                    minimized=False,
                )
        cleanup: dict | None = None
        started = time.time()
        try:
            gui.set_attachment_mode(mode)
            if kind is AttachmentKind.STICKER:
                resp = gui.send_image(str(path), who=name)
            else:
                resp = gui.send_file(str(path), who=name)
            ok = bool(getattr(resp, "success", False))
            result = SendResult(
                ok=ok,
                state="submitted" if ok else "failed",
                reason=str(getattr(resp, "message", "") or ""),
            )
        except Exception as exc:  # noqa: BLE001
            result = SendResult(
                ok=False, state="failed", reason=f"attachment_error:{exc!r}"
            )
        finally:
            if mode == "foreground":
                try:
                    cleanup = release_foreground(gui, state)
                except Exception as exc:  # noqa: BLE001
                    cleanup = {"error": repr(exc)}
                    log.warning("attachment foreground 收尾失败: %r", exc)

        try:
            after = capture_window_state(self._hwnd)
        except Exception:  # noqa: BLE001
            after = state
        cleanup = cleanup or {}
        refused = int(getattr(gui, "minimize_blocker_refusals", 0) or 0)
        log.info(
            "attachment mode=%s chat_name=%r kind=%s foreground_before=%r "
            "foreground_before_title=%r wx_min_before=%s blockers_minimized=0 "
            "minimize_blocker_refusals=%d topmost_cleared=%s restored_blockers=%s "
            "wx_min_after=%s foreground_after=%r foreground_after_title=%r "
            "elapsed=%.2fs result=%s reason=%r",
            mode,
            name,
            getattr(kind, "value", str(kind)),
            state.foreground,
            state.foreground_title,
            state.minimized,
            refused,
            cleanup.get("topmost_cleared"),
            cleanup.get("restored_blockers"),
            after.minimized,
            after.foreground,
            after.foreground_title,
            time.time() - started,
            "ok" if result.ok else "failed",
            result.reason,
        )
        return result

    @_serialized
    def read_composer(self, chat_id: str) -> str:
        uia = self._ensure_uia()
        box = uia._chat_input()
        return _read_box(box) if box is not None else ""

    @_serialized
    def clear_composer(self, chat_id: str) -> None:
        uia = self._ensure_uia()
        box = uia._chat_input()
        if box is not None:
            _write_box(box, "")

    # ---- 媒体 ----
    def _media_downloader(self):
        if self._downloader is not None:
            return self._downloader
        if self._db is None:
            raise UiaDriverNotReady("没注入 WeChatDB，无法下载媒体")
        from wechatauto.media import MediaDownloader

        self._downloader = MediaDownloader(self._db)
        return self._downloader

    def _local_id(self, message: Message) -> int:
        try:
            return int((message.raw or {}).get("local_id") or 0)
        except (TypeError, ValueError):
            return 0

    def download_image(self, message: Message) -> bytes | None:
        """按 (会话, local_id) 取图（vendor 自己找三档副本/解密，通常命中本地缓存）。"""
        lid = self._local_id(message)
        if not lid:
            return None
        try:
            dl = self._media_downloader()
            path = dl.download_media(message.chat_id, lid)
        except Exception as exc:  # noqa: BLE001
            log.warning("download_image failed: %r", exc)
            return None
        return _read_file(path)

    def download_voice(self, message: Message) -> bytes | None:
        lid = self._local_id(message)
        if not lid:
            return None
        try:
            dl = self._media_downloader()
            path = dl.download_voice(message.chat_id, lid)
        except Exception as exc:  # noqa: BLE001
            log.warning("download_voice failed: %r", exc)
            return None
        return _read_file(path)

    def _require_reader(self) -> None:
        if self._reader is None:
            raise UiaDriverNotReady("没注入 WeChatDB")


def _read_file(path) -> bytes | None:
    if not path:
        return None
    try:
        return Path(path).read_bytes()
    except OSError:
        return None


def _extract_md5(content: str) -> str:
    """微信图片消息 XML 里的 md5 属性。"""
    m = re.search(r'md5\\s*=\\s*"([0-9a-fA-F]{32})"', content or "")
    return m.group(1).lower() if m else ""


def _foreground_title() -> str:
    """当前前台窗口标题（只读，用来诊断「发消息抢前台/动鼠标」）。"""
    try:
        import win32gui

        hwnd = win32gui.GetForegroundWindow()
        return str(win32gui.GetWindowText(hwnd) or "")[:40]
    except Exception:  # noqa: BLE001
        return "?"


def _read_box_strict(box) -> str:
    """读输入框；读不到就抛。焦点闸要靠「抛不抛」区分「空」和「读不到」。"""
    if box is None:
        raise RuntimeError("chat_input_not_found")
    return box.GetValuePattern().Value or ""


def _box_has_keyboard_focus(box) -> bool:
    """输入框是否已有键盘焦点；属性读不到时按「没有」处理（走旧焦点闸）。"""
    try:
        return bool(box.HasKeyboardFocus)
    except Exception:  # noqa: BLE001
        return False


def _clear_box_with_backspace(hwnd: int, box, expected: str, typed: str = "") -> bool:
    """只发 VK_BACK 窗口消息清空输入框，不调用 UIA SetValue / SetFocus。

    2026-12-19 真机：WM_KEYDOWN/WM_KEYUP 的 VK_BACK 能删掉输入框内容、前台
    不变；WM_CHAR 的退格无效。UIA SetValue 会激活微信，所以零前台路径的失败
    收尾也绝不能退回它。
    """
    import win32api

    for _ in range(4):
        current = _read_box(box)
        if not current.strip():
            return True
        if not _box_has_keyboard_focus(box):
            return False
        units = (
            max(
                len(encode_utf16(expected or "")),
                len(encode_utf16(typed or "")),
                len(encode_utf16(current)),
            )
            + 8
        )
        for _i in range(units):
            win32api.PostMessage(hwnd, WM_KEYDOWN, VK_BACK, _SCAN_BACK)
            win32api.PostMessage(hwnd, WM_KEYUP, VK_BACK, _SCAN_BACK | 0xC0000000)
        time.sleep(0.4)
    return not _read_box(box).strip()


def _same_chat(current: str, target: str) -> bool:
    """当前会话标题是不是目标会话（互相包含即算，容忍备注后缀）。"""
    a = re.sub(r"\s+", "", current or "")
    b = re.sub(r"\s+", "", target or "")
    if not a or not b:
        return True  # 拿不到名称就不拦
    return a in b or b in a


def _looks_like_own_residue(recorded: str, current: str) -> bool:
    """输入框现内容是不是桥接上次自己留下的残字（C-40）。"""
    r = re.sub(r"\s+", "", recorded or "")
    c = re.sub(r"\s+", "", current or "")
    # 只认「一模一样」：残字是短前缀时，用包含判断会把主人自己写的草稿误清理
    return bool(r) and r == c


def _composer_text_matches(expected: str, typed: str) -> bool:
    """输入框回读和新文本是否算同一段。

    微信 UIA 的输入框回读会吞掉/折叠换行，还可能带前导空白；旧代码拿
    ``expected.strip()[:8]`` 做子串比对，只要前 8 字含换行就永远不匹配，
    于是每次重试都清空重打，最后 draft_dirty（C-12，12-18 一天 9 次）。
    比较前把所有空白（含换行）去掉。
    """
    e = re.sub(r"\s+", "", str(expected or ""))
    t = re.sub(r"\s+", "", str(typed or ""))
    if not e or not t:
        return False
    if e in t:
        return True
    head = e[:8]
    return bool(head) and head in t


def _read_box(box) -> str:
    if box is None:
        return ""
    try:
        return box.GetValuePattern().Value or ""
    except Exception:  # noqa: BLE001
        return ""


def _write_box(box, text: str) -> None:
    if box is None:
        return
    try:
        box.GetValuePattern().SetValue(text)
    except Exception:  # noqa: BLE001
        pass
