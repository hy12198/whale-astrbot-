"""C-72：bridge 侧独立 B站分享 tick；不能挤占 care 队列。"""

from bridge.main import bili_share_tick
from bridge.models import OutboundReply


class FakeTransport:
    def __init__(self, item=None):
        self.item = item
        self.acks = []

    def bili_share_due(self):
        return self.item

    def bili_share_ack(self, share_id, ok, error=""):
        self.acks.append((share_id, ok, error))


class FakeOutbox:
    def __init__(self):
        self.items = []

    def enqueue(self, reply):
        self.items.append(reply)


def test_bili_share_tick_queues_and_acks_on_success():
    tr = FakeTransport(
        {"id": "s1", "text": "这个视频讲得挺有意思\nhttps://www.bilibili.com/video/BV1x", "chat_id": "c1", "name": "02"}
    )
    ob = FakeOutbox()
    assert bili_share_tick(tr, ob) == "queued"
    assert len(ob.items) == 1
    reply = ob.items[0]
    assert isinstance(reply, OutboundReply)
    assert reply.chat_id == "c1"
    assert "这个视频讲得挺有意思" in reply.bubbles[0]
    assert tr.acks == []
    reply.on_result(True, "")
    assert tr.acks == [("s1", True, "")]


def test_bili_share_tick_no_item_and_failure_ack():
    ob = FakeOutbox()
    assert bili_share_tick(FakeTransport(None), ob) == "none"
    tr = FakeTransport({"id": "s2", "text": "x", "chat_id": "c1", "name": "02"})
    assert bili_share_tick(tr, ob) == "queued"
    ob.items[0].on_result(False, "draft_dirty")
    assert tr.acks == [("s2", False, "draft_dirty")]
