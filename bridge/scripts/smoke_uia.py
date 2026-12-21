"""UIA 只读冒烟：物化控件树 → 找输入框 → 读当前内容（不写、不发）。

用法：
  D:\\whale-astrbot\\python\\python.exe scripts\\smoke_uia.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    from bridge.drivers.uia.controls import (
        count_nodes,
        find_chat_input,
        read_value,
        restore_screen_reader,
        set_screen_reader,
    )
    from bridge.drivers.uia.window import find_main_windows

    handles = find_main_windows()
    if not handles:
        print("[X] 没找到微信主窗口")
        return 1
    hwnd = handles[0]
    print(f"[OK] hwnd={hwnd}")

    prev = set_screen_reader(True)
    try:
        nodes = count_nodes(hwnd)
        print(f"[..] 控件树节点数 = {nodes}（>2 才算物化成功）")
        ctrl = find_chat_input(hwnd)
        if ctrl is None:
            print("[X] 没找到 chat_input_field（可能需要 vendor 热激活）")
            return 1
        value = read_value(ctrl)
        print(f"[OK] 找到输入框；当前内容长度 = {len(value)}")
        if value:
            print(f"     预览: {value[:40]!r}")
    finally:
        restore_screen_reader(prev)
    return 0


if __name__ == "__main__":
    sys.exit(main())
