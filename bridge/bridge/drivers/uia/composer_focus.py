# -*- coding: utf-8 -*-
"""C-23：输入框没焦点时，用 PostMessage 鼠标点击把键盘焦点放回输入框。

为什么不直接 UIA SetFocus：实测 SetFocus 会把最小化/后台的微信激活到前台。
为什么不用屏幕外中转：最小化时窗口坐标无效，点输入框前必须先把窗口显示出来；
用 ``SW_SHOWNOACTIVATE`` 显示不会改前台，点完立即恢复最小化/隐藏。

不调用 SetForegroundWindow / SetFocus / SetCursorPos / SendInput / mouse_event。
"""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
MK_LBUTTON = 0x0001

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SW_MINIMIZE = 6


@dataclass(frozen=True, slots=True)
class WindowShowState:
    hwnd: int
    visible: bool
    minimized: bool
    foreground: int


def capture_window_show_state(hwnd: int) -> WindowShowState:
    import win32gui

    return WindowShowState(
        hwnd=int(hwnd),
        visible=bool(win32gui.IsWindowVisible(hwnd)),
        minimized=bool(win32gui.IsIconic(hwnd)),
        foreground=int(win32gui.GetForegroundWindow() or 0),
    )


def show_without_activation(state: WindowShowState) -> bool:
    """最小化/隐藏时临时显示；返回是否动过显示状态。不改前台。"""
    if state.visible and not state.minimized:
        return False
    import win32gui

    win32gui.ShowWindow(state.hwnd, SW_SHOWNOACTIVATE)
    time.sleep(0.5)
    return True


def click_screen_point(hwnd: int, screen_x: int, screen_y: int, settle: float = 0.07) -> bool:
    """向微信主窗投一条鼠标消息（客户区坐标由屏幕坐标换算）。"""
    import win32api

    user32 = ctypes.windll.user32
    pt = wintypes.POINT(int(screen_x), int(screen_y))
    if not user32.ScreenToClient(hwnd, ctypes.byref(pt)):
        return False
    lp = ((pt.y & 0xFFFF) << 16) | (pt.x & 0xFFFF)
    win32api.PostMessage(hwnd, WM_MOUSEMOVE, 0, lp)
    time.sleep(0.05)
    win32api.PostMessage(hwnd, WM_LBUTTONDOWN, MK_LBUTTON, lp)
    time.sleep(settle)
    win32api.PostMessage(hwnd, WM_LBUTTONUP, 0, lp)
    return True


def restore_window_show_state(state: WindowShowState, changed: bool) -> None:
    """把临时显示/还原的微信放回原来的最小化/隐藏状态。

    如果微信现在已经是前台，说明用户在我们操作期间切到了它，这时不要替用户
    把窗口藏回去；否则按原状态恢复，保证用户看到的东西不被留下。
    """
    if not changed:
        return
    import win32gui

    try:
        if int(win32gui.GetForegroundWindow() or 0) == state.hwnd:
            return
    except Exception:  # noqa: BLE001
        pass
    try:
        if not state.visible:
            win32gui.ShowWindow(state.hwnd, SW_HIDE)
        elif state.minimized:
            win32gui.ShowWindow(state.hwnd, SW_MINIMIZE)
    except Exception:  # noqa: BLE001
        pass


def focus_composer_by_click(uia: Any, hwnd: int, *, attempts: int = 2) -> bool:
    """用鼠标消息点聊天输入框，拿键盘焦点；窗口状态保持原样。

    返回 True 表示点击后输入框已有键盘焦点（恢复最小化后也确认过一次）。
    失败时窗口状态也会还原；调用方仍可回退旧的 SetFocus 路径。
    """
    state = capture_window_show_state(hwnd)
    changed = show_without_activation(state)
    try:
        for _ in range(max(1, int(attempts))):
            box = uia._chat_input()
            if box is None:
                return False
            try:
                rect = box.BoundingRectangle
                if rect.right <= rect.left or rect.bottom <= rect.top:
                    return False
                sx = int((rect.left + rect.right) / 2)
                sy = int((rect.top + rect.bottom) / 2)
            except Exception:  # noqa: BLE001
                return False
            if not click_screen_point(hwnd, sx, sy):
                return False
            time.sleep(0.35)
            try:
                if bool(box.HasKeyboardFocus):
                    break
            except Exception:  # noqa: BLE001
                return False
        else:
            return False
    finally:
        restore_window_show_state(state, changed)

    # 恢复最小化/隐藏后再确认一次焦点：真机实测点击后立刻最小化，焦点还在输入框。
    try:
        box = uia._chat_input()
        return bool(box is not None and box.HasKeyboardFocus)
    except Exception:  # noqa: BLE001
        return False
