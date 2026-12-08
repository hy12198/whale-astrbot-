r"""启动前路径体检（L9：硬编码路径的兜底）。

插件里大量写死 D:\whale-girl / D:\whale-astrbot / D:\DeepSeekHarness。
换机器或目录被挪走时，改代码不如先让启动脚本喊一声。

用法：python check-paths.py
退出码 0 = 全部存在；1 = 有缺失（不阻断启动，只提示）。
"""

import sys
from pathlib import Path

REQUIRED = [
    ("旧家根目录", r"D:\whale-girl"),
    ("旧家 Node", r"D:\whale-girl\runtime\node.exe"),
    ("浏览器 CLI", r"D:\whale-girl\data\cli-anything\browser-cli.js"),
    ("ffmpeg", r"D:\whale-girl\runtime\ffmpeg\bin\ffmpeg.exe"),
    ("旧家 Python", r"D:\whale-girl\runtime\python\python.exe"),
    ("旧家图库", r"D:\whale-girl\data\stickers"),
    ("旧家记忆", r"D:\whale-girl\data\memory\chats"),
    ("新家根目录", r"D:\whale-astrbot"),
    ("AstrBot 源码", r"D:\whale-astrbot\AstrBot"),
    ("新家 venv", r"D:\whale-astrbot\venv\Scripts\python.exe"),
    ("API Key", r"D:\whale-astrbot\.api-key"),
    ("星汐档案", r"D:\DeepSeekHarness\memory"),
    ("星汐记忆卡", r"D:\DeepSeekHarness\memory\记忆卡.md"),
]


def main() -> int:
    missing = []
    for name, raw in REQUIRED:
        path = Path(raw)
        if not path.exists():
            missing.append((name, raw))
    if not missing:
        print("[paths] 全部就绪")
        return 0
    print("[paths] 以下路径缺失（相关功能会降级）：")
    for name, raw in missing:
        print(f"  - {name}: {raw}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
