"""C-13：图片本地副本还没落盘时，等一等再读。"""

from bridge.models import Message
from bridge.services.media import MediaService


def _msg():
    return Message(id="m1", chat_id="c1", sender_id="u1", kind="image", text="", created_at=0.0, seq=1)


def test_retries_until_image_ready():
    calls = []
    seen = []
    state = {"n": 0}

    def decrypt(_m):
        state["n"] += 1
        calls.append(state["n"])
        return b"jpeg" if state["n"] >= 3 else None

    svc = MediaService(decrypt, lambda b: "粉色房间", sleep=lambda s: seen.append(s))
    assert svc.describe(_msg()) == "粉色房间"
    assert calls == [1, 2, 3]
    assert seen == [0.25, 0.25]


def test_gives_up_after_bounded_retries():
    calls = []
    sleeps = []
    svc = MediaService(
        lambda _m: calls.append(1) or None,
        lambda b: "never",
        retries=4,
        sleep=lambda s: sleeps.append(s),
    )
    assert svc.describe(_msg()) == ""
    assert len(calls) == 4
    assert len(sleeps) == 3


def test_no_delay_after_success_on_first_try():
    sleeps = []
    svc = MediaService(lambda _m: b"jpeg", lambda b: "ok", sleep=sleeps.append)
    assert svc.describe(_msg()) == "ok"
    assert sleeps == []
