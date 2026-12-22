"""C-34/C-36/C-37/C-40/C-41：发送路径的并发、守卫、缓存与残字回归。

这些是 2026-12-22 子代理只读审计（agent-19）发现的问题：
- C-34 每个会话一个 Outbox worker，但共用同一个 UIA，并发发送会串台
- C-36 会话标题读不到时守卫放行（`_same_chat` 空参返回 True）
- C-37 微信重启换句柄后 `_uia`/`_gui` 缓存仍指向死窗口
- C-40 零前台清框失败会留下自己敲的字，该会话永久 input_not_empty
- C-41 `_name_cache` 永不失效，改备注/群改名后发送永久失败
"""

from __future__ import annotations

import sys
import threading
import time
import types

import win32api

from bridge.drivers.base import Account
from bridge.drivers.uia import driver as driver_module
from bridge.drivers.uia.driver import UiaDriver


class FakeBox:
    def __init__(self, buf: list[str]):
        self.buf = buf
        self.focus_calls = 0
        self.has_focus = False

    @property
    def HasKeyboardFocus(self):
        return self.has_focus

    def SetFocus(self):
        self.focus_calls += 1

    def GetValuePattern(self):
        box = self

        class _VP:
            @property
            def Value(self):
                return "".join(box.buf)

            def SetValue(self, value):
                box.buf.clear()
                box.buf.extend(str(value or ""))

        return _VP()


class FakeUia:
    def __init__(self, current: str | None = "02", open_ok: bool = True, switch: bool = True):
        self.current = current
        self.open_ok = open_ok
        self.switch = switch
        self.buf: list[str] = []
        self.box = FakeBox(self.buf)
        self.open_calls: list[str] = []
        self.submitted = False

    def open_chat(self, name: str) -> bool:
        self.open_calls.append(name)
        if self.open_ok and self.switch:
            self.current = name
        return self.open_ok

    def current_chat(self):
        return self.current

    def _chat_input(self):
        return self.box


def _driver(monkeypatch, uia, name: str | None = "02"):
    posted: list[tuple[int, int]] = []

    def fake_post(hwnd, msg, wparam, lparam):
        posted.append((msg, wparam))
        if msg == 0x0102:  # WM_CHAR
            uia.buf.append(chr(wparam))
        elif msg == 0x0100 and wparam == 0x0D:
            uia.buf.clear()
            uia.submitted = True
        elif msg == 0x0100 and wparam == 0x08:
            if uia.buf:
                uia.buf.pop()

    monkeypatch.setattr(win32api, "PostMessage", fake_post)
    driver = UiaDriver(Account(wxid="me", name="me"), db=None, char_gap_ms=0)
    driver._uia = uia
    driver._hwnd = 123
    monkeypatch.setattr(driver, "_chat_name", lambda _cid: name)
    return driver, posted


# ---------------- C-34：跨会话并发发送串行 ----------------


class BlockingUia(FakeUia):
    def __init__(self):
        super().__init__(current="别的会话")
        self.lock = threading.Lock()
        self.entered = 0
        self.max_conc = 0
        self.started = threading.Event()
        self.release = threading.Event()

    def open_chat(self, name: str) -> bool:
        with self.lock:
            self.entered += 1
            self.max_conc = max(self.max_conc, self.entered)
        self.started.set()
        self.release.wait(2.0)
        with self.lock:
            self.entered -= 1
        return super().open_chat(name)


def test_two_chats_do_not_send_concurrently(monkeypatch):
    uia = BlockingUia()
    driver, posted = _driver(monkeypatch, uia)
    monkeypatch.setattr(driver, "_chat_name", lambda cid: {"c1": "01", "c2": "02"}[cid])
    submitted: list[str] = []

    def fake_post(hwnd, msg, wparam, lparam):
        posted.append((msg, wparam))
        if msg == 0x0102:
            uia.buf.append(chr(wparam))
        elif msg == 0x0100 and wparam == 0x0D:
            submitted.append(str(uia.current))
            uia.buf.clear()
            uia.submitted = True

    monkeypatch.setattr(win32api, "PostMessage", fake_post)

    results: dict[str, object] = {}

    def run(cid: str, text: str):
        results[cid] = driver.send_text(cid, text)

    t1 = threading.Thread(target=run, args=("c1", "甲"))
    t1.start()
    assert uia.started.wait(1.0)
    t2 = threading.Thread(target=run, args=("c2", "乙"))
    t2.start()
    time.sleep(0.25)
    # 没有发送锁时第二个线程会在这 0.25s 内也进 open_chat（max_conc=2）
    assert uia.max_conc == 1, "两个会话的发送同时进了微信窗口操作"
    uia.release.set()
    t1.join(5)
    t2.join(5)

    assert results["c1"].ok is True, results["c1"]
    assert results["c2"].ok is True, results["c2"]
    assert sorted(submitted) == ["01", "02"]
    assert uia.buf == []


