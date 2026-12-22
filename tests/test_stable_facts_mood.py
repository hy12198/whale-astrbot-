"""H-2 稳定事实卡 + H-1 情绪余波（2026-12-14 新逻辑）。

这两块直接影响「她答得稳不稳、像不像连着过日子的」：
  - `_facts_for(query)`：问句命中 keys 就把事实摆出来（回答骨架的数据层）
  - `_mood_carry(today)`：昨天收尾的情绪今天还带着（不能一觉醒来重置成平静）

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m pytest tests/test_stable_facts_mood.py -q
"""

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

DIARY = Path(r"D:\whale-astrbot\plugins\astrbot_plugin_whale_diary\main.py")


def _stub_astrbot():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(
        info=lambda *a, **k: None, warning=lambda *a, **k: None, error=lambda *a, **k: None
    )
    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = object
    event.filter = _Filter()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = object
    pkg.api = api
    core = types.ModuleType("astrbot.core")
    core.__path__ = []
    core_star = types.ModuleType("astrbot.core.star")
    core_star.__path__ = []
    core_filter = types.ModuleType("astrbot.core.star.filter")
    core_filter.__path__ = []
    command_mod = types.ModuleType("astrbot.core.star.filter.command")
    command_mod.GreedyStr = str
    for name, mod in {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider,
        "astrbot.core": core,
        "astrbot.core.star": core_star,
        "astrbot.core.star.filter": core_filter,
        "astrbot.core.star.filter.command": command_mod,
    }.items():
        # 强制覆盖：别的测试可能先塞了 MagicMock 版 filter（否则装饰器会把方法变成 MagicMock）
        sys.modules[name] = mod


