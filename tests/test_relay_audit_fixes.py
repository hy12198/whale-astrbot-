r"""whale-relay 只读审计 8 条修复回归（C-42..C-49，2026-12-22）。

跑法：`.\venv\Scripts\python.exe -m pytest tests/test_relay_audit_fixes.py -q`
每条都对应 docs\参考\whale-relay审计修复-2026-12-22.md 的一节。
"""

from __future__ import annotations

import importlib.util
import json
import threading
import time
from pathlib import Path

import pytest

RELAY_FILE = Path(r"D:\whale-astrbot\whale-relay.py")


def load_relay():
    spec = importlib.util.spec_from_file_location("whale_relay_audit", RELAY_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


relay = load_relay()


@pytest.fixture
def quiet_log(monkeypatch):
    monkeypatch.setattr(relay, "log", lambda *_a, **_k: None)


@pytest.fixture
def stickers(tmp_path, monkeypatch, quiet_log):
    root = tmp_path / "stickers"
    (root / "开心").mkdir(parents=True)
    (root / "开心" / "a.png").write_bytes(b"png")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.png").write_bytes(b"png")
    monkeypatch.setattr(relay, "STICKER_DIR", root)
    saved = dict(relay.PENDING)
    relay.PENDING.clear()
    yield root, outside
    relay.PENDING.clear()
    relay.PENDING.update(saved)


# ---------------- C-42：表情包分类目录穿越 ----------------


def test_sticker_category_traversal_is_rejected(stickers):
    root, outside = stickers
    assert relay.plan_sticker("..\\outside", "c1", "u1") is None
    assert relay.plan_sticker(str(outside), "c1", "u1") is None
    assert relay.plan_sticker("../outside", "c1", "u1") is None
    assert relay.plan_sticker(".", "c1", "u1") is None
    assert relay.plan_sticker("开心/../outside", "c1", "u1") is None
    assert relay.plan_sticker("不存在", "c1", "u1") is None
    assert relay.PENDING == {}
    job = relay.plan_sticker("开心", "c1", "u1")
    assert job is not None
    assert job["id"] in relay.PENDING


def test_sticker_requires_explicit_filename_when_multiple(stickers):
    root, _outside = stickers
    (root / "开心" / "b.png").write_bytes(b"png")
    assert relay.plan_sticker("开心", "c1", "u1") is None
    assert relay.PENDING == {}
    job = relay.plan_sticker("开心/a.png", "c1", "u1")
    assert job is not None
    assert Path(relay.PENDING[job["id"]]["path"]).name == "a.png"


def test_sticker_exact_target_rejects_traversal_and_missing(stickers):
    _root, _outside = stickers
    assert relay.plan_sticker("开心/../outside/secret.png", "c1", "u1") is None
    assert relay.plan_sticker("开心/missing.png", "c1", "u1") is None
    assert relay.PENDING == {}


def test_sticker_iterdir_oserror_is_swallowed(stickers, monkeypatch):
    rel_path = Path
    real_iterdir = rel_path.iterdir

    def boom(self):
        if self.name == "开心":
            raise OSError("access denied")
        return real_iterdir(self)

    monkeypatch.setattr(rel_path, "iterdir", boom)
    assert relay.plan_sticker("开心", "c1", "u1") is None


# ---------------- C-43：PENDING 多线程访问 ----------------


def test_pending_access_is_locked_and_returns_copies(stickers):
    _root, _outside = stickers
    job = relay.plan_sticker("开心", "c1", "u1")
    jobs = relay.sticker_jobs()
    assert [j["id"] for j in jobs] == [job["id"]]
    jobs[0]["status"] = "tampered"
    assert relay.PENDING[job["id"]]["status"] == "sending"  # 返回的是副本

    relay.PENDING.clear()
    errors: list[BaseException] = []
    stop = threading.Event()

    def planner():
        try:
            while not stop.is_set():
                relay.plan_sticker("开心", "c1", "u1")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def reader():
        try:
            while not stop.is_set():
                relay.sticker_jobs()
                relay._purge_expired_stickers()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=planner) for _ in range(2)]
    threads += [threading.Thread(target=reader) for _ in range(2)]
    for t in threads:
        t.start()
    time.sleep(0.3)
    stop.set()
    for t in threads:
        t.join(5)

    assert errors == []
    assert all(j.get("status") == "sending" for j in relay.PENDING.values())


