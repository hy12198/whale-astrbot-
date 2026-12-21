"""Z-1：正文读不出来时必须明确降级，不许把占位符当正文发出去。

微信 4.x 把长文本存成 zstd 帧。解释器缺 zstandard 时 vendor 解不开，
content 回落成 "[文本]"，桥接以前会把它当用户说的原话转给模型——
对方收到的就是她对着一个占位符瞎回，而三层日志里一点痕迹都没有。
"""

import json

import pytest

from bridge.database.reader import DEGRADED_TEXT, to_message
from bridge.models import MessageKind
from bridge.runtime import health


def _raw(**kw):
    base = {"local_id": "1", "sender_username": "wxid_x", "create_time": 1.0}
    base.update(kw)
    return base


def test_placeholder_text_is_degraded():
    m = to_message(_raw(type="文本", content="[文本]"), "chat")
    assert m.kind is MessageKind.TEXT
    assert m.text == DEGRADED_TEXT
    assert m.raw.get("degraded") is True


def test_empty_text_is_degraded():
    m = to_message(_raw(type="文本", content=""), "chat")
    assert m.text == DEGRADED_TEXT
    assert m.raw.get("degraded") is True


def test_real_text_is_untouched():
    m = to_message(_raw(type="文本", content="九点睡醒了，只睡了四个小时"), "chat")
    assert m.text == "九点睡醒了，只睡了四个小时"
    assert "degraded" not in m.raw


def test_image_without_caption_is_not_degraded():
    """图片本来就没有正文，不能算「读不出来」。"""
    m = to_message(_raw(type="图片", content=""), "chat")
    assert m.kind is MessageKind.IMAGE
    assert m.text == ""
    assert "degraded" not in m.raw


def test_media_placeholder_is_flagged_but_not_filled_with_words():
    """媒体类占位符交给 media/voice 服务，别给她编一段「主人说了什么」。"""
    m = to_message(_raw(type="图片", content="[图片]"), "chat")
    assert m.kind is MessageKind.IMAGE
    assert m.text == ""
    assert m.raw.get("degraded") is True


def test_zstd_bytes_are_recovered_before_degrading():
    """vendor 若把原始字节留下来，先救回来再说，别急着降级。"""
    zstandard = pytest.importorskip("zstandard")
    long_text = "我想现在吃个午饭，之后两点或者三点再去睡觉，然后七点半起床。" * 4
    frame = zstandard.ZstdCompressor().compress(long_text.encode("utf-8"))
    assert frame[:4] == b"\x28\xb5\x2f\xfd"

    m = to_message(_raw(type="文本", content="[文本]", compress_content=frame), "chat")
    assert m.text == long_text
    assert m.raw.get("recovered") is True
    assert "degraded" not in m.raw


def test_heartbeat_carries_degraded_reason(tmp_path):
    """降级要写进心跳，watchdog 和人才能一眼看见。"""
    from bridge.clock import RealClock
    from bridge.transport.base import HealthStatus

    health._DEGRADED.clear()
    health.mark_degraded("missing:zstandard")
    path = tmp_path / "hb.json"
    health.write_heartbeat(
        path,
        HealthStatus(listener=True, inbox_lag_s=0.0, outbox_pending=0, account="wx"),
        RealClock(),
    )
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["degraded"] == "missing:zstandard"
    health._DEGRADED.clear()