# ---------------- C-36：标题读不到不许打字 ----------------


def test_title_unreadable_after_open_refuses(monkeypatch):
    class NoTitleUia(FakeUia):
        def current_chat(self):
            return None

    uia = NoTitleUia(current="别人")
    driver, posted = _driver(monkeypatch, uia)

    result = driver.send_text("c1", "在吗")

    assert result.ok is False
    assert result.reason == "wrong_chat:unreadable"
    assert uia.buf == []
    assert posted == []


def test_title_unreadable_after_focus_click_refuses(monkeypatch):
    class VanishUia(FakeUia):
        def __init__(self):
            super().__init__(current="02")
            self.title: str | None = "02"

        def current_chat(self):
            return self.title

    uia = VanishUia()

    def fake_click(_uia, _hwnd):
        uia.box.has_focus = True
        uia.title = None
        return True

    monkeypatch.setattr(driver_module, "focus_composer_by_click", fake_click)
    driver, posted = _driver(monkeypatch, uia)

    result = driver.send_text("c1", "在吗")

    assert result.ok is False
    assert result.reason == "wrong_chat_after_focus:unreadable"
    assert uia.buf == []
    assert posted == []


# ---------------- C-37：窗口换句柄 / 死窗口时缓存失效 ----------------


def test_locate_clears_caches_when_handle_changes(monkeypatch):
    monkeypatch.setattr(driver_module, "find_main_windows", lambda: [999])
    driver = UiaDriver(Account(wxid="me", name="me"), db=None)
    driver._hwnd = 123
    driver._uia = object()
    driver._gui = object()
    driver._name_cache["c1"] = ("旧名", time.time())

    assert driver._locate() == 999

    assert driver._hwnd == 999
    assert driver._uia is None
    assert driver._gui is None
    assert driver._name_cache == {}


def test_ensure_uia_rebuilds_when_cached_window_dead(monkeypatch):
    class _FakeWin:
        def __init__(self, hwnd):
            self.NativeWindowHandle = hwnd

    created: list[object] = []

    class _FakeVendorUIA:
        def __init__(self, hwnd=None):
            self.hwnd = hwnd
            self._win = _FakeWin(hwnd)  # _find_main() 直接拿到活窗口
            created.append(self)

        def _find_main(self):
            return self._win

        def ensure_materialized(self, timeout=6.0):
            return True

    fake_pkg = types.ModuleType("wechatauto")
    fake_mod = types.ModuleType("wechatauto.uia_driver")
    fake_mod.WeChatUIA = _FakeVendorUIA
    fake_pkg.uia_driver = fake_mod
    monkeypatch.setitem(sys.modules, "wechatauto", fake_pkg)
    monkeypatch.setitem(sys.modules, "wechatauto.uia_driver", fake_mod)
    monkeypatch.setattr(driver_module, "find_main_windows", lambda: [777])
    monkeypatch.setattr(driver_module, "window_alive", lambda hwnd: False)

    driver = UiaDriver(Account(wxid="me", name="me"), db=None)
    driver._hwnd = 123
    old = _FakeVendorUIA(hwnd=123)
    old._win = _FakeWin(123)
    driver._uia = old
    driver._gui = object()
    driver._name_cache["c1"] = ("旧名", time.time())

    uia = driver._ensure_uia()

    assert uia is not old
    assert driver._uia is uia
    assert driver._hwnd == 777
    assert driver._gui is None
    assert driver._name_cache == {}
    assert len(created) == 2  # 旧 + 新建


# ---------------- C-40：自己残留的字可清，主人草稿不能动 ----------------


def _residue_driver(monkeypatch, uia, *, clear_backspace: list[bool], partial: list[bool]):
    """让 PostMessage 可切换：partial 时只打进第一个字，clear_backspace 决定退格是否生效。"""
    monkeypatch.setattr(
        win32api, "PostMessage", _residue_post(uia, clear_backspace, partial)
    )
    driver = UiaDriver(Account(wxid="me", name="me"), db=None, char_gap_ms=0)
    driver._uia = uia
    driver._hwnd = 123
    monkeypatch.setattr(driver, "_chat_name", lambda _cid: "02")
    return driver


def _residue_post(uia, clear_backspace, partial):
    def fake_post(hwnd, msg, wparam, lparam):
        if msg == 0x0102:
            if partial[0] and len(uia.buf) >= 1:
                return
            uia.buf.append(chr(wparam))
        elif msg == 0x0100 and wparam == 0x0D:
            uia.buf.clear()
            uia.submitted = True
        elif msg == 0x0100 and wparam == 0x08:
            if clear_backspace[0] and uia.buf:
                uia.buf.pop()

    return fake_post


