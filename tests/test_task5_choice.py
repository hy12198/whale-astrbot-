"""任务 5「选择与代价」：候选、选择、放弃、回看（2026-12-14）。

验收要点（来自 `docs/提示词-任务5-选择与代价-2026-12-14.md` §5.1）：
  1. 候选 ≥2 → 记一条，discarded = 候选数 - 1
  2. 候选 <2 → 不记（不许凑假选择）
  3. chose 不在候选里 → 以候选第一条为准
  4. discarded 必须在候选里（防她编）
  5. 只回看 reviewed=false 的；看过就置 true
  6. /evolve choice A|B → chose == A
  7. 30 条上限不删 reviewed=false 的
"""

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(r"D:\whale-astrbot")
ALIVE = ROOT / "plugins" / "astrbot_plugin_whale_alive" / "main.py"
EVOLVE = ROOT / "plugins" / "astrbot_plugin_whale_evolve" / "main.py"


def _stub_astrbot():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
        debug=lambda *a, **k: None,
    )
    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = object
    event.filter = _Filter()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = object
    pkg.api = api
    for name, mod in {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider,
    }.items():
        sys.modules.setdefault(name, mod)

    # whale_evolve 用到 GreedyStr
    cmd = types.ModuleType("astrbot.core.star.filter.command")
    cmd.GreedyStr = str
    core = types.ModuleType("astrbot.core")
    core_star = types.ModuleType("astrbot.core.star")
    pkg.core = core
    for name, mod in {
        "astrbot.core": core,
        "astrbot.core.star": core_star,
        "astrbot.core.star.filter": types.ModuleType("astrbot.core.star.filter"),
        "astrbot.core.star.filter.command": cmd,
    }.items():
        sys.modules.setdefault(name, mod)


def _load(name: str, path: Path):
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


alive = _load("whale_alive_task5", ALIVE)
evolve = _load("whale_evolve_task5", EVOLVE)


