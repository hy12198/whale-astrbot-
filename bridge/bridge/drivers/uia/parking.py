"""屏幕外中转：微信最小化/托盘时，把窗口挪到屏幕外操作，发完复位。

为什么不是「还原窗口」：还原会抢前台；挪到屏幕外只是改位置，不激活。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

PARK_MARGIN = 120


@dataclass(frozen=True, slots=True)
class WindowRect:
    left: int
    top: int
    right: int
    bottom: int


def park(
    get_rect: Callable[[], WindowRect],
    set_pos: Callable[[int, int], None],
    screen_width: int = 1920,
) -> WindowRect:
    """把窗口挪到主屏右侧外；返回原位置，供 restore() 用。"""
    rect = get_rect()
    set_pos(rect.left + screen_width + PARK_MARGIN, rect.top)
    return rect


def restore(rect: WindowRect, set_pos: Callable[[int, int], None]) -> None:
    set_pos(rect.left, rect.top)
