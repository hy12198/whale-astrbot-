"""UIA 控件查找（pywinauto）。

微信 4.x 的 Qt 控件树默认只暴露 2 个节点，需要「物化」：
  1. SPI_SETSCREENREADER（系统参数，进程退出还原）
  2. 若仍不够，走 vendor 的热激活（wechatauto.accessibility.wake）

本模块只负责：物化 → 找 chat_input_field → 读写。
"""

from __future__ import annotations

import ctypes
import logging

log = logging.getLogger("bridge.uia.controls")

SPI_SETSCREENREADER = 0x0047
SPI_GETSCREENREADER = 0x0046
INPUT_AUTOMATION_ID = "chat_input_field"


def set_screen_reader(on: bool = True) -> bool:
    """开启辅助功能标记（让 Qt 暴露控件树）；返回之前的状态，供还原。"""
    try:
        prev = ctypes.c_int(0)
        ctypes.windll.user32.SystemParametersInfoW(SPI_GETSCREENREADER, 0, ctypes.byref(prev), 0)
        ctypes.windll.user32.SystemParametersInfoW(SPI_SETSCREENREADER, 1 if on else 0, None, 0)
        return bool(prev.value)
    except Exception as exc:  # noqa: BLE001
        log.warning("SPI_SETSCREENREADER failed: %r", exc)
        return False


def restore_screen_reader(prev: bool) -> None:
    try:
        ctypes.windll.user32.SystemParametersInfoW(SPI_SETSCREENREADER, 1 if prev else 0, None, 0)
    except Exception:  # noqa: BLE001
        pass


def count_nodes(hwnd: int) -> int:
    """数控件树节点（>2 说明物化成功）。"""
    try:
        from pywinauto import Application

        app = Application(backend="uia").connect(handle=hwnd, timeout=5)
        win = app.window(handle=hwnd)
        return len(win.descendants())
    except Exception as exc:  # noqa: BLE001
        log.warning("count_nodes failed: %r", exc)
        return 0


def find_chat_input(hwnd: int):
    """返回输入框 control（pywinauto UIA wrapper），找不到返回 None。

    匹配三条（缺一不可，全踩过）：
    - `chat_input_field`：切会话前稳定存在
    - `mmui::XValidatorTextEdit`：切会话后 aid/name 会变空，但 class 不变
    - 名字含「输入」：兜底
    """
    try:
        from pywinauto import Application

        app = Application(backend="uia").connect(handle=hwnd, timeout=5)
        win = app.window(handle=hwnd)
        for ctrl in win.descendants(control_type="Edit"):
            try:
                aid = str(ctrl.automation_id() or "")
                cls = str(ctrl.class_name() or "")
                name = str(ctrl.window_text() or "")
            except Exception:  # noqa: BLE001
                continue
            if (
                INPUT_AUTOMATION_ID in aid
                or "XValidatorTextEdit" in cls
                or "输入" in name
            ):
                return ctrl
    except Exception as exc:  # noqa: BLE001
        log.warning("find_chat_input failed: %r", exc)
    return None


def read_value(ctrl) -> str:
    try:
        return ctrl.get_value() or ""
    except Exception:  # noqa: BLE001
        try:
            return ctrl.window_text() or ""
        except Exception:  # noqa: BLE001
            return ""


def set_value(ctrl, text: str) -> None:
    ctrl.set_edit_text(text)