def load_diary():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("whale_diary_h2", DIARY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


diary = load_diary()


@pytest.fixture
def facts(tmp_path, monkeypatch):
    p = tmp_path / "stable-facts.json"
    monkeypatch.setattr(diary, "STABLE_FACTS_FILE", p)
    p.write_text(json.dumps({"facts": [
        {"keys": ["咖啡"], "text": "主人一周两瓶咖啡。"},
        {"keys": ["生日"], "text": "她的生日是 11 月 15 日。"},
        {"keys": ["排班", "上班"], "text": "周一、周四晚八点到早八点。"},
        {"keys": [], "text": "没有 key 的事实不该命中。"},
        {"keys": ["空文本"], "text": ""},
    ]}, ensure_ascii=False), encoding="utf-8")
    return p


@pytest.fixture
def mood(tmp_path, monkeypatch):
    p = tmp_path / "diary-mood.json"
    monkeypatch.setattr(diary, "MOOD_FILE", p)
    return p


class TestFactsFor:
    def test_hit_single_key(self, facts):
        assert diary._facts_for("我一周喝几次咖啡") == ["主人一周两瓶咖啡。"]

    def test_hit_any_of_multiple_keys(self, facts):
        assert diary._facts_for("我下周排班怎么上") == ["周一、周四晚八点到早八点。"]
        assert diary._facts_for("我几点上班") == ["周一、周四晚八点到早八点。"]

    def test_no_key_means_empty(self, facts):
        assert diary._facts_for("今天天气怎么样") == []

    def test_empty_query(self, facts):
        assert diary._facts_for("") == []
        assert diary._facts_for(None) == []

    def test_fact_without_keys_never_hits(self, facts):
        assert diary._facts_for("没有 key 的事实不该命中") == []

    def test_empty_text_skipped(self, facts):
        assert diary._facts_for("空文本") == []

    def test_broken_json_is_safe(self, facts):
        facts.write_text("{坏", encoding="utf-8")
        assert diary._facts_for("咖啡") == []

    def test_multiple_hits_in_query_order(self, facts):
        out = diary._facts_for("咖啡和生日")
        assert len(out) == 2
        assert out[0] == "主人一周两瓶咖啡。"

    def test_one_char_key_is_ignored(self, facts):
        """Q-5：单字 key 不再参与匹配（「班」不该被「班长」触发）。"""
        facts.write_text(json.dumps({"facts": [
            {"keys": ["班"], "text": "不该命中"},
            {"keys": ["排班"], "text": "该命中"},
        ]}, ensure_ascii=False), encoding="utf-8")
        assert diary._facts_for("班长叫什么") == []
        assert diary._facts_for("班长排班怎么排") == ["该命中"]


class TestMoodCarry:
    def _main(self):
        return diary.Main.__new__(diary.Main)

    def test_yesterday_mood_is_carried(self, mood):
        mood.write_text(json.dumps({
            "day": "2026-12-13", "baseline": "委屈", "intensity": 0.55, "why": "被说了一句"
        }, ensure_ascii=False), encoding="utf-8")
        text = self._main()._mood_carry("2026-12-14")
        assert "委屈" in text
        assert "0.6" in text or "0.5" in text
        assert "被说了一句" in text

    def test_same_day_not_carried(self, mood):
        mood.write_text(json.dumps({"day": "2026-12-14", "baseline": "委屈", "intensity": 0.5}),
                        encoding="utf-8")
        assert self._main()._mood_carry("2026-12-14") == ""

    def test_older_than_yesterday_not_carried(self, mood):
        """C-56：没写日记那天快照会停在更早日期，不能当成「昨天收尾」。"""
        mood.write_text(json.dumps({
            "day": "2026-12-12", "baseline": "烦躁", "intensity": 0.6, "why": "三天前的事"
        }, ensure_ascii=False), encoding="utf-8")
        text = self._main()._mood_carry("2026-12-14")
        assert "烦躁" not in text
        assert "三天前的事" not in text

    def test_missing_file(self, mood):
        assert self._main()._mood_carry("2026-12-14") == ""

    def test_missing_baseline(self, mood):
        mood.write_text(json.dumps({"day": "2026-12-13", "intensity": 0.5}), encoding="utf-8")
        assert self._main()._mood_carry("2026-12-14") == ""

    def test_no_why_still_works(self, mood):
        mood.write_text(json.dumps({"day": "2026-12-13", "baseline": "开心", "intensity": 0.8}),
                        encoding="utf-8")
        text = self._main()._mood_carry("2026-12-14")
        assert "开心" in text
        assert "记着是因为" not in text

    def test_broken_json(self, mood):
        mood.write_text("not json", encoding="utf-8")
        assert self._main()._mood_carry("2026-12-14") == ""

    def test_non_numeric_intensity_is_safe(self, mood):
        """Q-1 修完：intensity 不是数字时不许抛——坏文件不能把整轮注入带崩。

        （这条原来是 characterization test，断言 `ValueError`；修完必须翻过来。）
        """
        for bad in ("abc", "", None, [], {"x": 1}):
            mood.write_text(json.dumps(
                {"day": "2026-12-13", "baseline": "开心", "intensity": bad},
                ensure_ascii=False,
            ), encoding="utf-8")
            got = self._main()._mood_carry("2026-12-14")
            assert "开心" in got
            assert "强度 0.0" in got


class TestInjectDiarySurvivesBadMood:
    """Q-1 的调用点验收：坏 mood 文件时整轮注入不许塌，其余块照常。"""

    def test_bad_mood_does_not_break_other_blocks(self, mood):
        import asyncio
        import sqlite3
        import types

        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE memory_units (id TEXT PRIMARY KEY, at INTEGER, session TEXT,"
            " day TEXT, user_msg TEXT, reply TEXT, faces TEXT, salience TEXT,"
            " total REAL, source TEXT)"
        )
        con.execute(
            "CREATE TABLE diary_entries (day TEXT PRIMARY KEY, text TEXT,"
            " written_at INTEGER)"
        )
        # 日期用「运行时今天」——写死 2026-12-14 会过了午夜就挂（2026-12-15 00:00 真挂了）
        import time as _time

        today = _time.strftime("%Y-%m-%d")
        yesterday = _time.strftime("%Y-%m-%d", _time.localtime(_time.time() - 86400))
        con.execute(
            f"INSERT INTO memory_units VALUES ('a', 1000, 'wechat:private:wxid_c5jpthmgpy6222', '{today}',"
            " '九点睡醒了', '嗯', '{}', '{}', 7.0, 'chat')"
        )
        con.execute(
            f"INSERT INTO diary_entries VALUES ('{today}', '今天的日记正文', 1)"
        )
        con.execute(
            f"INSERT INTO diary_entries VALUES ('{yesterday}', '昨天的日记正文', 1)"
        )
        con.commit()

        mood.write_text(
            json.dumps({"day": yesterday, "baseline": "开心", "intensity": "abc"},
                       ensure_ascii=False),
            encoding="utf-8",
        )
        inst = diary.Main.__new__(diary.Main)
        inst.con = con
        req = types.SimpleNamespace(prompt="你好", system_prompt="")
        event = types.SimpleNamespace(get_sender_id=lambda: diary.MASTER_WXID)

        asyncio.run(inst.inject_diary(event, req))

        assert "【你昨天的日记" in req.system_prompt
        assert "【你今天写的日记" not in req.system_prompt
        assert "【你心里有数的几件事】" in req.system_prompt
        assert "【昨天没散的那点情绪】" in req.system_prompt
        assert "强度 0.0" in req.system_prompt


class TestDiaryInjectionSplit:
    """T-3：今天日记只在被问到时注入；默认给昨天已定稿的。"""

    def test_yesterday_question_does_not_trigger_today(self):
        assert diary._asks_for_today_diary("你昨天的日记写了啥") is False
        assert diary._asks_for_today_diary("你今天日记里写了啥") is True
        assert diary._asks_for_today_diary("你今天都干了啥") is False

    def test_today_diary_injected_when_asked(self, mood):
        import asyncio
        import sqlite3
        import time as _time
        import types

        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE memory_units (id TEXT PRIMARY KEY, at INTEGER, session TEXT,"
            " day TEXT, user_msg TEXT, reply TEXT, faces TEXT, salience TEXT,"
            " total REAL, source TEXT)"
        )
        con.execute(
            "CREATE TABLE diary_entries (day TEXT PRIMARY KEY, text TEXT,"
            " written_at INTEGER)"
        )
        today = _time.strftime("%Y-%m-%d")
        yesterday = _time.strftime("%Y-%m-%d", _time.localtime(_time.time() - 86400))
        con.execute(
            f"INSERT INTO diary_entries VALUES ('{today}', '今天的日记正文', 1)"
        )
        con.execute(
            f"INSERT INTO diary_entries VALUES ('{yesterday}', '昨天的日记正文', 1)"
        )
        con.commit()
        inst = diary.Main.__new__(diary.Main)
        inst.con = con
        req = types.SimpleNamespace(prompt="你今天日记里写了啥", system_prompt="")
        event = types.SimpleNamespace(get_sender_id=lambda: diary.MASTER_WXID)
        asyncio.run(inst.inject_diary(event, req))
        assert "【你昨天的日记" in req.system_prompt
        assert "【你今天写的日记" in req.system_prompt


class TestOldSearchOwnership:
    """X-4：旧事检索归 xingxi；whale_diary 不再注【你翻到的旧事】。"""

    def test_diary_does_not_inject_old_search_block(self):
        import asyncio
        import sqlite3
        import time as _time
        import types

        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE memory_units (id TEXT PRIMARY KEY, at INTEGER, session TEXT,"
            " day TEXT, user_msg TEXT, reply TEXT, faces TEXT, salience TEXT,"
            " total REAL, source TEXT)"
        )
        con.execute(
            "CREATE TABLE diary_entries (day TEXT PRIMARY KEY, text TEXT,"
            " written_at INTEGER)"
        )
        old_day = _time.strftime("%Y-%m-%d", _time.localtime(_time.time() - 5 * 86400))
        con.execute(
            "INSERT INTO memory_units VALUES ('x4', 1000, '', ?,"
            " '我一周喝几次咖啡？', '一周两瓶', '{}', '{}', 7.0, 'chat')",
            (old_day,),
        )
        con.commit()
        inst = diary.Main.__new__(diary.Main)
        inst.con = con
        req = types.SimpleNamespace(prompt="我一周喝几次咖啡？", system_prompt="")
        event = types.SimpleNamespace(get_sender_id=lambda: diary.MASTER_WXID)
        asyncio.run(inst.inject_diary(event, req))
        assert "【你翻到的旧事】" not in req.system_prompt
