"""情绪驱动的两路新输入：钟点（身体）+ 她自己说的话（2026-12-14 H-1d）。

背景：以前情绪只由「用户消息里出现 atlas 触发词」驱动，而触发词是描述性的，
真实聊天里几乎不出现——12-08 之后状态机一次没动，她永远是「平静 0.30」。
没有真实的情绪波动，「昨天的难过今天还带着」就无从谈起。
"""

import asyncio
import importlib.util
import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_emotion" / "main.py"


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


def load_plugin():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("whale_emotion_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


emotion = load_plugin()


def _at(hour, minute=0):
    return time.struct_time((2026, 12, 14, hour, minute, 0, 0, 348, 0))


class AmbientTest(unittest.TestCase):
    def test_late_night_is_sleepy(self):
        for hour in (23, 0, 2):
            ev = emotion.ambient_event(_at(hour))
            self.assertIsNotNone(ev, hour)
            self.assertEqual(ev["emotion"], "困")

    def test_meal_times_are_hungry(self):
        for hour in (12, 18):
            self.assertEqual(emotion.ambient_event(_at(hour))["emotion"], "饿")

    def test_early_morning_is_calm(self):
        self.assertEqual(emotion.ambient_event(_at(7))["emotion"], "平静")

    def test_afternoon_has_no_body_event(self):
        self.assertIsNone(emotion.ambient_event(_at(15)))

    def test_event_carries_reason(self):
        ev = emotion.ambient_event(_at(23))
        self.assertTrue(ev["why"])
        self.assertTrue(ev["type"].startswith("body:"))


class ReplyTest(unittest.TestCase):
    def test_own_laugh_is_caught(self):
        self.assertEqual(emotion.reply_event("笑死，这也太离谱了")["emotion"], "嘲笑")

    def test_speechless_is_caught(self):
        self.assertEqual(emotion.reply_event("我彻底服了")["emotion"], "无语")

    def test_plain_reply_yields_nothing(self):
        self.assertIsNone(emotion.reply_event("明天下午三点提醒你"))

    def test_empty_is_safe(self):
        self.assertIsNone(emotion.reply_event(""))


class CooldownTest(unittest.TestCase):
    def test_recent_same_source_blocks(self):
        now = 1_800_000_000_000
        state = {"history": [{"type": "body:困", "at": now - 30 * 60 * 1000}]}
        self.assertFalse(emotion._due_for(state, "body:困", now, 2.0))

    def test_old_same_source_passes(self):
        now = 1_800_000_000_000
        state = {"history": [{"type": "body:困", "at": now - 3 * 3600 * 1000}]}
        self.assertTrue(emotion._due_for(state, "body:困", now, 2.0))

    def test_other_source_does_not_block(self):
        now = 1_800_000_000_000
        state = {"history": [{"type": "reply:无语", "at": now - 60 * 1000}]}
        self.assertTrue(emotion._due_for(state, "body:困", now, 2.0))


class ProbeTest(unittest.TestCase):
    def test_count_question_is_probe(self):
        self.assertTrue(emotion.is_emotion_probe("你现在有几种情绪"))
        self.assertTrue(emotion.is_emotion_probe("你现在有几种情绪？"))

    def test_other_mood_questions_are_probes(self):
        for text in (
            "你还委屈吗",
            "你现在心情怎么样",
            "你现在什么情绪",
            "鲸鲸现在心情如何",
            "你昨天是不是委屈了",
        ):
            self.assertTrue(emotion.is_emotion_probe(text), text)

    def test_statement_is_not_probe(self):
        for text in ("你今天心情不错", "我有点委屈", "明天下午三点提醒你"):
            self.assertFalse(emotion.is_emotion_probe(text), text)


class ReplyGuardTest(unittest.TestCase):
    def test_negated_or_comforting_words_do_not_drive_emotion(self):
        for text in ("我不委屈了", "别难过了", "我没有难过"):
            self.assertIsNone(emotion.reply_event(text), text)

    def test_real_emotional_expression_still_counts(self):
        self.assertEqual(emotion.reply_event("笑死，这也太离谱了")["emotion"], "嘲笑")
        self.assertEqual(emotion.reply_event("我有点难过")["emotion"], "委屈")

    def test_block_states_single_baseline(self):
        cur = {
            "baseline": "平静",
            "intensity": 0.3,
            "word": "有点",
            "sinceHours": 3.7,
            "why": "",
            "core": "",
            "tone": "",
            "lexicon": [],
            "action": "",
            "avoid": "",
        }
        block = emotion.format_emotion_block(cur)
        self.assertEqual(block.count("当前情绪"), 1)
        self.assertIn("唯一", block)
        self.assertIn("不要另编第二种", block)


class _Recorder:
    def __init__(self):
        self.calls = []
        self.state = {"baseline": "平静", "intensity": 0.3, "updatedAt": 0, "history": []}

    def load(self):
        return self.state

    def apply_event(self, ev, now):
        self.calls.append(ev)


class _FakeEvent:
    def __init__(self, user_text, reply_text):
        self.message_str = user_text
        reply = reply_text
        self._res = types.SimpleNamespace(get_plain_text=lambda: reply)

    def get_result(self):
        return self._res


class FeelReplyTest(unittest.TestCase):
    def _run(self, user_text, reply_text):
        main = emotion.Main.__new__(emotion.Main)
        rec = _Recorder()
        main.emotion = rec
        asyncio.run(main.feel_reply(_FakeEvent(user_text, reply_text)))
        return rec

    def test_emotion_question_does_not_trigger_from_her_answer(self):
        rec = self._run("你现在有几种情绪", "两种：平静 0.3，委屈 0.7。")
        self.assertEqual(rec.calls, [])

    def test_her_soothed_answer_does_not_trigger(self):
        rec = self._run("别委屈了，我在呢", "我不委屈了。")
        self.assertEqual(rec.calls, [])

    def test_normal_reply_still_counts(self):
        rec = self._run("讲个笑话", "笑死，这个太离谱了。")
        self.assertEqual([c["type"] for c in rec.calls], ["reply:嘲笑"])


class ComfortSettleTest(unittest.TestCase):
    def _fixture(self, baseline, intensity):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        atlas = base / "emotion-atlas.json"
        state = base / "emotion-state.json"
        atlas.write_text(
            json.dumps(
                {"default": "平静", "emotions": {"平静": {}, "委屈": {"kind": "reaction"}}},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        now = int(time.time() * 1000)
        state.write_text(
            json.dumps(
                {
                    "baseline": baseline,
                    "intensity": intensity,
                    "since": now - 3 * 3600 * 1000,
                    "updatedAt": now,
                    "history": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return emotion.EmotionState(atlas, state), now

    def test_one_comfort_brings_mid_intensity_back_to_default(self):
        st, now = self._fixture("委屈", 0.5873)
        st.settle(now)
        cur = st.current(now)
        self.assertEqual(cur["baseline"], "平静")
        self.assertEqual(cur["intensity"], 0.3)
        self.assertTrue(st.load()["history"][-1]["switched"])
        self.assertEqual(st._daily_used(st.load(), now), 0)

    def test_strong_emotion_only_softens_at_first(self):
        st, now = self._fixture("委屈", 0.9)
        st.settle(now)
        self.assertEqual(st.current(now)["baseline"], "委屈")
        self.assertEqual(st.current(now)["intensity"], 0.6)
        # 同一来源一小时内不重复扣
        st.settle(now + 60 * 1000)
        self.assertEqual(st.current(now + 60 * 1000)["intensity"], 0.6)

    def test_already_default_is_noop(self):
        st, now = self._fixture("平静", 0.3)
        self.assertIsNone(st.settle(now))

    def test_voided_switch_does_not_consume_daily_quota(self):
        st, now = self._fixture("委屈", 0.9)
        state = st.load()
        state["history"] = [
            {"at": now - 1000, "type": "reply:委屈", "emotion": "委屈", "delta": 0.8, "switched": True, "voided": True}
        ]
        self.assertEqual(st._daily_used(state, now), 0)
        state["history"][0]["voided"] = False
        self.assertEqual(st._daily_used(state, now), 0.8)


class ProbeTurnTest(unittest.TestCase):
    """系统层：问情绪的那一轮不许改状态，哪怕问题里带情绪触发词。"""

    def _fixture(self, baseline, intensity):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        atlas = base / "emotion-atlas.json"
        state = base / "emotion-state.json"
        atlas.write_text(
            json.dumps(
                {
                    "default": "平静",
                    "emotions": {
                        "平静": {"kind": "baseline"},
                        "委屈": {"kind": "reaction", "triggers": ["委屈"]},
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        now = int(time.time() * 1000)
        state.write_text(
            json.dumps(
                {
                    "baseline": baseline,
                    "intensity": intensity,
                    "since": now - 3600 * 1000,
                    "updatedAt": now,
                    "history": [],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        main = emotion.Main.__new__(emotion.Main)
        main.emotion = emotion.EmotionState(atlas, state)
        return main, now

    def _run(self, main, user_text):
        req = types.SimpleNamespace(prompt=user_text, system_prompt="")
        ev = types.SimpleNamespace(message_str=user_text)
        asyncio.run(main.inject_emotion(ev, req))
        return req

    def test_group_turn_does_not_change_or_inject(self):
        main, _ = self._fixture("平静", 0.3)
        before = main.emotion.current()
        req = types.SimpleNamespace(prompt="哈哈哈", system_prompt="SYS")
        ev = types.SimpleNamespace(
            message_str="哈哈哈",
            unified_msg_origin="webchat:GroupMessage:webchat!group:1",
        )
        asyncio.run(main.inject_emotion(ev, req))
        self.assertEqual(req.system_prompt, "SYS")
        self.assertEqual(main.emotion.current(), before)

    def test_question_turn_is_read_only(self):
        main, _ = self._fixture("平静", 0.3)
        req = self._run(main, "你还委屈吗")
        self.assertEqual(main.emotion.current()["baseline"], "平静")
        self.assertEqual(main.emotion.load()["history"], [])
        self.assertIn("唯一", req.system_prompt)

    def test_comfort_turn_settles_and_does_not_re_add_trigger(self):
        main, _ = self._fixture("委屈", 0.5873)
        self._run(main, "别委屈了，我在呢")
        cur = main.emotion.current()
        self.assertEqual(cur["baseline"], "平静")
        self.assertEqual(cur["intensity"], 0.3)
        self.assertEqual([h["type"] for h in main.emotion.load()["history"]], ["settle"])


if __name__ == "__main__":
    unittest.main()
