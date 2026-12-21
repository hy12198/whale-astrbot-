"""真机发送冒烟：切到「文件传输助手」→ 发一条自测消息。

安全设计：
- 只发「文件传输助手」（不会打扰任何联系人）
- 发送前确认输入框为空
- 发送后回读输入框是否清空
- 全程零焦点（PostMessage，不 SetForegroundWindow）
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

TARGET = "文件传输助手"
TEXT = "桥接冒烟测试，忽略这条"


def _find_session(win, name: str):
    for ctrl in win.descendants(control_type="ListItem"):
        try:
            if name in str(ctrl.window_text() or ""):
                return ctrl
        except Exception:  # noqa: BLE001
            continue
    return None


def main() -> int:
    import win32gui

    from bridge.drivers.uia.controls import (
        find_chat_input,
        read_value,
        restore_screen_reader,
        set_screen_reader,
        set_value,
    )
    from bridge.drivers.uia.encoding import encode_utf16
    from bridge.drivers.uia.focus import set_focus
    from bridge.drivers.uia.window import find_main_windows

    handles = find_main_windows()
    if not handles:
        print("[X] 没找到微信主窗口")
        return 1
    hwnd = handles[0]
    print(f"[OK] hwnd={hwnd}")

    prev = set_screen_reader(True)
    try:
        from pywinauto import Application

        app = Application(backend="uia").connect(handle=hwnd, timeout=5)
        win = app.window(handle=hwnd)

        session = _find_session(win, TARGET)
        if session is None:
            print(f"[X] 找不到会话：{TARGET}")
            return 2

        # 点击会话：优先 UIA Invoke（不动鼠标），失败再真实点击
        try:
            session.invoke()
            print("[OK] 用 UIA Invoke 切换会话")
        except Exception:  # noqa: BLE001
            session.click_input()
            print("[OK] 用真实点击切换会话")
        time.sleep(1.5)

        # 切换会话后控件树会重建，必须重新定位输入框
        ctrl = find_chat_input(hwnd)
        if ctrl is None:
            print("[X] 找不到输入框")
            return 3
        if read_value(ctrl).strip():
            print("[X] 输入框有内容，拒绝发送")
            return 4

        # 切会话后焦点在消息列表上：用 UIA SetFocus 把焦点给输入框
        try:
            ctrl.set_focus()
            time.sleep(0.3)
            print("[OK] UIA SetFocus 到输入框")
        except Exception as exc:  # noqa: BLE001
            print(f"[..] SetFocus 失败：{exc!r}")

        # 打字（WM_CHAR 发主窗，焦点已在输入框）
        set_focus(win32gui.PostMessage, hwnd, 0)
        for unit in encode_utf16(TEXT):
            win32gui.PostMessage(hwnd, 0x0102, unit, 0)
            time.sleep(0.02)
        time.sleep(0.3)
        typed = read_value(ctrl)
        print(f"[..] 写入后读回长度={len(typed)} | {'OK' if TEXT in typed else 'MISMATCH'}")

        # Enter：WM_KEYDOWN/WM_CHAR 发主窗都不触发发送（实测），
        # 改用 pywinauto 的真实键盘事件（焦点已在输入框）
        try:
            ctrl.type_keys("{ENTER}")
            print("[OK] type_keys ENTER")
        except Exception as exc:  # noqa: BLE001
            print(f"[..] type_keys 失败：{exc!r}")
        time.sleep(1.0)

        after = read_value(ctrl)
        ok = not after.strip()
        print(f"[..] Enter 后输入框长度={len(after)} | {'OK（已提交）' if ok else 'DIRTY'}")
        if not ok:
            set_value(ctrl, "")
        return 0 if ok else 5
    finally:
        restore_screen_reader(prev)


if __name__ == "__main__":
    sys.exit(main())
