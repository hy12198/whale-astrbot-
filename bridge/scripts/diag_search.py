"""探测：不切会话时，控件树里的 Edit 和「搜索」相关控件。"""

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

        edits = [c for c in win.descendants(control_type="Edit")]
        print(f"[..] Edit 控件 {len(edits)} 个：")
        for e in edits:
            try:
                print(
                    f"     aid={str(e.automation_id() or '')!r} "
                    f"name={str(e.window_text() or '')[:20]!r} "
                    f"class={str(e.class_name() or '')!r}"
                )
            except Exception:  # noqa: BLE001
                pass

        print("[..] 名字含「搜索」的控件：")
        for c in win.descendants():
            try:
                name = str(c.window_text() or "")
                if "搜索" in name:
                    print(
                        f"     type={str(c.element_info.control_type or '')!r} "
                        f"name={name[:20]!r} aid={str(c.automation_id() or '')!r}"
                    )
            except Exception:  # noqa: BLE001
                continue
        return 0
    finally:
        restore_screen_reader(prev)


if __name__ == "__main__":
    sys.exit(main())
