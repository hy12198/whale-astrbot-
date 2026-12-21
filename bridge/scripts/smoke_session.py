"""探测会话列表：找到「文件传输助手」但不点击。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    from bridge.drivers.uia.controls import restore_screen_reader, set_screen_reader
    from bridge.drivers.uia.window import find_main_windows

    handles = find_main_windows()
    if not handles:
        print("[X] 没找到微信主窗口")
        return 1
    hwnd = handles[0]

    prev = set_screen_reader(True)
    try:
        from pywinauto import Application

        app = Application(backend="uia").connect(handle=hwnd, timeout=5)
        win = app.window(handle=hwnd)

        target = "文件传输助手"
        hits = []
        for ctrl in win.descendants():
            try:
                name = str(ctrl.window_text() or "")
                ctype = str(ctrl.element_info.control_type or "")
            except Exception:  # noqa: BLE001
                continue
            if target in name:
                hits.append((ctype, name[:30], ctrl))

        print(f"[..] 命中 {len(hits)} 个控件包含「{target}」")
        for ctype, name, _ in hits[:8]:
            print(f"     {ctype} | {name}")

        if not hits:
            # 打印会话列表区域的前几个 ListItem，看看结构
            items = [c for c in win.descendants(control_type="ListItem")][:12]
            print(f"[..] ListItem 共 {len(items)} 个（前 12）：")
            for it in items:
                try:
                    print("     ", str(it.window_text() or "")[:40])
                except Exception:  # noqa: BLE001
                    pass
        return 0 if hits else 2
    finally:
        restore_screen_reader(prev)


if __name__ == "__main__":
    sys.exit(main())
