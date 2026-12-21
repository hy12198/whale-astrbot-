"""C-6：微信卡片/引用消息 XML 解析。"""

from bridge.models import Message, MessageKind
from bridge.services.inbox import Inbox, _card_text


def _inbox():
    box = Inbox.__new__(Inbox)
    box._media = None
    return box


def test_card_title_url_and_quote_are_extracted():
    xml = """<?xml version="1.0"?>
    <msg><appmsg>
      <title>这话说的在理</title>
      <descr>转正底气</descr>
      <url>https://example.com/a</url>
      <refermsg>
        <displayname>deepseek</displayname>
        <content>多 2500。活你干得多。</content>
      </refermsg>
    </appmsg></msg>"""
    text = _card_text(xml)
    assert "这话说的在理" in text
    assert "转正底气" in text
    assert "引用 deepseek：多 2500" in text
    assert "https://example.com/a" in text
    msg = Message(id="m1", chat_id="c1", sender_id="u1", kind=MessageKind.CARD,
                  text=xml, created_at=0.0, seq=1)
    out = _inbox()._enrich(msg)
    assert out.text.startswith("（卡片消息：")
    assert "这话说的在理" in out.text


def test_unparseable_card_falls_back_clearly():
    msg = Message(id="m2", chat_id="c1", sender_id="u1", kind=MessageKind.CARD,
                  text="not xml", created_at=0.0, seq=2)
    out = _inbox()._enrich(msg)
    assert out.text == "（卡片消息，内容没解析）"
