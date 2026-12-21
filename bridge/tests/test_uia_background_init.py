"""C-23：文字通道初始化 UIA 时，不能调用 vendor 的 ensure_window()。

vendor 的 ensure_window() 会走 _activate()/SetForegroundWindow，把微信抢到
前台。纯文字发送必须在后台初始化，只做「找窗 + 物化」。
"""

from __future__ import annotations

import sys
import types

from bridge.drivers.base import Account
from bridge.drivers.uia import driver as driver_module
from bridge.drivers.uia.driver import UiaDriver


class _FakeWin:
    def __init__(self, hwnd: int):
        self.NativeWindowHandle = hwnd


class _FakeVendorUIA:
    ensure_window_called = False

    def __init__(self, hwnd=None):
        self.hwnd = hwnd
        self._win = None
        self.materialize_calls = 0

    def _find_main(self):
        return self._win

    def ensure_materialized(self, timeout=6.0):
        self.materialize_calls += 1
        if self.hwnd == 222:
            self._win = _FakeWin(self.hwnd)
            return True
        return False

    def ensure_window(self, *args, **kwargs):
        _FakeVendorUIA.ensure_window_called = True
        raise AssertionError("ensure_window() 会把微信抢到前台，不能调用")


def test_ensure_uia_does_not_activate_window(monkeypatch):
    _FakeVendorUIA.ensure_window_called = False

    fake_pkg = types.ModuleType("wechatauto")
    fake_mod = types.ModuleType("wechatauto.uia_driver")
    fake_mod.WeChatUIA = _FakeVendorUIA
    fake_pkg.uia_driver = fake_mod
    monkeypatch.setitem(sys.modules, "wechatauto", fake_pkg)
    monkeypatch.setitem(sys.modules, "wechatauto.uia_driver", fake_mod)
    monkeypatch.setattr(driver_module, "find_main_windows", lambda: [111, 222])

    driver = UiaDriver(Account(wxid="me", name="me"), db=None)
    driver._hwnd = 0

    uia = driver._ensure_uia()

    assert uia.hwnd == 222
    assert driver._hwnd == 222
    assert driver._uia is uia
    assert uia._win is not None
    assert uia._win.NativeWindowHandle == 222
    assert uia.materialize_calls == 1
    assert _FakeVendorUIA.ensure_window_called is False
