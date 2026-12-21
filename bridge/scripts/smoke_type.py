"""真机打字冒烟：写「鲸」→ 读回 → 清空。不按 Enter，不发送。

安全前置：输入框必须为空才继续（不会覆盖主人正在打的字）。

用法：
  D:\\whale-astrbot\\python\\python.exe scripts\\smoke_type.py
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    import win32gui

    from bridge.drivers.uia.controls import (
        count_nodes,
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
        print(f"[..] 节点数={count_nodes(hwnd)}")
        ctrl = find_chat_input(hwnd)
        if ctrl is None:
            print("[X] 找不到输入框")
            return 1

        before = read_value(ctrl)
        if before.strip():
            print(f"[X] 输入框里有内容（{len(before)} 字），拒绝覆盖，请先清空")
            return 2
        print("[OK] 输入框为空，开始打字")

        want = "鲸"
        set_focus(win32gui.PostMessage, hwnd, 0)
        for unit in encode_utf16(want):
            win32gui.PostMessage(hwnd, 0x0102, unit, 0)  # WM_CHAR
            time.sleep(0.02)
        time.sleep(0.3)

        got = read_value(ctrl)
        ok = want in got
        print(f"[..] 读回 = {got!r} | 期望包含 {want!r} | {'OK' if ok else 'MISMATCH'}")

        set_value(ctrl, "")
        time.sleep(0.2)
        after = read_value(ctrl)
        print(f"[..] 清空后长度 = {len(after)} | {'OK' if not after.strip() else 'DIRTY'}")

        return 0 if ok and not after.strip() else 3
    finally:
        restore_screen_reader(prev)


if __name__ == "__main__":
    sys.exit(main())
