"""伪造焦点：键盘消息本身不穿透，必须先让输入框以为有焦点。

只发 WM_SETFOCUS（0x0007）。**绝不发 WM_ACTIVATE** ——
旧桥接实测：发了之后窗口真的会被激活到前台，整个零焦点方案失效。
"""

from __future__ import annotations

from typing import Callable

WM_SETFOCUS = 0x0007


def set_focus(post_message: Callable, hwnd: int, control_handle: int = 0) -> None:
    """把「焦点」用窗口消息假装给输入框。"""
    post_message(hwnd, WM_SETFOCUS, int(control_handle), 0)