# ---------------- C-44：reminders.json 读失败不能清空提醒 ----------------


@pytest.fixture
def rem_file(tmp_path, monkeypatch):
    f = tmp_path / "reminders.json"
    monkeypatch.setattr(relay, "REMINDERS_FILE", f)
    return f


def test_corrupt_reminders_file_is_not_overwritten(rem_file, quiet_log):
    rem_file.write_text("{坏掉的 json", encoding="utf-8")
    before = rem_file.read_text(encoding="utf-8")
    out = relay._add_reminder("晾衣服", int(time.time() * 1000))
    assert out.get("ok") is False
    assert rem_file.read_text(encoding="utf-8") == before
    assert relay._ack_reminder("r_1", True).get("ok") is False
    assert relay._due_reminders().get("ok") is False
    assert rem_file.read_text(encoding="utf-8") == before
    with pytest.raises(relay.RemindersFileError):
        relay._load_reminders()


def test_missing_reminders_file_is_still_empty(rem_file, quiet_log):
    assert not rem_file.exists()
    assert relay._load_reminders() == []
    item = relay._add_reminder("喝水", int(time.time() * 1000) + 3600_000)
    assert item.get("id")
    assert json.loads(rem_file.read_text(encoding="utf-8"))[0]["text"] == "喝水"


# ---------------- handler 测试小工具 ----------------


class FakeHandler(relay.Handler):
    def __init__(self, path, body=None, headers=None, json_ok=True):
        self.path = path
        self.headers = headers or {}
        self._test_body = body or {}
        self.sent = []
        self.json_ok = json_ok

    def _body(self):
        return self._test_body

    def _json(self, obj, status=200):
        self.sent.append((status, obj))
        return self.json_ok


# ---------------- C-45：中文 target 必须 URL 解码 ----------------


def test_unquoted_chinese_target_can_cancel(rem_file, quiet_log):
    item = {
        "id": "r_1",
        "text": "晾衣服",
        "at": int(time.time() * 1000) + 3600_000,
        "status": "pending",
    }
    rem_file.write_text(json.dumps([item], ensure_ascii=False), encoding="utf-8")
    import urllib.parse

    path = "/api/reminders/" + urllib.parse.quote("晾衣服", safe="") + "/cancel"
    h = FakeHandler(path)
    h.do_POST()
    assert h.sent[-1][1].get("ok") is True
    assert json.loads(rem_file.read_text(encoding="utf-8"))[0]["status"] == "cancelled"


def test_target_with_slash_is_encoded_then_matched(rem_file, quiet_log):
    import urllib.parse

    item = {
        "id": "r_2",
        "text": "8/15 交房租",
        "at": int(time.time() * 1000) + 3600_000,
        "status": "pending",
    }
    rem_file.write_text(json.dumps([item], ensure_ascii=False), encoding="utf-8")
    target = urllib.parse.quote("8/15 交房租", safe="")
    h = FakeHandler(f"/api/reminders/{target}/cancel")
    h.do_POST()
    assert h.sent[-1][1].get("ok") is True
    assert json.loads(rem_file.read_text(encoding="utf-8"))[0]["status"] == "cancelled"


# ---------------- C-46：幂等排在文本去重之前 ----------------


