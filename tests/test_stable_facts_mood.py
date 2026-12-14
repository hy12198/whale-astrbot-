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
        sys.modules.setdefault(name, mod)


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
        {"keys": ["班", "排班"], "text": "周一、周四晚八点到早八点。"},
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

    def test_non_numeric_intensity_crashes(self, mood):
        """缺陷记录：intensity 不是数字时 `float(...)` 直接抛 ValueError。

        调用点（`on_llm_request` 的 855 行）**没有 try 包裹**，一旦 diary-mood.json
        被手改/旧版本写成 `"intensity": "abc"` 或 `""`，整个 LLM 请求钩子会抛异常。
        """
        mood.write_text(json.dumps(
            {"day": "2026-12-13", "baseline": "开心", "intensity": "abc"}, ensure_ascii=False
        ), encoding="utf-8")
        with pytest.raises(ValueError):
            self._main()._mood_carry("2026-12-14")
