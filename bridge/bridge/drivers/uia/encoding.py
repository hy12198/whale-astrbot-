"""WM_CHAR 编码：微信 4.2 起按 UTF-16 码元，之前按 GBK 字节。

旧桥接的实测结论（详见 docs/微信消息后台发送.md §4.7）：
- 4.1 及以前：WM_CHAR 的 wParam 按 GBK **字节**解释
- 4.2 起：按 **UTF-16 码元**解释（中文一个字 = 1 个 wParam，emoji 走代理对）
- 腾讯可能热更新换语义而版本号不变 → **必须实测**，不能只信版本号
"""

from __future__ import annotations

from typing import Callable

PROBE_TEXT = "鲸"


def encode_utf16(text: str) -> list[int]:
    """UTF-16LE 码元序列（代理对已展开）。"""
    raw = text.encode("utf-16-le")
    return [raw[i] | (raw[i + 1] << 8) for i in range(0, len(raw), 2)]


def encode_gbk(text: str) -> list[int]:
    """GBK 字节序列（编不了的字符用 ? 代替，绝不整条丢）。"""
    return list(text.encode("gbk", errors="replace"))


def encode(text: str, mode: str) -> list[int]:
    if mode == "gbk":
        return encode_gbk(text)
    return encode_utf16(text)


def detect_char_mode(
    probe: Callable[[str, str], str],
    candidates: tuple[str, ...] = ("utf16", "gbk"),
) -> str:
    """实测输入框认哪种编码。

    probe(mode, text) -> 读回来的文本。对得上就选它；都失败兜底 utf16
    （4.2+ 是主流；4.1 的用户会在首次发送时暴露乱码，日志会记）。
    """
    for mode in candidates:
        try:
            got = probe(mode, PROBE_TEXT)
        except Exception:  # noqa: BLE001
            continue
        if got and PROBE_TEXT in got:
            return mode
    return "utf16"
