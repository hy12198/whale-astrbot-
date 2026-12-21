"""C-23：输入框无焦点时后台鼠标点击聚焦，不动前台、窗口状态原样恢复。"""

from __future__ import annotations

from types import SimpleNamespace

import bridge.drivers.uia.composer_focus as cf


class StubBox:
    def __init__(self) -> None:
        self.focused = False
        self.BoundingRectangle = SimpleNamespace(left=10, top=10, right=110, bottom=50)

    @property
    def HasKeyboardFocus(self):
        return self.focused


class StubUia:
    def __init__(self, box: StubBox) -> None:
        self.box = box

    def _chat_input(self):
        return self.box


def _patch_windows(monkeypatch, box: StubBox):
    restored: list[tuple[cf.WindowShowState, bool]] = []
    clicks: list[tuple[int, int, int]] = []
    monkeypatch.setattr(
        cf,
        "capture_window_show_state",
        lambda hwnd: cf.WindowShowState(
            hwnd=hwnd, visible=False, minimized=True, foreground=999
        ),
    )
    monkeypatch.setattr(cf, "show_without_activation", lambda _state: True)
    monkeypatch.setattr(cf.time, "sleep", lambda _s: None)
    monkeypatch.setattr(
        cf, "restore_window_show_state", lambda state, changed: restored.append((state, changed))
    )

    def fake_click(hwnd, x, y):
        clicks.append((hwnd, x, y))
        box.focused = True
        return True

    monkeypatch.setattr(cf, "click_screen_point", fake_click)
    return restored, clicks


def test_click_focuses_box_and_restores_window(monkeypatch):
    box = StubBox()
    uia = StubUia(box)
    restored, clicks = _patch_windows(monkeypatch, box)

    assert cf.focus_composer_by_click(uia, 123) is True
    assert box.focused is True
    assert clicks == [(123, 60, 30)]  # 输入框中心（屏幕坐标）
    assert restored == [
        (cf.WindowShowState(123, False, True, 999), True)
    ]


def test_click_failure_still_restores_window(monkeypatch):
    box = StubBox()
    uia = StubUia(box)
    restored, _clicks = _patch_windows(monkeypatch, box)
    # 点击没有让输入框拿到焦点
    box.focused = False
    monkeypatch.setattr(cf, "click_screen_point", lambda hwnd, x, y: True)

    assert cf.focus_composer_by_click(uia, 123, attempts=1) is False
    assert restored == [
        (cf.WindowShowState(123, False, True, 999), True)
    ]


def test_no_foreground_code_apis_used_by_module():
    """模块真正调用的属性名里不得有会抢前台的 UIA/输入 API。"""
    import inspect

    called_names: set[str] = set()
    for _name, func in inspect.getmembers(cf, inspect.isfunction):
        called_names.update(func.__code__.co_names)
    for forbidden in (
        "SetFocus",
        "SetForegroundWindow",
        "SetCursorPos",
        "SendInput",
        "mouse_event",
    ):
        assert forbidden not in called_names
