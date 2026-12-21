"""发送前的三道闸 + 打字判据（2026-12-13 线上 P0）。

守护的行为：
  - 拿不到会话名 → 拒绝发送，绝不「在当前会话直接打」
  - open_chat 失败 → 一个字都不打
  - 切过去发现会话不对 → 不打
  - 焦点读不到 → 不打，且不清空输入框
  - 回读只认前 8 字（长中文句子不再因中途打断误判）
"""

from __future__ import annotations

import win32api

from bridge.drivers.base import Account
from bridge.drivers.uia.driver import UiaDriver


class FakeBox:
    def __init__(self, buf: list[str]):
        self.buf = buf
        self.cleared = 0
        self.focus_calls = 0
        self.fail_focus = False
        self.has_focus = False

    @property
    def HasKeyboardFocus(self):
        return self.has_focus

    def SetFocus(self):
        self.focus_calls += 1
        if self.fail_focus:
            raise RuntimeError("focus refused")

    def GetValuePattern(self):
        box = self

        class _VP:
            @property
            def Value(self):
                return "".join(box.buf)

            def SetValue(self, value):
                box.buf.clear()
                box.buf.extend(str(value or ""))
                box.cleared += 1

        return _VP()


class FakeUia:
    def __init__(
        self, open_ok: bool = True, current: str | None = "02", switch_on_open: bool = True
    ):
        self.open_ok = open_ok
        self.current = current
        self.switch_on_open = switch_on_open
        self.buf: list[str] = []
        self.box = FakeBox(self.buf)
        self.open_calls: list[str] = []
        self.input_calls = 0
        self.submitted = False

    def open_chat(self, name: str) -> bool:
        self.open_calls.append(name)
        if self.open_ok and self.switch_on_open:
            self.current = name  # 真机上 open_chat 成功就切过去了
        return self.open_ok

    def current_chat(self):
        return self.current

    def _chat_input(self):
        self.input_calls += 1
        return self.box


def _driver(monkeypatch, uia: FakeUia, name: str | None = "02") -> tuple[UiaDriver, list]:
    posted: list[tuple[int, int]] = []

    def fake_post(hwnd, msg, wparam, lparam):
        posted.append((msg, wparam))
        if msg == 0x0102:  # WM_CHAR
            uia.buf.append(chr(wparam))
        elif msg == 0x0100 and wparam == 0x0D:  # Enter 按下 = 发送
            uia.buf.clear()
            uia.submitted = True
        elif msg == 0x0100 and wparam == 0x08:  # 后台退格（VK_BACK 按下）
            if uia.buf:
                uia.buf.pop()

    monkeypatch.setattr(win32api, "PostMessage", fake_post)

    driver = UiaDriver(Account(wxid="me", name="me"), db=None, char_gap_ms=0)
    driver._uia = uia
    driver._hwnd = 123
    monkeypatch.setattr(driver, "_chat_name", lambda _cid: name)
    return driver, posted


class TestSendGuards:
    def test_name_none_refuses(self, monkeypatch):
        uia = FakeUia()
        driver, posted = _driver(monkeypatch, uia, name=None)

        result = driver.send_text("wxid_self", "在吗")

        assert result.ok is False
        assert result.reason == "chat_not_found"
        assert uia.open_calls == []  # 不许去搜
        assert uia.input_calls == 0  # 不许碰输入框
        assert posted == []

    def test_open_chat_failure_types_nothing(self, monkeypatch):
        uia = FakeUia(open_ok=False, current="别人")  # 当前不是目标，必须切
        driver, posted = _driver(monkeypatch, uia, name="02")

        result = driver.send_text("c1", "在吗")

        assert result.ok is False
        assert result.reason.startswith("open_chat_failed")
        assert uia.input_calls == 0
        assert posted == []

    def test_wrong_chat_refused(self, monkeypatch):
        # open_chat 说成功，但当前会话其实没切过去
        uia = FakeUia(current="别人", switch_on_open=False)
        driver, posted = _driver(monkeypatch, uia, name="02")

        result = driver.send_text("c1", "在吗")

        assert result.ok is False
        assert result.reason.startswith("wrong_chat")
        assert posted == []

    def test_focus_lost_does_not_clear(self, monkeypatch):
        uia = FakeUia()
        uia.box.fail_focus = True
        driver, posted = _driver(monkeypatch, uia, name="02")

        result = driver.send_text("c1", "在吗")

        assert result.ok is False
        assert result.reason.startswith("focus_lost")
        assert uia.box.cleared == 0  # 不许清空
        assert posted == []

    def test_success_path_submits(self, monkeypatch):
        uia = FakeUia(current="别人")  # 需要切会话
        driver, posted = _driver(monkeypatch, uia, name="02")

        result = driver.send_text("c1", "在吗在吗")

        assert result.ok is True
        assert result.state == "submitted"
        assert uia.open_calls == ["02"]
        assert uia.submitted is True

    def test_skips_open_chat_when_already_there(self, monkeypatch):
        """当前会话就是目标时不该再搜一次（open_chat 要 4 秒）。"""
        uia = FakeUia(current="02")
        driver, _posted = _driver(monkeypatch, uia, name="02")

        result = driver.send_text("c1", "在吗")

        assert result.ok is True
        assert uia.open_calls == []  # 没搜索
        assert uia.submitted is True

    def test_unknown_chat_name_is_none(self):
        driver = UiaDriver(Account(wxid="me", name="me"), db=None)
        assert driver._chat_name("nobody") is None


