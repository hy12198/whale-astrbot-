"""主动搭话（care）在桥接侧的轮询（2026-12-15 补）。

背景：旧家的 `loop_mixin.care_watch` 搬家时没被搬过来——relay 的三个接口
（/api/care/due、/api/care、/api/care/sent）一直在，但新桥接没有轮询方，
所以她再也不会主动找人（主人 12-15 15:26 问「为啥最近都不主动找我了」）。
"""

import json

from bridge.main import care_tick
from bridge.models import OutboundReply
from bridge.transport.base import CareDecision


class FakeTransport:
    def __init__(self, due=None, text="在吗？今天怎么样"):
        self.due = due
        self.text = text
        self.sent = []
        self.due_args = []

    def care_due(self, last_ms=0, sent_today=0):
        self.due_args.append((last_ms, sent_today))
        return self.due

    def care_generate(self, chat_id):
        return self.text

    def care_sent(self, chat_id, name, text, kind="private"):
        self.sent.append((chat_id, name, text, kind))


class FakeOutbox:
    def __init__(self):
        self.items = []

    def enqueue(self, reply):
        self.items.append(reply)


def test_sends_and_records(tmp_path):
    st = tmp_path / "care-state.json"
    tr = FakeTransport(
        CareDecision(chat_id="wxid_x", name="02", kind="private"), "下午好"
    )
    ob = FakeOutbox()
    assert care_tick(tr, ob, st, now=1797317000) == "queued"
    assert len(ob.items) == 1
    reply = ob.items[0]
    assert isinstance(reply, OutboundReply)
    assert reply.chat_id == "wxid_x"
    assert reply.bubbles == ("下午好",)
    # C-39：入队时还没记账，发送结果回调成功后才记
    assert tr.sent == []
    assert not st.exists()
    assert reply.on_result is not None
    reply.on_result(True, "")
    assert tr.sent == [("wxid_x", "02", "下午好", "private")]
    saved = json.loads(st.read_text(encoding="utf-8"))
    assert saved["count"] == 1


def test_failed_send_does_not_consume_quota(tmp_path):
    """C-39：发送失败时不回执 relay、不写 care-state，下次还能再搭话。"""
    st = tmp_path / "care-state.json"
    tr = FakeTransport(CareDecision(chat_id="wxid_x", name="02", kind="private"))
    ob = FakeOutbox()
    care_tick(tr, ob, st, now=1797317000)
    ob.items[0].on_result(False, "draft_dirty")
    assert tr.sent == []
    assert not st.exists()


def test_sent_today_is_passed_back(tmp_path):
    st = tmp_path / "care-state.json"
    tr = FakeTransport(CareDecision(chat_id="wxid_x"))
    ob = FakeOutbox()
    care_tick(tr, ob, st, now=1797317000)
    ob.items[0].on_result(True, "")  # C-39：成功后才记账
    care_tick(tr, ob, st, now=1797317001)
    assert tr.due_args[-1][1] == 1  # 同一天第二次：sentToday=1


def test_not_due_sends_nothing(tmp_path):
    st = tmp_path / "care-state.json"
    tr = FakeTransport(None)
    ob = FakeOutbox()
    assert care_tick(tr, ob, st, now=1797317000) == "not_due"
    assert ob.items == []
    assert not st.exists()


def test_empty_text_sends_nothing(tmp_path):
    st = tmp_path / "care-state.json"
    tr = FakeTransport(CareDecision(chat_id="wxid_x"), text="")
    ob = FakeOutbox()
    assert care_tick(tr, ob, st, now=1797317000) == "no_text"
    assert ob.items == []


def test_http_care_due_parses_target():
    from bridge.transport.http import HttpRelay

    class Resp:
        status_code = 200

        def __init__(self, payload):
            self._p = payload

        def json(self):
            return self._p

    class Sess:
        def __init__(self):
            self.calls = []

        def get(self, url, params=None, timeout=None):
            self.calls.append((url, params))
            return Resp(
                {"ok": True, "due": True, "target": {"wxid": "w1", "name": "02", "kind": "private"}}
            )

        def post(self, url, json=None, timeout=None):
            self.calls.append((url, json))
            return Resp({"ok": True})

    from bridge.config import RelayConfig

    sess = Sess()
    t = HttpRelay(RelayConfig(), session=sess)
    d = t.care_due(1234, 2)
    assert d is not None and d.chat_id == "w1" and d.name == "02"
    url, params = sess.calls[0]
    assert url.endswith("/api/care/due")
    assert params == {"last": 1234, "sentToday": 2}
