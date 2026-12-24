"""C-72：B站主动分享 relay 队列（独立于 care，每天最多 8 条）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

RELAY_FILE = Path(r"D:\whale-astrbot\whale-relay.py")


def _load():
    spec = importlib.util.spec_from_file_location("whale_relay_bili_share", RELAY_FILE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


relay = _load()


class FakeHandler(relay.Handler):
    def __init__(self, path, body=None):
        self.path = path
        self.headers = {}
        self._test_body = body or {}
        self.sent = []

    def _body(self):
        return self._test_body

    def _json(self, obj, status=200):
        self.sent.append((status, obj))
        return True


def test_bili_share_queue_ack_and_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(relay, "BILI_SHARE_FILE", tmp_path / "bili-share.json")
    monkeypatch.setattr(relay, "BILI_SHARE_CAP", 2)
    monkeypatch.setattr(relay, "log", lambda *_a, **_k: None)

    def post(text, bvid):
        h = FakeHandler("/api/bili_share", {"text": text, "bvid": bvid})
        h.do_POST()
        return h.sent[-1]

    status, first = post("第一条", "BV1shareAAAA")
    assert status == 200 and first["ok"] is True and first["remaining"] == 1
    status, second = post("第二条", "BV1shareBBBB")
    assert status == 200 and second["ok"] is True and second["remaining"] == 0
    status, third = post("第三条", "BV1shareCCCC")
    assert third["ok"] is False and "daily_cap" in str(third.get("error"))

    due = FakeHandler("/api/bili_share/due")
    due.do_GET()
    item = due.sent[-1][1]["item"]
    assert item["text"] == "第一条"
    assert due.sent[-1][1]["target"]["wxid"] == relay.MASTER_WXID

    ack = FakeHandler("/api/bili_share/ack", {"id": item["id"], "ok": True})
    ack.do_POST()
    assert ack.sent[-1][1]["ok"] is True
    due2 = FakeHandler("/api/bili_share/due")
    due2.do_GET()
    assert due2.sent[-1][1]["item"]["text"] == "第二条"


def test_bili_share_failed_ack_does_not_count_as_sent(tmp_path, monkeypatch):
    monkeypatch.setattr(relay, "BILI_SHARE_FILE", tmp_path / "bili-share.json")
    monkeypatch.setattr(relay, "log", lambda *_a, **_k: None)
    h = FakeHandler("/api/bili_share", {"text": "可能没发出去", "bvid": "BV1shareAAAA"})
    h.do_POST()
    due = FakeHandler("/api/bili_share/due")
    due.do_GET()
    item = due.sent[-1][1]["item"]
    ack = FakeHandler("/api/bili_share/ack", {"id": item["id"], "ok": False, "error": "draft_dirty"})
    ack.do_POST()
    st = relay._bili_share_load()
    assert st["queue"] == []
    assert st["sent"] == []
