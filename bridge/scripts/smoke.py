"""冒烟：不发送任何消息，只检查环境。

用法：
  D:\\whale-astrbot\\python\\python.exe scripts\\smoke.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    try:
        import win32gui  # noqa: F401
    except ImportError:
        print("[X] pywin32 没装（用 D:\\whale-astrbot\\python\\python.exe -m pip install pywin32）")
        return 1

    from bridge.drivers.uia.window import find_main_windows, window_title

    handles = find_main_windows()
    if not handles:
        print("[X] 没找到微信主窗口")
        return 1
    for hwnd in handles:
        print(f"[OK] hwnd={hwnd} title={window_title(hwnd)!r}")
    print(f"[OK] pywin32 版本可用；找到 {len(handles)} 个主窗口")
    return 0


if __name__ == "__main__":
    sys.exit(main())
