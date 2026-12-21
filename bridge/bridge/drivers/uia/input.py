"""键盘输入：WM_CHAR 逐字投递（不抢前台）。

为什么不用 SendInput：SendInput 会改全局输入状态，双开/远程时打架。
WM_CHAR 是窗口消息，只对目标窗口生效。
"""

from __future__ import annotations

import logging
import time

log = logging.getLogger("bridge.uia.input")

WM_CHAR = 0x0102
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101


def type_units(post_message, hwnd: int, text: str, char_gap_s: float = 0.03) -> int:
    """把文本逐字 PostMessage 到窗口；返回投递的字符数。

    `post_message` 注入，测试里可以用假的收集调用；真机传 win32gui.PostMessage。
    """
    sent = 0
    for ch in text:
        if ch == "\n":
            # 微信里 Enter 是发送，换行要用 Shift+Enter；这里不处理，
            # 由上层把 \n 折成空格（旧桥接也是这么干的）。
            post_message(hwnd, WM_CHAR, ord(" "), 0)
        else:
            post_message(hwnd, WM_CHAR, ord(ch), 0)
        sent += 1
        if char_gap_s > 0:
            time.sleep(char_gap_s)
    return sent


def press_enter(post_message, hwnd: int) -> None:
    """按一次 Enter（发送）。"""
    post_message(hwnd, WM_KEYDOWN, 0x0D, 0)
    post_message(hwnd, WM_KEYUP, 0x0D, 0)