class TestZeroForegroundSend:
    def test_focused_box_skips_setfocus(self, monkeypatch):
        """C-23：同一会话且输入框已有焦点时，不调用 SetFocus。"""
        uia = FakeUia(current="02")
        uia.box.has_focus = True
        driver, _posted = _driver(monkeypatch, uia, name="02")

        result = driver.send_text("c1", "在吗")

        assert result.ok is True
        assert result.state == "submitted"
        assert uia.box.focus_calls == 0  # 没有抢前台
        assert uia.submitted is True

    def test_unfocused_box_falls_back_to_setfocus(self, monkeypatch):
        """后台点击聚焦失败时保留旧焦点闸（这是零前台路径的边界）。"""
        import bridge.drivers.uia.driver as driver_mod

        monkeypatch.setattr(
            driver_mod, "focus_composer_by_click", lambda _uia, _hwnd: False
        )
        uia = FakeUia(current="02")
        uia.box.has_focus = False
        driver, _posted = _driver(monkeypatch, uia, name="02")

        result = driver.send_text("c1", "在吗")

        assert result.ok is True
        assert uia.box.focus_calls == 1

    def test_unfocused_box_uses_background_click_without_setfocus(self, monkeypatch):
        """C-23：同一会话输入框没焦点时，后台鼠标点击聚焦，不调用 SetFocus。"""
        import bridge.drivers.uia.driver as driver_mod

        seen: list[int] = []

        def fake_click(uia, hwnd):
            seen.append(hwnd)
            uia.box.has_focus = True
            return True

        monkeypatch.setattr(driver_mod, "focus_composer_by_click", fake_click)
        uia = FakeUia(current="02")
        uia.box.has_focus = False
        driver, _posted = _driver(monkeypatch, uia, name="02")

        result = driver.send_text("c1", "在吗")

        assert result.ok is True
        assert result.state == "submitted"
        assert seen == [123]
        assert uia.box.focus_calls == 0
        assert uia.submitted is True

    def test_background_click_switching_chat_is_refused(self, monkeypatch):
        """后台点击聚焦把会话点跑偏了，必须在打字前拒绝。"""
        import bridge.drivers.uia.driver as driver_mod

        def fake_click(uia, _hwnd):
            uia.box.has_focus = True
            uia.current = "别人"
            return True

        monkeypatch.setattr(driver_mod, "focus_composer_by_click", fake_click)
        uia = FakeUia(current="02")
        uia.box.has_focus = False
        driver, posted = _driver(monkeypatch, uia, name="02")

        result = driver.send_text("c1", "在吗")

        assert result.ok is False
        assert result.reason.startswith("wrong_chat_after_focus")
        assert uia.box.focus_calls == 0
        assert posted == []

    def test_mismatch_in_zero_focus_clears_with_backspace_not_setvalue(self, monkeypatch):
        """零前台路径回读不一致时只能退格清框，不能退回会激活微信的 UIA SetValue。"""
        uia = FakeUia(current="02")
        uia.box.has_focus = True
        driver, posted = _driver(monkeypatch, uia, name="02")
        posted.clear()
        text = "在吗在吗在吗在吗"

        def partial_post(hwnd, msg, wparam, lparam):
            posted.append((msg, wparam))
            if msg == 0x0102:  # 只打进第一个字
                if not uia.buf:
                    uia.buf.append(chr(wparam))
            elif msg == 0x0100 and wparam == 0x08:  # 后台退格
                if uia.buf:
                    uia.buf.pop()

        monkeypatch.setattr(win32api, "PostMessage", partial_post)

        result = driver.send_text("c1", text)

        assert result.ok is False
        assert result.state == "draft_dirty"
        assert result.reason == "content_mismatch"
        assert uia.box.focus_calls == 0
        assert uia.box.cleared == 0  # 没退回 SetValue
        assert any(msg == 0x0100 and wparam == 0x08 for msg, wparam in posted)
        assert uia.buf == []


class TestReadback:
    def test_prefix_match_counts_as_typed(self, monkeypatch):
        """长句打到一半被打断，只要前 8 字在就发——不再判 content_mismatch。"""
        uia = FakeUia()
        driver, _posted = _driver(monkeypatch, uia, name="02")
        text = "这是一句很长的中文回复，用来验证前缀匹配"

        def drop_after_head(hwnd, msg, wparam, lparam):
            if msg == 0x0102:
                if len(uia.buf) < 8:  # 只打进去前 8 个字就断了
                    uia.buf.append(chr(wparam))
            elif msg == 0x0100 and wparam == 0x0D:
                uia.buf.clear()
                uia.submitted = True

        monkeypatch.setattr(win32api, "PostMessage", drop_after_head)

        result = driver.send_text("c1", text)
        assert result.ok is True, result.reason
        assert uia.submitted is True
