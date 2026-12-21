"""C-19：文本气泡发完后按 sticker_id 领取/发送/回执表情包。"""

from pathlib import Path

from bridge.models import OutboundReply, SendResult
from bridge.services.inbox import Inbox


class FakeTransport:
    def __init__(self):
        self.claims = []
        self.acks = []

    def sticker_claim(self, job_id):
        self.claims.append(job_id)
        return {"path": str(Path("/tmp/sticker.jpg")), "chat": "c1"}

    def sticker_ack(self, job_id, status, error=""):
        self.acks.append((job_id, status, error))
        return True


class FakeSticker:
    def __init__(self, result):
        self.result = result
        self.sent = []

    def send(self, chat_id, path):
        self.sent.append((chat_id, path))
        return self.result


def _inbox(transport, sticker):
    inbox = Inbox.__new__(Inbox)
    inbox._transport = transport
    inbox._sticker = sticker
    return inbox


def test_sticker_is_claimed_and_confirmed_after_text_sent():
    tr = FakeTransport()
    st = FakeSticker(SendResult(ok=True, state="submitted"))
    reply = OutboundReply(chat_id="c1", bubbles=("hi",), sticker_id="job1")
    cb = _inbox(tr, st)._sticker_callback(reply)
    cb(True, "")
    assert tr.claims == ["job1"]
    assert st.sent and st.sent[0][0] == "c1"
    assert tr.acks == [("job1", "confirmed", "")]


def test_sticker_not_sent_when_text_send_failed():
    tr = FakeTransport()
    st = FakeSticker(SendResult(ok=True, state="submitted"))
    reply = OutboundReply(chat_id="c1", bubbles=("hi",), sticker_id="job2")
    cb = _inbox(tr, st)._sticker_callback(reply)
    cb(False, "content_mismatch")
    assert tr.claims == []
    assert st.sent == []
    assert tr.acks == [("job2", "failed", "content_mismatch")]


def test_sticker_unconfirmed_is_not_reported_as_confirmed():
    tr = FakeTransport()
    st = FakeSticker(SendResult(ok=False, state="submitted", reason="unconfirmed"))
    reply = OutboundReply(chat_id="c1", bubbles=("hi",), sticker_id="job3")
    cb = _inbox(tr, st)._sticker_callback(reply)
    cb(True, "")
    assert tr.acks == [("job3", "unconfirmed", "unconfirmed")]
