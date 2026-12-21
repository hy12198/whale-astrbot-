"""C-22：发图不最小化其他窗口，发完最小化微信。"""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

import bridge.drivers.uia.driver as driver_mod
from bridge.drivers.base import Account, AttachmentKind
from bridge.drivers.uia.attachment_window import (
    WindowState,
    capture_window_state,
    make_attachment_gui,
    release_foreground,
)
from bridge.drivers.uia.driver import UiaDriver
from bridge.models import SendResult
from bridge.services.sticker import StickerService


class _Response:
    def __init__(self, success=True, message=""):
        self.success = success
        self.message = message


class _FakeGui:
    """只记录窗口动作的 GUI 替身。"""

    def __init__(self, success=True, background_ok=True, raise_send=False):
        self.success = success
        self.background_ok = background_ok
        self.raise_send = raise_send
        self.mode = None
        self.current_chat = None
        self.sent = []
        self.zorder_restored = 0
        self.blockers_restored = 0
        self.minimize_blocker_refusals = 0

    def set_attachment_mode(self, mode):
        self.mode = mode

    def set_current_chat(self, who):
        self.current_chat = who

    def can_background_send(self):
        return self.background_ok

    def send_image(self, path, who=None):
        self.sent.append(("image", path, who))
        if self.raise_send:
            raise RuntimeError("send boom")
        return _Response(self.success)

    def send_file(self, path, who=None):
        self.sent.append(("file", path, who))
        return _Response(self.success)

    def restore_zorder(self):
        self.zorder_restored += 1

    def restore_blockers(self):
        self.blockers_restored += 1
        return 0


class _FakeOps:
    """只记录窗口 API 调用的窗口管理器。"""

    def __init__(self):
        self.fg = 10
        self.iconic = {123: False}
        self.windows = {10, 99, 123}
        self.minimized = []
        self.focused = []

    def foreground(self):
        return self.fg

    def title(self, hwnd):
        return f"win{hwnd}"

    def is_window(self, hwnd):
        return hwnd in self.windows

    def is_visible(self, hwnd):
        return hwnd in self.windows

    def is_iconic(self, hwnd):
        return bool(self.iconic.get(hwnd, False))

    def minimize(self, hwnd):
        self.minimized.append(hwnd)
        self.iconic[hwnd] = True
        # 真机里最小化微信后，Windows 常常会激活另一个窗口（不一定是发图前的）。
        self.fg = 99

    def set_foreground(self, hwnd):
        self.focused.append(hwnd)
        self.fg = hwnd

    def sleep(self, _seconds):
        return None


class _FakeUia:
    def __init__(self, current="02"):
        self.current = current

    def current_chat(self):
        return self.current


def _driver() -> UiaDriver:
    return UiaDriver(Account(wxid="self", name=""), db=None)


def _sample_state() -> WindowState:
    return WindowState(hwnd=123, foreground=10, foreground_title="win10", minimized=False)


# ---- 窗口收尾 ----


def test_release_foreground_minimizes_only_wechat_and_returns_focus():
    gui = _FakeGui()
    ops = _FakeOps()
    state = capture_window_state(123, ops)
    # 发图期间前台是借来的微信；收尾时应把焦点还给发图前的 win10。
    # 最小化后系统却激活了别的窗口（win99），也必须显式还回去。
    ops.fg = 123

    result = release_foreground(gui, state, ops)

    assert gui.zorder_restored == 1
    assert gui.blockers_restored == 1
    assert ops.minimized == [123]  # 只对微信窗口 SW_MINIMIZE
    assert ops.focused == [10]  # 原浏览器窗口拿回焦点
    assert result["topmost_cleared"] is True
    assert result["wx_minimized"] is True
    assert result["foreground_after"] == 10


def test_release_foreground_does_not_steal_focus_if_user_switched():
    gui = _FakeGui()

    class _SwitchedOps(_FakeOps):
        def minimize(self, hwnd):
            self.minimized.append(hwnd)
            self.iconic[hwnd] = True
            self.fg = 99  # 用户在发图期间切到了别的窗口

    ops = _SwitchedOps()
    state = WindowState(hwnd=123, foreground=10, foreground_title="win10", minimized=False)

    result = release_foreground(gui, state, ops)

    assert ops.minimized == [123]
    assert ops.focused == []  # 不把用户刚切到的窗口抢回来
    assert result["foreground_after"] == 99


