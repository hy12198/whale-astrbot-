"""C-22：附件发送的窗口会话（不发图时越界动别的窗口）。

背景：wechatauto 的 WeChatGUI.send_image/send_file 会先 ensure_visible()，
其中 _minimize_blockers() 会把所有与微信重叠的非微信窗口最小化，并把微信
留在 TOPMOST。bridge 之前又没有收尾，于是发一张图会把用户桌面按下去。

这里只做两件事：
1. 用子类工厂接管 ensure_visible：
   - background 模式完全不碰窗口，纯后台 UIA 发送（UIA 不可用时拒绝）；
   - foreground 模式只 bring_to_front，不调用 _minimize_blockers；
   - _minimize_blockers 本身也被硬拦，返回 0，任何路径都不会最小化别的窗口。
2. 提供前台会话的收尾：取消置顶、把微信最小化、并把前台交还给发图前的窗口。
   只对微信窗口做 SW_MINIMIZE；从不碰其他窗口的可见/最小化状态。

2026-12-19 真机 0 号门结论：即使复用 driver 已初始化的 UIA，vendor 的
SetFocus/SendKeys 仍会把微信激活到前台。因此当前生产路径只启用 foreground
分支；background 分支保留作将来纯后台方案的实验入口，不要在没重新验证前启用。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("bridge.uia.attachment_window")


class Win32WindowOps:
    """真实窗口 API 的薄封装，便于用假对象做单测。"""

    def foreground(self) -> int:
        import win32gui

        return int(win32gui.GetForegroundWindow() or 0)

    def title(self, hwnd: int) -> str:
        import win32gui

        return str(win32gui.GetWindowText(hwnd) or "")[:40]

    def is_window(self, hwnd: int) -> bool:
        import win32gui

        return bool(hwnd and win32gui.IsWindow(hwnd))

    def is_visible(self, hwnd: int) -> bool:
        import win32gui

        return bool(win32gui.IsWindowVisible(hwnd))

    def is_iconic(self, hwnd: int) -> bool:
        import win32gui

        return bool(win32gui.IsIconic(hwnd))

    def minimize(self, hwnd: int) -> None:
        import win32con
        import win32gui

        win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)

    def set_foreground(self, hwnd: int) -> None:
        import win32gui

        win32gui.SetForegroundWindow(hwnd)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


OPS = Win32WindowOps()


@dataclass(frozen=True, slots=True)
class WindowState:
    hwnd: int
    foreground: int
    foreground_title: str
    minimized: bool


def capture_window_state(hwnd: int, ops: Any = None) -> WindowState:
    """只读快照：发图前的前台窗口 + 微信是否最小化。"""
    ops = ops or OPS
    hwnd = int(hwnd or 0)
    foreground = int(ops.foreground() or 0)
    return WindowState(
        hwnd=hwnd,
        foreground=foreground,
        foreground_title=ops.title(foreground) if foreground else "",
        minimized=bool(ops.is_iconic(hwnd)) if hwnd else False,
    )


def release_foreground(gui, state: WindowState, ops: Any = None) -> dict[str, Any]:
    """前台会话收尾：取消置顶 → 最小化微信 → 把焦点还给原窗口。

    只对 ``state.hwnd``（微信）做 SW_MINIMIZE。正常路径下
    restore_blockers() 应为 0；保留它是为了清掉任何历史/意外被压下的窗口。

    焦点归还只在「收尾开始时微信仍是前台」时做：那说明前台是我们借来的，
    最小化后 Windows 通常会激活某个别的窗口（不一定是发图前的窗口），所以要
    显式还给 ``state.foreground``。若收尾时微信已不在前台，说明用户自己切到了
    别的窗口，此时只最小化微信，不抢焦点。
    """
    ops = ops or OPS
    result: dict[str, Any] = {
        "topmost_cleared": False,
        "restored_blockers": 0,
        "wx_minimized": False,
        "foreground_after": 0,
        "foreground_after_title": "",
    }

    # 必须在动窗口前判断：这条证据区分「前台是我们借来的」和「用户已经切走」。
    try:
        we_borrowed_foreground = int(ops.foreground() or 0) == int(state.hwnd or 0)
    except Exception as exc:  # noqa: BLE001
        we_borrowed_foreground = False
        log.warning("读取收尾前前台窗口失败: %r", exc)

    try:
        gui.restore_zorder()
        result["topmost_cleared"] = True
    except Exception as exc:  # noqa: BLE001
        log.warning("取消微信置顶失败: %r", exc)

    try:
        result["restored_blockers"] = int(gui.restore_blockers() or 0)
    except Exception as exc:  # noqa: BLE001
        log.warning("还原遮挡窗口失败: %r", exc)

    try:
        if state.hwnd and ops.is_window(state.hwnd):
            ops.minimize(state.hwnd)
            ops.sleep(0.15)
            result["wx_minimized"] = bool(ops.is_iconic(state.hwnd))
    except Exception as exc:  # noqa: BLE001
        log.warning("最小化微信失败: %r", exc)

    try:
        foreground_after = int(ops.foreground() or 0)
        previous = int(state.foreground or 0)
        if (
            we_borrowed_foreground
            and previous
            and previous != state.hwnd
            and ops.is_window(previous)
            and ops.is_visible(previous)
            and not ops.is_iconic(previous)
            and foreground_after != previous
        ):
            ops.set_foreground(previous)
            ops.sleep(0.1)
            foreground_after = int(ops.foreground() or 0)
        result["foreground_after"] = foreground_after
        result["foreground_after_title"] = ops.title(foreground_after) if foreground_after else ""
    except Exception as exc:  # noqa: BLE001
        log.warning("恢复前台窗口失败: %r", exc)

    return result


def make_attachment_gui(hwnd: int, uia=None):
    """构造 bridge 托管的 WeChatGUI 子类实例。

    只在需要附件发送时导入 wechatauto，避免测试环境无 vendor 时连 driver
    模块都不能导入。子类不修改 vendor 包内文件。

    ``uia`` 传 driver 已经初始化好的 WeChatUIA。vendor 的 ``_get_uia()`` 首次
    初始化时会走 ``ensure_window() -> _activate() -> SetForegroundWindow``，哪怕
    只是后台发图也会把微信提到前台。复用 driver 的 UIA 可以避开这一步。
    """
    from wechatauto import WeChatGUI

    class BridgeAttachmentGUI(WeChatGUI):
        attachment_mode = "foreground"
        minimize_blocker_refusals = 0
        _shared_uia = None

        def attach_shared_uia(self, uia) -> None:
            """绑定 driver 的 UIA；之后所有 UIA 路径都不再自行激活窗口。"""
            self._shared_uia = uia
            if uia is not None:
                self._uia = uia
                try:
                    self._uia_tried = True
                    self._uia_check_ts = time.time()
                except Exception:  # noqa: BLE001
                    pass

        def _get_uia(self, refresh: bool = False):
            # 后台粘贴只复用已物化的 UIA；不触发 vendor 的激活/热唤醒。
            if self._shared_uia is not None:
                return self._shared_uia
            return super()._get_uia(refresh=refresh)

        def set_attachment_mode(self, mode: str) -> None:
            if mode not in ("background", "foreground"):
                raise ValueError(f"unknown attachment mode: {mode}")
            self.attachment_mode = mode

        def set_current_chat(self, who: str) -> None:
            """由 bridge 在核对过会话标题后同步，避免 vendor 再切一次会话。"""
            self._current_chat = who

        def can_background_send(self) -> bool:
            """纯后台发送的安全前提：窗口活着且 UIA 编辑框读得到。"""
            try:
                return bool(self.is_alive() and self._uia_edit_control() is not None)
            except Exception:  # noqa: BLE001
                return False

        def _minimize_blockers(self) -> int:
            # 硬闸：哪怕以后有 vendor 内部路径再调到这里，也只记账、不压窗口。
            self.minimize_blocker_refusals += 1
            log.warning("拒绝最小化其他窗口：_minimize_blockers 已被 C-22 拦截")
            return 0

        def ensure_visible(self, keep_topmost: bool = True) -> bool:
            """background：不碰窗口；foreground：只前置，绝不最小化遮挡窗口。"""
            if not self.is_alive():
                self._reacquire_main_window()
            if self.attachment_mode == "background":
                return bool(self.is_alive())
            if not self.is_alive():
                return False
            self.bring_to_front(keep_topmost=True)
            time.sleep(0.35)
            self._update_render_rect()
            ok = bool(self.is_alive())
            self._last_visible_ok = ok
            self._last_visible_ts = time.time()
            return ok

        def _open_chat_and_settle(self, who: str) -> bool:
            if self.attachment_mode != "background":
                return super()._open_chat_and_settle(who)
            # 后台模式下只走 UIA；UIA 不可用就返回失败，不落到鼠标/键盘路径。
            try:
                uia = self._get_uia()
            except Exception:  # noqa: BLE001
                uia = None
            if uia is None:
                return False
            for _ in range(5):
                try:
                    if uia.open_chat(who):
                        self._current_chat = who
                        return bool(self.get_input_box())
                except Exception:  # noqa: BLE001
                    log.debug("后台打开会话失败", exc_info=True)
                time.sleep(0.4)
            return False

        def _paste_attachment_and_send(self, path: str, box=None) -> bool:
            if self.attachment_mode != "background":
                return super()._paste_attachment_and_send(path, box)
            # 后台模式禁止 vendor 的回退到真实键盘 Ctrl+V：那会把图片粘到
            # 用户当前前台的应用里。UIA 编辑框不可用就失败。
            edit = self._uia_edit_control()
            if edit is None:
                log.warning("后台附件拒绝：UIA 编辑框不可用")
                return False
            return self._paste_attachment_and_send_uia(edit, path)

    gui = BridgeAttachmentGUI(hwnd=hwnd)
    if uia is not None:
        gui.attach_shared_uia(uia)
    return gui
