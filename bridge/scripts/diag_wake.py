"""验证 wechatauto.accessibility.wake() 能否在切换会话后恢复控件树。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    from bridge.drivers.uia.controls import count_nodes, restore_screen_reader, set_screen_reader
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
        for ctrl in win.descendants(control_type="ListItem"):
            if "文件传输助手" in str(ctrl.window_text() or ""):
                ctrl.invoke()
                break
        time.sleep(1.0)
        print(f"[..] 切换后节点={count_nodes(hwnd)}")

        try:
            from wechatauto.accessibility import wake

            wake([hwnd], set_flag=True, verify=False)
            print("[OK] wake() 已调用")
        except Exception as exc:  # noqa: BLE001
            print(f"[X] wake() 失败：{exc!r}")
            return 2

        time.sleep(1.5)
        print(f"[..] wake 后节点={count_nodes(hwnd)}")

        from pywinauto import Application as App2

        app2 = App2(backend="uia").connect(handle=hwnd, timeout=5)
        win2 = app2.window(handle=hwnd)
        edits = [c for c in win2.descendants(control_type="Edit")]
        print(f"[..] Edit 数={len(edits)}")
        for e in edits[:5]:
            print(f"     aid={str(e.automation_id() or '')!r} name={str(e.window_text() or '')[:15]!r}")
        return 0
    finally:
        restore_screen_reader(prev)


if __name__ == "__main__":
    sys.exit(main())