# ---- driver 编排 ----


def test_foreground_attachment_releases_on_success_and_exception(monkeypatch):
    for raise_send in (False, True):
        driver = _driver()
        gui = _FakeGui(raise_send=raise_send)
        released = []
        monkeypatch.setattr(driver_mod, "capture_window_state", lambda _h: _sample_state())
        monkeypatch.setattr(
            driver_mod,
            "release_foreground",
            lambda g, s: released.append((g, s)) or {
                "topmost_cleared": True,
                "restored_blockers": 0,
            },
        )

        result = driver._send_attachment_via_gui(
            gui, "02", Path("x.png"), AttachmentKind.STICKER, "foreground"
        )

        assert result.ok is (not raise_send)
        assert len(released) == 1
        assert released[0] == (gui, _sample_state())
        assert gui.mode == "foreground"


def test_background_attachment_never_releases(monkeypatch):
    driver = _driver()
    gui = _FakeGui(background_ok=True)
    released = []
    monkeypatch.setattr(driver_mod, "capture_window_state", lambda _h: _sample_state())
    monkeypatch.setattr(
        driver_mod,
        "release_foreground",
        lambda g, s: released.append((g, s)) or {},
    )

    result = driver._send_attachment_via_gui(
        gui, "02", Path("x.png"), AttachmentKind.STICKER, "background"
    )

    assert result.ok is True
    assert gui.sent == [("image", "x.png", "02")]
    assert released == []


def test_send_attachment_always_foreground_and_skips_open_chat_when_current(
    monkeypatch, tmp_path
):
    path = tmp_path / "sticker.png"
    path.write_bytes(b"png")
    driver = _driver()
    driver._hwnd = 123
    driver._gui = _FakeGui(background_ok=True)
    driver._chat_name = lambda _chat_id: "02"
    driver._uia = _FakeUia("02")  # 文字通道初始化过 UIA，当前会话已经是 02
    ensure_calls = []
    driver._ensure_uia = lambda: ensure_calls.append(1) or _FakeUia("02")
    monkeypatch.setattr(driver_mod, "capture_window_state", lambda _h: _sample_state())
    calls = []

    def fake_via(gui, name, p, kind, mode, state=None):
        calls.append((mode, name, kind, state))
        return SendResult(ok=True, state="submitted")

    monkeypatch.setattr(driver, "_send_attachment_via_gui", fake_via)

    result = driver.send_attachment("c1", path, AttachmentKind.STICKER)

    assert result.ok is True
    assert ensure_calls == []  # 附件路径不为了探测再激活一次微信
    assert calls == [
        ("foreground", "02", AttachmentKind.STICKER, _sample_state())
    ]
    assert driver._gui.current_chat == "02"


def test_send_attachment_foreground_forces_chat_open_when_uia_not_ready(
    monkeypatch, tmp_path
):
    path = tmp_path / "sticker.png"
    path.write_bytes(b"png")
    driver = _driver()
    driver._hwnd = 123
    driver._gui = _FakeGui(background_ok=False)
    driver._chat_name = lambda _chat_id: "02"
    driver._uia = None
    monkeypatch.setattr(driver_mod, "capture_window_state", lambda _h: _sample_state())
    calls = []

    def fake_via(gui, name, p, kind, mode, state=None):
        calls.append((mode, name, kind))
        return SendResult(ok=True, state="submitted")

    monkeypatch.setattr(driver, "_send_attachment_via_gui", fake_via)

    result = driver.send_attachment("c1", path, AttachmentKind.STICKER)

    assert result.ok is True
    # 当前会话未核对过 → 清空 vendor 缓存，让它在借来的前台上自己切会话。
    assert calls == [("foreground", "02", AttachmentKind.STICKER)]
    assert driver._gui.current_chat == ""


# ---- vendor 子类守卫 ----


