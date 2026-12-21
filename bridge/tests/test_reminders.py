"""C-3：新桥接补回提醒轮询 / 发送 / 回执。"""

from bridge.main import reminder_tick
from bridge.models import OutboundReply


class FakeTransport:
    def __init__(self, due):
        self.due = due
        self.acks = []

    def reminders_due(self):
        return self.due

    def reminder_ack(self, rid, ok, error=""):
        self.acks.append((rid, ok, error))
        return True


class FakeOutbox:
    def __init__(self):
        self.items = []

    def enqueue(self, reply):
        self.items.append(reply)


def test_due_reminder_is_enqueued_and_acked_after_send():
    tr = FakeTransport(
        {"ok": True, "items": [{"id": "r1", "text": "测试提醒", "wxid": "wxid_owner"}], "nextDueAt": 0}
    )
    ob = FakeOutbox()
    assert reminder_tick(tr, ob) == 1
    assert len(ob.items) == 1
    reply = ob.items[0]
    assert isinstance(reply, OutboundReply)
    assert reply.chat_id == "wxid_owner"
    assert reply.bubbles == ("测试提醒",)
    assert tr.acks == []  # 发送完成前不能先回执
    reply.on_result(True, "")
    assert tr.acks == [("r1", True, "")]


def test_failed_send_acks_failure():
    tr = FakeTransport({"items": [{"id": "r2", "text": "测试", "wxid": "w"}]})
    ob = FakeOutbox()
    reminder_tick(tr, ob)
    ob.items[0].on_result(False, "content_mismatch")
    assert tr.acks == [("r2", False, "content_mismatch")]


def test_missing_target_or_text_is_acked_failed_without_enqueue():
    tr = FakeTransport({"items": [{"id": "r3", "text": "x", "wxid": ""}, {"id": "r4", "text": "", "wxid": "w"}]})
    ob = FakeOutbox()
    assert reminder_tick(tr, ob) == 0
    assert ob.items == []
    assert [a[0] for a in tr.acks] == ["r3", "r4"]
    assert all(a[1] is False for a in tr.acks)


def test_no_due_items_does_nothing():
    tr = FakeTransport(None)
    ob = FakeOutbox()
    assert reminder_tick(tr, ob) == 0
    assert ob.items == []


def test_http_reminder_ack_posts_expected_payload(monkeypatch):
    from bridge.transport.http import HttpRelay

    calls = []

    class Resp:
        status_code = 200

        def json(self):
            return {"ok": True}

    def fake_post(url, json=None, timeout=None):
        calls.append((url, json, timeout))
        return Resp()

    monkeypatch.setattr("bridge.transport.http.requests.post", fake_post)
    t = HttpRelay(__import__("bridge.config", fromlist=["RelayConfig"]).RelayConfig())
    assert t.reminder_ack("r1", False, "微信发送失败") is True
    url, body, _timeout = calls[0]
    assert url.endswith("/api/reminders/ack")
    assert body == {"id": "r1", "ok": False, "error": "微信发送失败"}
