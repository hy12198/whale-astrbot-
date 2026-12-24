"""M-3：`_drive_context` 把「目标 / 心愿 / 承诺」喂给决定 prompt（2026-12-14 新逻辑）。

测的是本轮新加的三源注入，不是旧套件：
  - goals：百分比换算（数值 / 字符串 / 越界 / 负数）
  - wants：只取 want/thought，done 不出现
  - promises：只取未兑现的，带 saidAt
  - 为空时返回空串（不能吐一个空标题）
  - max_items 截断

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m pytest tests/test_promises_inject.py -q
"""

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

ALIVE = Path(r"D:\whale-astrbot\plugins\astrbot_plugin_whale_alive\main.py")


def _stub_astrbot():
    """插件 import 需要 astrbot 包；这里给最小桩（与 test_whale_alive 同款）。"""
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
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


def load_alive():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("whale_alive_m3", ALIVE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


alive = load_alive()


@pytest.fixture
def files(tmp_path, monkeypatch):
    """四个数据文件全指到临时目录。"""
    paths = {
        "SELF_FILE": tmp_path / "self.json",
        "WANTS_FILE": tmp_path / "wants.json",
        "PROMISES_FILE": tmp_path / "promises.json",
        "CHOICES_FILE": tmp_path / "choices.json",
        "BILI_STATE": tmp_path / "bili-state.json",
        "BILI_EXPLORE": tmp_path / "bili-explore.json",
    }
    for name, p in paths.items():
        monkeypatch.setattr(alive, name, p)
        p.write_text("{}", encoding="utf-8")
    return paths


def put(p, obj):
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")


class TestGoals:
    def test_number_progress_becomes_percent(self, files):
        put(files["SELF_FILE"], {"goals": [{"text": "练住手", "progress": 0.5}]})
        out = alive._drive_context()
        assert "练住手（50%）" in out

    def test_progress_clamped(self, files):
        put(files["SELF_FILE"], {"goals": [
            {"text": "越界", "progress": 1.7},
            {"text": "负数", "progress": -0.2},
        ]})
        out = alive._drive_context()
        assert "越界（100%）" in out
        assert "负数（0%）" in out

    def test_string_progress_says_no_progress(self, files):
        """progress 是字符串时不算百分比——记录这个口径。"""
        put(files["SELF_FILE"], {"goals": [{"text": "读书", "progress": "0.5"}]})
        out = alive._drive_context()
        assert "读书（没进度）" in out

    def test_missing_progress(self, files):
        put(files["SELF_FILE"], {"goals": [{"text": "做饭"}]})
        assert "做饭（没进度）" in alive._drive_context()

    def test_max_items(self, files):
        put(files["SELF_FILE"], {"goals": [{"text": f"目标{i}"} for i in range(10)]})
        out = alive._drive_context(max_items=2)
        assert out.count("- 目标") == 2


class TestWants:
    def test_only_want_and_thought(self, files):
        put(files["WANTS_FILE"], {"items": [
            {"text": "想学做饭", "status": "want"},
            {"text": "想过但没做", "status": "thought"},
            {"text": "已经做完", "status": "done"},
            {"text": "放弃的", "status": "dropped"},
        ]})
        out = alive._drive_context()
        assert "想学做饭" in out
        assert "想过但没做" in out
        assert "已经做完" not in out
        assert "放弃的" not in out

    def test_empty_status_not_counted(self, files):
        put(files["WANTS_FILE"], {"items": [{"text": "没状态"}]})
        assert "没状态" not in alive._drive_context()

    def test_tool_need_is_visible_with_label(self, files):
        put(files["WANTS_FILE"], {"items": [{
            "text": "回话前停三秒",
            "status": "tool_need",
        }]})
        out = alive._drive_context()
        assert "回话前停三秒" in out
        assert "缺工具" in out

    def test_missing_text_does_not_crash(self, files):
        put(files["WANTS_FILE"], {"items": [{"status": "want"}]})
        assert isinstance(alive._drive_context(), str)


class TestPromises:
    def test_only_unfulfilled_with_said_at(self, files):
        put(files["PROMISES_FILE"], {"items": [
            {"text": "买个加湿器", "done": False, "saidAt": "2026-12-10"},
            {"text": "已经兑现", "done": True, "saidAt": "2026-12-09"},
        ]})
        out = alive._drive_context()
        assert "买个加湿器（2026-12-10）" in out
        assert "已经兑现" not in out

    def test_missing_said_at_shows_question_mark(self, files):
        put(files["PROMISES_FILE"], {"items": [{"text": "没有时间", "done": False}]})
        assert "没有时间（?）" in alive._drive_context()

    def test_done_truthy_variants(self, files):
        """done 只要真值就算兑现（1/"yes" 都算）。"""
        put(files["PROMISES_FILE"], {"items": [
            {"text": "done1", "done": 1},
            {"text": "done2", "done": "yes"},
            {"text": "open", "done": 0},
        ]})
        out = alive._drive_context()
        assert "done1" not in out
        assert "done2" not in out
        assert "open" in out


class TestEmpty:
    def test_all_empty_returns_empty_string(self, files):
        assert alive._drive_context() == ""

    def test_broken_json_treated_as_empty(self, files):
        for p in files.values():
            p.write_text("{坏掉的", encoding="utf-8")
        assert alive._drive_context() == ""

    def test_sections_joined_by_blank_line(self, files):
        put(files["SELF_FILE"], {"goals": [{"text": "目标A"}]})
        put(files["PROMISES_FILE"], {"items": [{"text": "承诺B", "done": False, "saidAt": "x"}]})
        out = alive._drive_context()
        assert "\n\n" in out
        assert out.index("目标A") < out.index("承诺B")