class TestWebhookOrder:
    def _setup(self, tmp_path, monkeypatch):
        monkeypatch.setattr(relay, "log", lambda *_a, **_k: None)
        monkeypatch.setattr(relay, "IDEM_FILE", tmp_path / "replies.json")
        relay._IDEM_DONE.clear()
        relay._IDEM_INFLIGHT.clear()
        relay._IDEM_LOADED = False
        relay._INBOUND_SEEN.clear()

    def test_same_message_id_retry_within_3s_reuses_answer(self, tmp_path, monkeypatch):
        self._setup(tmp_path, monkeypatch)
        calls = []

        def fake_ask(text, username, session_id):
            calls.append(text)
            return "第一份回答"

        monkeypatch.setattr(relay, "ask_astrobot", fake_ask)
        body = {
            "text": "同一句话",
            "chat_id": "c1",
            "user_id": "u1",
            "message_id": "m1",
            "chat_type": "private",
        }
        h1 = FakeHandler("/webhook/wechat", body=dict(body))
        h1.webhook_wechat()
        h2 = FakeHandler("/webhook/wechat", body=dict(body))
        h2.webhook_wechat()
        assert calls == ["同一句话"]
        assert h2.sent[-1][1]["bubbles"] == ["第一份回答"]

    def test_without_message_id_duplicate_text_still_ignored(self, tmp_path, monkeypatch):
        self._setup(tmp_path, monkeypatch)
        calls = []
        monkeypatch.setattr(
            relay, "ask_astrobot", lambda text, u, s: (calls.append(text), "回答")[1]
        )
        body = {"text": "同一句话", "chat_id": "c1", "user_id": "u1", "chat_type": "private"}
        h1 = FakeHandler("/webhook/wechat", body=dict(body))
        h1.webhook_wechat()
        h2 = FakeHandler("/webhook/wechat", body=dict(body))
        h2.webhook_wechat()
        assert calls == ["同一句话"]
        assert h2.sent[-1][1].get("reason") == "duplicate_inbound"


# ---------------- C-47：due 响应丢失回滚 + ConnectionAbortedError ----------------


def test_due_response_lost_requeues_reminders(rem_file, quiet_log):
    item = {
        "id": "r_9",
        "text": "吃药",
        "at": int(time.time() * 1000) - 1000,
        "status": "pending",
    }
    rem_file.write_text(json.dumps([item], ensure_ascii=False), encoding="utf-8")
    h = FakeHandler("/api/reminders/due", json_ok=False)
    h.do_GET()
    saved = json.loads(rem_file.read_text(encoding="utf-8"))[0]
    assert saved["status"] == "retrying"
    assert "claimedAt" not in saved
    # 下一次 due 还能拿到它
    due = relay._due_reminders()
    assert [x["id"] for x in due["items"]] == ["r_9"]


def test_json_swallows_connection_aborted():
    h = relay.Handler.__new__(relay.Handler)
    h.send_response = lambda *_a, **_k: None
    h.send_header = lambda *_a, **_k: None
    h.end_headers = lambda *_a, **_k: None

    class W:
        def write(self, _raw):
            raise ConnectionAbortedError(10053, "aborted")

    h.wfile = W()
    assert h._json({"ok": True}) is False


# ---------------- C-48：浏览器 Origin / 外站 Referer 拒绝 ----------------


def test_browser_origin_and_referer_rejected(rem_file, quiet_log):
    h = FakeHandler("/api/reminders", headers={"Origin": "https://evil.example"})
    h.do_POST()
    assert h.sent[-1][0] == 403
    h = FakeHandler("/api/reminders", headers={"Referer": "https://evil.example/x"})
    h.do_POST()
    assert h.sent[-1][0] == 403
    h = FakeHandler("/healthz")
    h.do_GET()
    assert h.sent[-1][0] == 200


# ---------------- C-49：未匹配 POST 不假成功 ----------------


def test_unknown_post_route_is_404(rem_file, quiet_log):
    h = FakeHandler("/api/nope")
    h.do_POST()
    assert h.sent[-1][0] == 404
    assert h.sent[-1][1].get("ok") is False
    h = FakeHandler("/api/reminders/8/15/cancel")
    h.do_POST()
    assert h.sent[-1][0] == 404
    assert h.sent[-1][1].get("error") == "unknown_reminder_route"
