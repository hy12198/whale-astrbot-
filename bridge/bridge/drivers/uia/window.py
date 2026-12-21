"""微信窗口定位。

实测（微信 4.2 / Windows）：
  主窗类名 = `Qt51514QWindowIcon`（Qt 5.15.14 窗口），标题 = 「微信」
旧代码里写死的 `mmui::MainWindow` / `WeChatMainWndForPC` 是更早版本或子控件，
不能只按类名判断，要结合标题。
"""

from __future__ import annotations

import logging
from typing import Callable

log = logging.getLogger("bridge.uia.window")

_MAIN_CLASS_HINTS = ("mmui::MainWindow", "WeChatMainWndForPC")


def _looks_like_main(cls: str, title: str) -> bool:
    if any(hint in cls for hint in _MAIN_CLASS_HINTS):
        return True
    # 微信 4.x 是 Qt 窗口，标题就是「微信」（也可能带未读数字）
    return bool(title) and cls.startswith("Qt") and "微信" in title


def find_main_windows(
    enum_windows: Callable | None = None,
    get_class: Callable | None = None,
    get_title: Callable | None = None,
) -> list[int]:
    """返回所有像「微信主窗」的句柄。参数可注入，方便单测。"""
    handles: list[int] = []
    if enum_windows is None or get_class is None or get_title is None:
        import win32gui  # 延迟导入：只有真机才需要

        enum_windows = win32gui.EnumWindows
        get_class = win32gui.GetClassName
        get_title = win32gui.GetWindowText

    def _cb(hwnd, _):
        try:
            cls = get_class(hwnd)
            title = get_title(hwnd)
        except Exception:  # noqa: BLE001
            return True
        if _looks_like_main(cls, title):
            handles.append(int(hwnd))
        return True

    enum_windows(_cb, None)
    return handles


def window_alive(hwnd: int) -> bool:
    if not hwnd:
        return False
    try:
        import win32gui

        return bool(win32gui.IsWindow(hwnd))
    except Exception:  # noqa: BLE001
        return False


def window_title(hwnd: int) -> str:
    try:
        import win32gui

        return win32gui.GetWindowText(hwnd) or ""
    except Exception:  # noqa: BLE001
        return ""
