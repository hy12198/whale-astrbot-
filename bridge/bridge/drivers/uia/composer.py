"""输入框读写（UIA ValuePattern）。

全部通过注入，方便单测；真机由 driver 传入 pywin32/comtypes 的实现。
发送前必须确认「框是空的」——有残留就 DRAFT_DIRTY，绝不清空主人的草稿。
"""

from __future__ import annotations

from typing import Callable


class Composer:
    def __init__(
        self,
        read_value: Callable[[], str],
        set_value: Callable[[str], None],
    ) -> None:
        self._read = read_value
        self._set = set_value

    def read(self) -> str:
        try:
            return self._read() or ""
        except Exception:  # noqa: BLE001
            return ""

    def is_blank(self) -> bool:
        return not self.read().strip()

    def clear(self) -> bool:
        """清空以「探测编码」用；返回是否清干净。"""
        self._set("")
        return self.is_blank()