def _write(path: Path, payload) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture()
def tmp_env(tmp_path, monkeypatch):
    """把两个插件的落盘路径全指到临时目录。"""
    choices = tmp_path / "choices.json"
    _write(choices, {"items": []})
    draft = tmp_path / "draft"
    draft.mkdir()
    (draft / f"{alive._today()}.md").write_text("# 草稿\n", encoding="utf-8")

    monkeypatch.setattr(alive, "CHOICES_FILE", choices)
    monkeypatch.setattr(alive, "DRAFT_DIR", draft)
    monkeypatch.setattr(alive, "DATA_DIR", tmp_path)
    monkeypatch.setattr(alive, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(alive, "WANTS_FILE", tmp_path / "wants.json")
    monkeypatch.setattr(alive, "SELF_FILE", tmp_path / "self.json")
    monkeypatch.setattr(alive, "PROMISES_FILE", tmp_path / "promises.json")
    monkeypatch.setattr(evolve, "CHOICES", choices)
    return tmp_path


def _choices(choices_file: Path) -> list[dict]:
    return json.loads(choices_file.read_text(encoding="utf-8"))["items"]


class CandidateTest:
    pass


class TestCandidates:
    def test_comes_from_real_sources(self, tmp_env, monkeypatch):
        monkeypatch.setattr(
            alive,
            "WANTS_FILE",
            _write(
                tmp_env / "wants.json",
                {"items": [{"text": "想搞明白无名的大招", "status": "want"}]},
            ),
        )
        monkeypatch.setattr(
            alive,
            "SELF_FILE",
            _write(
                tmp_env / "self.json",
                {"goals": [{"text": "想成为听完会停一下再说话的人", "progress": 0.2}]},
            ),
        )
        monkeypatch.setattr(
            alive,
            "PROMISES_FILE",
            _write(
                tmp_env / "promises.json",
                {"items": [{"text": "带加班那两天配着喝咖啡", "done": False}]},
            ),
        )
        got = alive._build_candidates(3)
        assert len(got) == 3
        assert "无名" in got[0]
        assert "停一下" in got[1]
        assert "咖啡" in got[2]

    def test_finished_goal_is_not_a_candidate(self, tmp_env, monkeypatch):
        monkeypatch.setattr(
            alive,
            "SELF_FILE",
            _write(
                tmp_env / "self.json",
                {"goals": [{"text": "已经做到的事", "progress": 1.0}]},
            ),
        )
        assert alive._build_candidates(3) == []

    def test_empty_sources_give_no_candidates(self, tmp_env, monkeypatch):
        for name in ("WANTS_FILE", "SELF_FILE", "PROMISES_FILE"):
            monkeypatch.setattr(alive, name, tmp_env / "missing.json")
        assert alive._build_candidates(3) == []
        assert alive._choice_needed([]) is False
        assert alive._choice_needed(["一件"]) is False
        assert alive._choice_needed(["一件", "两件"]) is True


class TestParse:
    def test_valid_json(self):
        chose, dropped, why = alive._parse_choice_json(
            '{"chose": "整理 B 站日报", "reason": "攒太多了"}',
            ["整理 B 站日报", "查无名的大招"],
        )
        assert chose == "整理 B 站日报"
        assert dropped == ["查无名的大招"]
        assert why == "攒太多了"

    def test_made_up_candidate_falls_back_to_first(self):
        chose, dropped, _ = alive._parse_choice_json(
            '{"chose": "我自己编的一件事", "reason": "x"}',
            ["A 件", "B 件"],
        )
        assert chose == "A 件"
        assert dropped == ["B 件"]

    def test_garbage_output_falls_back(self):
        chose, dropped, _ = alive._parse_choice_json("我想想啊", ["A 件", "B 件"])
        assert chose == "A 件"
        assert dropped == ["B 件"]

    def test_discarded_is_always_subset_of_candidates(self):
        candidates = ["A 件", "B 件", "C 件"]
        chose, dropped, _ = alive._parse_choice_json(
            '{"chose": "C 件", "discarded": ["不存在的一件"]}', candidates
        )
        assert chose == "C 件"
        assert set(dropped) <= set(candidates)
        assert len(dropped) == 2


class TestRecord:
    def test_records_with_discarded_and_old_fields(self, tmp_env):
        candidates = ["A 件", "B 件", "C 件"]
        ok = alive._maybe_record_choice(
            alive._parse_choice_json('{"chose": "B 件", "reason": "想"}' + "", candidates),
            alive._today(),
        )
        assert ok is True
        items = _choices(tmp_env / "choices.json")
        assert len(items) == 1
        item = items[0]
        for key in ("at", "chose", "discarded", "a", "b", "gaveUp", "why",
                    "source", "reviewed", "pickedUp"):
            assert key in item, key
        assert item["chose"] == "B 件"
        assert item["discarded"] == ["A 件", "C 件"]
        assert len(item["discarded"]) == len(candidates) - 1
        assert item["source"] == "auto"
        assert item["reviewed"] is False

    def test_no_choice_no_record(self, tmp_env):
        assert alive._maybe_record_choice(None, alive._today()) is False
        assert _choices(tmp_env / "choices.json") == []

    def test_one_choice_per_day(self, tmp_env):
        today = alive._today()
        assert alive._maybe_record_choice(("A 件", ["B 件"], "理由"), today) is True
        assert alive._maybe_record_choice(("B 件", ["A 件"], "又选"), today) is False
        assert len(_choices(tmp_env / "choices.json")) == 1


class TestReview:
    def test_only_unreviewed_then_marked(self, tmp_env, monkeypatch):
        today = alive._today()
        alive._maybe_record_choice(("A 件", ["B 件"], "想"), today)
        text, items = alive._pending_discarded(3)
        assert "【你最近放掉的】" in text
        assert "B 件" in text
        assert len(items) == 1

        alive._mark_reviewed(items)
        assert _choices(tmp_env / "choices.json")[0]["reviewed"] is True
        text2, items2 = alive._pending_discarded(3)
        assert text2 == "" and items2 == []

    def test_old_choices_are_not_shown(self, tmp_env):
        _write(
            tmp_env / "choices.json",
            {"items": [{"at": 1, "chose": "很久以前", "discarded": ["也没做"],
                        "reviewed": False, "source": "auto"}]},
        )
        text, items = alive._pending_discarded(3)
        assert text == "" and items == []


class TestTrim:
    def test_cap_keeps_unreviewed(self):
        items = [
            {"at": i, "chose": f"c{i}", "reviewed": True} for i in range(30)
        ] + [{"at": 100 + i, "chose": f"new{i}", "reviewed": False} for i in range(5)]
        # 30 条看过的 + 5 条没看过的
        got = alive._trim_choices(items, cap=30)
        assert len(got) == 30
        assert all(not x["reviewed"] for x in got[-5:])
        assert len([x for x in got if not x["reviewed"]]) == 5

    def test_short_list_untouched(self):
        items = [{"at": 1, "reviewed": False}]
        assert alive._trim_choices(items, cap=30) == items


class TestChatLine:
    def test_chat_line_lists_recent_auto_choices(self, tmp_env):
        alive._maybe_record_choice(("查无名的大招", ["整理 B 站日报"], "想知道"), alive._today())
        line = alive._choice_line_for_chat(3)
        assert "查无名的大招" in line
        assert "整理 B 站日报" in line

    def test_no_choices_no_line(self, tmp_env):
        assert alive._choice_line_for_chat(3) == ""


class TestWakeLog:
    def test_appends_one_line_per_wake(self, tmp_env, monkeypatch):
        log = tmp_env / "wake-log.jsonl"
        monkeypatch.setattr(alive, "WAKE_LOG", log)
        monkeypatch.setattr(alive, "DATA_DIR", tmp_env)
        alive._append_wake_log(
            {"at": 1, "candidates": ["a 件", "b 件"], "chose": "a 件", "produced": True}
        )
        alive._append_wake_log({"at": 2, "candidates": [], "chose": None})
        lines = log.read_text(encoding="utf-8").splitlines()
        assert len(lines) == 2
        assert json.loads(lines[0])["chose"] == "a 件"
        assert json.loads(lines[1])["candidates"] == []


def _load_review():
    import importlib.util

    path = ROOT / "scripts" / "review_choices.py"
    spec = importlib.util.spec_from_file_location("review_choices_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestReviewScript:
    def test_summarize_counts_repeats_and_pickups(self):
        import time

        review = _load_review()
        now = int(time.time() * 1000)
        day = 86400000
        choices = [
            {"at": now - 2 * day, "chose": "A 件", "discarded": ["X 件", "Y 件"]},
            {"at": now - day, "chose": "B 件", "discarded": ["X 件"], "pickedUp": now},
        ]
        wakes = [
            {"at": now - 2 * day, "candidates": ["A 件"]},
            {"at": now - day, "candidates": ["A 件", "B 件"], "discarded_shown": True},
        ]
        info = review.summarize(choices, wakes)
        assert info["choice_count"] == 2
        assert info["dropped_counts"][0] == ("X 件", 2)
        assert info["picked_up"][0]["chose"] == "B 件"
        assert len(info["short_candidates"]) == 1
        assert len(info["shown_discarded"]) == 1
        text = review.render(info)
        assert "被放掉 2 次" in text
        assert "捡回过" in text

    def test_empty_input_is_safe(self):
        review = _load_review()
        info = review.summarize([], [])
        text = review.render(info)
        assert "一条都没记" in text


class TestEvolveSide:
    def test_command_first_arg_is_chosen(self, tmp_env):
        inst = evolve.Main.__new__(evolve.Main)
        item = inst._record_choice(
            "刷视频", "陪主人聊天", "刷视频", "命令输入：第一个为选中", source="command"
        )
        assert item["chose"] == "刷视频"
        assert item["gaveUp"] == "陪主人聊天"
        assert item["discarded"] == ["陪主人聊天"]
        assert item["source"] == "command"

    def test_schema_matches_alive(self, tmp_env):
        """两个插件各写一次，字段必须一致（不然读起来会漏 key）。"""
        inst = evolve.Main.__new__(evolve.Main)
        by_evolve = inst._record_choice(
            "A", "B", "A", "why", discarded=["B"], source="command"
        )
        alive._maybe_record_choice(("C", ["D"], "why"), alive._today())
        by_alive = [x for x in _choices(tmp_env / "choices.json") if x["chose"] == "C"][0]
        assert set(by_evolve) == set(by_alive)
