"""C-12：输入框回读会吞换行，不能因此判定打字失败。"""

from bridge.drivers.uia.driver import _composer_text_matches


def test_newline_in_first_eight_chars_matches():
    # 微信回读把换行去掉，旧代码只比 text.strip()[:8] → 永远不匹配
    assert _composer_text_matches("这张没取到。\n\n同一组里的，还是换了张？",
                                  "这张没取到。同一组里的，还是换了张？")
    assert _composer_text_matches("叫魂呢。\n\n洗澡去。", "叫魂呢。洗澡去。")
    assert _composer_text_matches("在。\n\n洗完吃上没，还是已经出门了？",
                                  " 在。洗完吃上没，还是已经出门了？")


def test_whitespace_only_difference_matches():
    assert _composer_text_matches("你也是。\n油别一次加满", "你也是。 油别一次加满")


def test_different_text_does_not_match():
    assert not _composer_text_matches("这张没取到。", "另一句话")
    assert not _composer_text_matches("", "")
    assert not _composer_text_matches("原话", "")