class _VendorBase:
    """假 wechatauto.WeChatGUI，只测 bridge 子类行为。"""

    def __init__(self, hwnd=None):
        self.main_hwnd = hwnd
        self._current_chat = None
        self._last_visible_ok = False
        self._last_visible_ts = 0.0
        self.alive = True
        self.brought = []
        self.blocks = []
        self.fallback_calls = []
        self.super_open_calls = []
        self.edit = None
        self.uia_open_calls = []
        self.uia = _FakeUia()
        self.uia_get_calls = 0

    def is_alive(self):
        return self.alive

    def _reacquire_main_window(self):
        self.brought.append("reacquire")
        return True

    def bring_to_front(self, keep_topmost=False):
        self.brought.append(("front", keep_topmost))
        return True

    def _update_render_rect(self):
        return None

    def _minimize_blockers(self):
        self.blocks.append("called")
        return 99

    def _uia_edit_control(self):
        return self.edit

    def _paste_attachment_and_send(self, path, box=None):
        self.fallback_calls.append((path, box))
        return True

    def _paste_attachment_and_send_uia(self, edit, path):
        self.uia_open_calls.append(("paste", edit, path))
        return True

    def _get_uia(self, refresh=False):
        self.uia_get_calls += 1
        return self.uia

    def get_input_box(self):
        return (1, 2, 3, 4)

    def _open_chat_and_settle(self, who):
        self.super_open_calls.append(who)
        return True


def _make_safe_gui(monkeypatch, uia=None):
    fake_module = types.ModuleType("wechatauto")
    fake_module.WeChatGUI = _VendorBase
    monkeypatch.setitem(sys.modules, "wechatauto", fake_module)
    return make_attachment_gui(123, uia=uia)


def test_safe_gui_reuses_shared_uia_without_vendor_activation(monkeypatch):
    shared = _FakeUia()
    gui = _make_safe_gui(monkeypatch, uia=shared)

    assert gui._get_uia() is shared
    assert gui.uia_get_calls == 0  # 没走 vendor 的 ensure_window/_activate
    gui.attach_shared_uia(shared)
    assert gui._get_uia() is shared
    assert gui.uia_get_calls == 0


def test_safe_gui_background_never_touches_windows(monkeypatch):
    gui = _make_safe_gui(monkeypatch)
    gui.set_attachment_mode("background")

    assert gui.ensure_visible() is True
    assert gui.brought == []
    assert gui.blocks == []


def test_safe_gui_foreground_only_brings_to_front(monkeypatch):
    gui = _make_safe_gui(monkeypatch)
    gui.set_attachment_mode("foreground")

    assert gui.ensure_visible() is True
    assert gui.brought == [("front", True)]
    assert gui.blocks == []


def test_safe_gui_hard_blocks_minimize_blockers(monkeypatch):
    gui = _make_safe_gui(monkeypatch)

    assert gui._minimize_blockers() == 0
    assert gui.minimize_blocker_refusals == 1
    assert gui.blocks == []  # 连基类都没走到，更不可能最小化别的窗口


def test_safe_gui_background_refuses_keyboard_fallback(monkeypatch):
    gui = _make_safe_gui(monkeypatch)
    gui.set_attachment_mode("background")
    gui.edit = None

    assert gui._paste_attachment_and_send("x.png") is False
    assert gui.fallback_calls == []  # 不落到 Ctrl+V 的真实键盘路径


def test_safe_gui_background_uses_uia_paste(monkeypatch):
    gui = _make_safe_gui(monkeypatch)
    gui.set_attachment_mode("background")
    gui.edit = object()

    assert gui._paste_attachment_and_send("x.png") is True
    assert gui.fallback_calls == []
    assert gui.uia_open_calls and gui.uia_open_calls[0][0] == "paste"


# ---- StickerService 不再单独抢前台 ----


class _DriverNoForeground:
    def __init__(self):
        self.attachments = []
        self.ensured = False

    def ensure_foreground(self):
        self.ensured = True

    def send_attachment(self, chat_id, path, kind):
        self.attachments.append((chat_id, str(path), kind))
        return SendResult(ok=True, state="confirmed")


def test_sticker_service_leaves_foreground_policy_to_driver(tmp_path):
    path = tmp_path / "sticker.png"
    path.write_bytes(b"png")
    driver = _DriverNoForeground()

    result = StickerService(driver).send("c1", path)

    assert result.ok is True
    assert driver.ensured is False
    assert driver.attachments and driver.attachments[0][2] is AttachmentKind.STICKER


@pytest.mark.parametrize("mode", ["unknown"])
def test_safe_gui_rejects_unknown_mode(monkeypatch, mode):
    gui = _make_safe_gui(monkeypatch)
    with pytest.raises(ValueError):
        gui.set_attachment_mode(mode)
