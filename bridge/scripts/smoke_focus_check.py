"""验证：vendor 的 open_chat 切换会话是否抢前台。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, r"D:\whale-astrbot\python\Lib\site-packages")


def main() -> int:
    import win32gui
    import win32process

    from bridge.drivers.uia.window import find_main_windows
    from wechatauto.uia_driver import WeChatUIA

    hwnd = find_main_windows()[0]
    uia = WeChatUIA(hwnd=hwnd)
    if not uia.ensure_window():
        print("[X] ensure_window 失败")
        return 1

    def fg_desc() -> str:
        fg = win32gui.GetForegroundWindow()
        try:
            _, pid = win32process.GetWindowThreadProcessId(fg)
            import psutil

            name = psutil.Process(pid).name()
        except Exception:  # noqa: BLE001
            name = "?"
        title = win32gui.GetWindowText(fg)
        return f"{fg} {name} {title[:20]!r}"

    print("切换前前台:", fg_desc())
    before = win32gui.GetForegroundWindow()

    ok = uia.open_chat("文件传输助手")
    time.sleep(0.8)
    after = win32gui.GetForegroundWindow()
    print("切换后前台:", fg_desc())

    if before == after:
        print("[OK] open_chat 没有抢前台")
        return 0
    if after == hwnd:
        print("[X] open_chat 把微信拉到了前台（需要换成 PostMessage 点击）")
        return 2
    print(f"[..] 前台变了，但不是微信：{after}")
    return 3


if __name__ == "__main__":
    sys.exit(main())
