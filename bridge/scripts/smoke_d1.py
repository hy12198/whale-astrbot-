"""D1 验证：vendor 找控件（物化）+ 自己的 WM_CHAR 零焦点发送。

流程：
  1. WeChatUIA.ensure_window()  → vendor 的完整物化
  2. open_chat("文件传输助手")   → 切会话
  3. _chat_input()              → 拿到聊天输入框（vendor 物化后才看得到）
  4. WM_CHAR 打字 + Enter       → 零焦点发送
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, r"D:\whale-astrbot\python\Lib\site-packages")

TARGET = "文件传输助手"
TEXT = "D1 零焦点测试"


def main() -> int:
    import win32api
    import win32con

    from bridge.drivers.uia.window import find_main_windows
    from wechatauto.uia_driver import WeChatUIA

    hwnd = find_main_windows()[0]
    print(f"[OK] hwnd={hwnd}")

    uia = WeChatUIA(hwnd=hwnd)
    if not uia.ensure_window():
        print("[X] ensure_window 失败")
        return 1

    if not uia.open_chat(TARGET):
        print(f"[X] 切换会话失败：{TARGET}")
        return 2
    print(f"[OK] 已切到 {TARGET}")
    time.sleep(0.5)

    box = uia._chat_input()
    if box is None:
        print("[X] 找不到聊天输入框")
        return 3
    print(f"[OK] 输入框: {box.ClassName} rect={(box.BoundingRectangle.left, box.BoundingRectangle.top)}")

    # 读当前值（uiautomation 的 ValuePattern）
    try:
        before = box.GetValuePattern().Value or ""
    except Exception:  # noqa: BLE001
        before = ""
    if before.strip():
        print(f"[X] 输入框有内容，拒绝覆盖：{before[:30]!r}")
        return 4

    # WM_CHAR 打字（UTF-16 码元）到主窗
    raw = TEXT.encode("utf-16-le")
    for i in range(0, len(raw), 2):
        unit = raw[i] | (raw[i + 1] << 8)
        win32api.PostMessage(hwnd, win32con.WM_CHAR, unit, 0)
        time.sleep(0.02)
    time.sleep(0.4)

    try:
        typed = box.GetValuePattern().Value or ""
    except Exception:  # noqa: BLE001
        typed = ""
    print(f"[..] 写入后长度={len(typed)} | {'OK' if TEXT in typed else 'MISMATCH: ' + repr(typed[:30])}")

    # Enter（带扫描码的标准键盘消息）
    win32api.PostMessage(hwnd, win32con.WM_KEYDOWN, 0x0D, 0x001C0001)
    time.sleep(0.06)
    win32api.PostMessage(hwnd, win32con.WM_KEYUP, 0x0D, 0xC01C0001)
    time.sleep(1.2)

    try:
        after = box.GetValuePattern().Value or ""
    except Exception:  # noqa: BLE001
        after = ""
    ok = not after.strip()
    print(f"[..] Enter 后长度={len(after)} | {'OK（已提交）' if ok else 'DIRTY: ' + repr(after[:30])}")
    return 0 if ok else 5


if __name__ == "__main__":
    sys.exit(main())
