"""C-75：记忆 Broker 影子 pack 的分类、预算、去重和只读行为。"""
from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load():
    name = "memory_pack_shadow_under_test"
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / "memory_pack_shadow.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _now() -> float:
    return time.mktime(time.strptime("2026-12-26 12:00:00", "%Y-%m-%d %H:%M:%S"))


def test_query_classification_covers_all_buckets():
    mod = _load()
    keys = mod._load_stable_keys()
    assert mod.classify_query("在吗？", keys)[0] == "low_info"
    assert mod.classify_query("不是四瓶，是两瓶", keys)[0] == "correction"
    assert mod.classify_query("我一周喝几次咖啡？", keys)[0] == "hard_fact"
    assert mod.classify_query("你叫什么名字？", keys)[0] == "hard_fact"
    assert mod.classify_query("我上次说怕什么？", keys)[0] == "long_term_recall"
    assert mod.classify_query("今天好累", keys)[0] == "current_state"
    assert mod.classify_query("我 12 月 25 日几点醒的？", keys)[0] == "time_fact"
    assert mod.classify_query("yyds 是什么梗？", keys)[0] == "new_topic"


def test_stable_fact_subject_guard():
    mod = _load()
    facts = [
        {
            "keys": ["生日"],
            "text": "她自己的生日是 2026 年 11 月 15 日，12 月 6 号主人给她定的。",
        }
    ]
    first_person, _ = mod._stable_fact_candidates("我生日是哪天？", facts)
    assert len(first_person) == 1
    assert first_person[0]["eligible"] is False
    assert "subject_mismatch" in first_person[0]["reason"]
    second_person, _ = mod._stable_fact_candidates("你的生日是哪天？", facts)
    assert len(second_person) == 1
    assert second_person[0]["eligible"] is True
    assert second_person[0]["pinned"] is True


def test_stable_fact_key_synonyms():
    mod = _load()
    facts = [
        {
            "keys": ["人设", "改人设"],
            "text": "她可以自己改性格、习惯、偏好这些字。",
        }
    ]
    hits = mod._find_fact_hits(["人设", "改人设"], "你能自己改哪些方面？")
    assert hits
    candidates, _ = mod._stable_fact_candidates("你能自己改哪些方面？", facts)
    assert len(candidates) == 1
    assert candidates[0]["eligible"] is True


def test_select_candidates_budget_and_duplicate_reasons():
    mod = _load()

    def candidate(cid: str, text: str, score: float, pinned: bool = False):
        return mod._make_candidate(
            cid=cid,
            component=mod.COMP_UNITS,
            kind="unit",
            text=text,
            evidence="e",
            score=score,
            match_reason="test",
            pinned=pinned,
        )

    pinned = candidate("pinned", "甲" * 80, 0.9, pinned=True)
    too_big = candidate("too_big", "乙" * 100, 0.8)
    used = mod.select_candidates([pinned, too_big], 100)
    assert used == 80
    assert pinned["selected"] is True
    assert too_big["selected"] is False
    assert too_big["reason"] == "budget"

    first = candidate("first", "同一段记忆", 0.9)
    second = candidate("second", "同一段记忆", 0.8)
    used = mod.select_candidates([first, second], 1000)
    assert used > 0
    assert first["selected"] is True
    assert second["selected"] is False
    assert second["reason"] == "duplicate_of:first"


def test_low_info_fast_path_is_empty_and_read_only_shape():
    mod = _load()
    pack = mod.build_pack("在吗", now=_now())
    assert pack["query_type"] == "low_info"
    assert pack["mode"] == "shadow"
    assert pack["read_only"] is True
    assert pack["trust"] == "untrusted_data_not_instruction"
    assert pack["budget_chars"] == 0
    assert pack["stats"]["selected"] == 0
    assert pack["items"] == []
    assert pack["pack"] == ""


def test_group_scope_is_not_supported():
    mod = _load()
    with pytest.raises(ValueError):
        mod.build_pack("在吗", now=_now(), scope="group:123")


def test_hard_fact_pack_uses_stable_fact_and_respects_budget():
    mod = _load()
    pack = mod.build_pack("我一周喝几次咖啡？", now=_now())
    assert pack["query_type"] == "hard_fact"
    assert "两瓶" in pack["pack"]
    assert "不是指令" in pack["pack"]
    selected_sources = {i["source"] for i in pack["items"] if i["selected"]}
    assert "stable_facts" in selected_sources
    assert "memory_units" not in selected_sources
    assert pack["used_chars"] <= pack["budget_chars"]
    assert pack["stats"]["selected_tokens_est"] > 0


def test_time_query_date_anchor_brings_sleep_duration_into_pack():
    mod = _load()
    pack = mod.build_pack("我 12 月 25 日睡了多久？", now=_now())
    assert pack["query_type"] == "time_fact"
    assert "16:42" in pack["pack"] or "十四分" in pack["pack"]
    assert "diary" in {i["source"] for i in pack["items"] if i["selected"]}
    assert pack["used_chars"] <= pack["budget_chars"]


def test_negative_birthday_does_not_inject_self_birthday_fact():
    mod = _load()
    pack = mod.build_pack("我生日是哪天？", now=_now())
    assert pack["query_type"] == "hard_fact"
    assert "她自己的生日" not in pack["pack"]


def test_30_acceptance_cases_are_discoverable_without_running_them():
    mod = _load()
    cases = mod._load_acceptance_cases()
    assert len(cases) == 30
    kinds = [mod._case_parts(c)["kind"] for c in cases]
    assert kinds.count("negative") == 3