def test_own_residue_is_cleared_next_send(monkeypatch):
    uia = FakeUia(current="02")
    uia.box.has_focus = True
    driver = _residue_driver(
        monkeypatch, uia, clear_backspace=[False], partial=[True]
    )

    first = driver.send_text("c1", "这是一段很长的回复")
    assert first.ok is False
    assert first.state == "draft_dirty"
    assert uia.buf == ["这"]
    assert driver._own_residue.get("c1") == "这"

    # 下一次：退格恢复生效、打字正常 —— 应清掉残字并正常发出
    uia.submitted = False
    # 清框阶段与正常打字阶段共用 partial 开关：先关掉 partial、打开退格
    driver._own_residue["c1"] = "这"
    # 用新的 PostMessage 行为：完整打字 + 退格可用
    calls = {"partial": False, "backspace": True}
    holder = [uia]

    def fake_post(hwnd, msg, wparam, lparam):
        if msg == 0x0102:
            if calls["partial"] and len(holder[0].buf) >= 1:
                return
            holder[0].buf.append(chr(wparam))
        elif msg == 0x0100 and wparam == 0x0D:
            holder[0].buf.clear()
            holder[0].submitted = True
        elif msg == 0x0100 and wparam == 0x08:
            if calls["backspace"] and holder[0].buf:
                holder[0].buf.pop()

    monkeypatch.setattr(win32api, "PostMessage", fake_post)

    second = driver.send_text("c1", "这是新的一条")

    assert second.ok is True, second
    assert uia.submitted is True
    assert driver._own_residue.get("c1") is None
    assert uia.buf == []


def test_user_draft_is_never_cleared(monkeypatch):
    uia = FakeUia(current="02")
    uia.box.has_focus = True
    driver = _residue_driver(
        monkeypatch, uia, clear_backspace=[False], partial=[True]
    )
    first = driver.send_text("c1", "这是一段很长的回复")
    assert first.ok is False
    assert driver._own_residue.get("c1") == "这"

    # 主人在输入框里写了别的草稿（包含残字也不行）
    uia.buf[:] = list("这是主人的草稿")
    posted: list[tuple[int, int]] = []
    monkeypatch.setattr(
        win32api,
        "PostMessage",
        lambda hwnd, msg, wparam, lparam: posted.append((msg, wparam)),
    )

    second = driver.send_text("c1", "这是新的一条")

    assert second.ok is False
    assert second.state == "draft_dirty"
    assert second.reason == "input_not_empty"
    assert uia.buf == list("这是主人的草稿")
    assert posted == []  # 一个退格都没发


# ---------------- C-41：会话名缓存 TTL + 失败重解析 ----------------


def test_name_cache_expires(monkeypatch):
    from bridge.models import Chat

    driver = UiaDriver(Account(wxid="me", name="me"), db=None)
    names = {"c1": "旧名"}
    monkeypatch.setattr(
        driver, "sessions", lambda: [Chat(id="c1", name=names["c1"])]
    )
    monkeypatch.setattr(driver, "_nickname", lambda _cid: "")

    assert driver._chat_name("c1") == "旧名"
    names["c1"] = "新名"
    assert driver._chat_name("c1") == "旧名"  # 还在 TTL 内
    driver._name_cache["c1"] = ("旧名", time.time() - driver.NAME_CACHE_TTL_S - 1)
    assert driver._chat_name("c1") == "新名"


def test_open_chat_failure_reresolves_renamed_chat(monkeypatch):
    from bridge.models import Chat

    class RenamedUia(FakeUia):
        def open_chat(self, name: str) -> bool:
            self.open_calls.append(name)
            if name == "新名":
                self.current = name
                return True
            return False

    uia = RenamedUia(current="别的会话")
    driver, posted = _driver(monkeypatch, uia)
    monkeypatch.setattr(driver, "_chat_name", lambda _cid: "旧名")
    monkeypatch.setattr(driver, "_name_cache", {"c1": ("旧名", time.time())})
    monkeypatch.setattr(
        driver, "sessions", lambda: [Chat(id="c1", name="新名")]
    )
    # 允许清缓存后用 sessions() 重新解析（_chat_name 被上面整个替换了，这里还原真实实现）
    driver._chat_name = types.MethodType(UiaDriver._chat_name, driver)
    driver._nickname = lambda _cid: ""

    result = driver.send_text("c1", "在吗")

    assert result.ok is True, result
    assert uia.open_calls[-1] == "新名"
    assert uia.submitted is True
