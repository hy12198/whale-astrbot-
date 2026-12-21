"""诊断：切换会话后，输入框控件长什么样。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    from bridge.drivers.uia.controls import (
        count_nodes,
        restore_screen_reader,
        set_screen_reader,
    )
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
        session = None
        for ctrl in win.descendants(control_type="ListItem"):
            if target in str(ctrl.window_text() or ""):
                session = ctrl
                break
        if session is None:
            print("[X] 找不到会话")
            return 2
        session.invoke()
        print("[OK] 已切换")
        time.sleep(2.0)

        # 重新连接（控件树可能重建）
        app2 = Application(backend="uia").connect(handle=hwnd, timeout=5)
        win2 = app2.window(handle=hwnd)
        print(f"[..] 切换后节点数={count_nodes(hwnd)}")

        edits = [c for c in win2.descendants(control_type="Edit")]
        print(f"[..] Edit 控件 {len(edits)} 个：")
        for e in edits[:10]:
            try:
                print(f"     aid={str(e.automation_id() or '')!r} name={str(e.window_text() or '')[:20]!r}")
            except Exception:  # noqa: BLE001
                pass
        return 0
    finally:
        restore_screen_reader(prev)


if __name__ == "__main__":
    sys.exit(main())
