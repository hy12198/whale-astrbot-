"""T-1「她的时间」验收：时间线、浅醒、自定节律、对话桥注入去重。

对应提示词 docs/参考/提示词-她的时间-时间线与自定节律-2026-12-15.md §5.1。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_alive" / "main.py"


def _stub_astrbot() -> None:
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


def _load_alive():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("alive_t1_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


alive = _load_alive()
timeline = alive.timeline
wake = alive.wake


def _ts(hh: int, mm: int, day: str = "2026-12-15") -> int:
    return int(datetime.strptime(f"{day} {hh:02d}:{mm:02d}", "%Y-%m-%d %H:%M").timestamp() * 1000)


class _Event:
    def __init__(self, mid: str = "turn-1", text: str = "在吗"):
        # C-62：主人私聊钩子会校验会话是否真的是主人私聊，测试用真实格式。
        self.unified_msg_origin = (
            "webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!"
            "wechat:private:wxid_c5jpthmgpy6222"
        )
        self.message_str = text
        self.message_obj = SimpleNamespace(message_id=mid)

    def get_sender_id(self):
        return alive.MASTER_WXID


class T1Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old = {
            "timeline_dir": timeline.TIMELINE_DIR,
            "wake_file": wake.WAKE_FILE,
            "data_dir": alive.DATA_DIR,
            "state_file": alive.STATE_FILE,
            "draft_dir": alive.DRAFT_DIR,
            "msg_db": alive.MSG_DB,
            "bili_state": alive.BILI_STATE,
            "wish_inbox": alive.WAKE_WISH_INBOX,
            "acceptance_lock": alive.ACCEPTANCE_LOCK,
        }
        self.addCleanup(self._restore)
        timeline.TIMELINE_DIR = self.root / "timeline"
        wake.WAKE_FILE = self.root / "data" / "wake.json"
        alive.DATA_DIR = self.root / "data"
        alive.STATE_FILE = alive.DATA_DIR / "state.json"
        alive.DRAFT_DIR = self.root / "drafts"
        alive.MSG_DB = self.root / "no-such.db"
        alive.BILI_STATE = self.root / "bili-state.json"
        alive.WAKE_WISH_INBOX = self.root / "wake-wishes.jsonl"
        alive.ACCEPTANCE_LOCK = self.root / "acceptance.lock"
        alive._owner_msg_seen.clear()
        alive._TIMELINE_TURN_SEEN.clear()

    def _restore(self):
        timeline.TIMELINE_DIR = self._old["timeline_dir"]
        wake.WAKE_FILE = self._old["wake_file"]
        alive.DATA_DIR = self._old["data_dir"]
        alive.STATE_FILE = self._old["state_file"]
        alive.DRAFT_DIR = self._old["draft_dir"]
        alive.MSG_DB = self._old["msg_db"]
        alive.BILI_STATE = self._old["bili_state"]
        alive.WAKE_WISH_INBOX = self._old["wish_inbox"]
        alive.ACCEPTANCE_LOCK = self._old["acceptance_lock"]
        alive._owner_msg_seen.clear()
        alive._TIMELINE_TURN_SEEN.clear()
        self._tmp.cleanup()


class LightWakeTest(T1Base):
    def _write_bili(self):
        alive.BILI_STATE.write_text(
            json.dumps(
                {
                    "rounds": [
                        {
                            "at": _ts(10, 0),
                            "videos": [
                                {"bvid": "BV1aaaaaaaa", "title": "这是一个很长很长的视频标题"},
                                {"bvid": "BV1bbbbbbbb", "title": "另一个标题"},
                            ],
                        }
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

    def test_light_wake_adds_line_every_30_minutes(self):
        """验收 1：30 分钟多一行，20 分钟不多。"""
        self._write_bili()
        t0, t20, t30 = _ts(10, 0), _ts(10, 20), _ts(10, 30)
        self.assertTrue(alive._maybe_light_wake(t0))
        self.assertEqual(len(timeline.parse_day("2026-12-15")), 1)
        self.assertFalse(alive._maybe_light_wake(t20))
        self.assertEqual(len(timeline.parse_day("2026-12-15")), 1)
        self.assertTrue(alive._maybe_light_wake(t30))
        entries = timeline.parse_day("2026-12-15")
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["kind"], "浅醒")
        self.assertIn("未读 0", entries[0]["summary"])
        # 标题只留前 12 字，不记正文
        self.assertNotIn("这是一个很长很长的视频标题", entries[0]["summary"])

    def test_light_wake_is_silent_in_sleep_window(self):
        self._write_bili()
        self.assertFalse(alive._maybe_light_wake(_ts(3, 0)))
        self.assertFalse(timeline.timeline_path("2026-12-15").exists())

    def test_light_wake_never_calls_llm(self):
        """反例自检：浅醒是程序写，0 token。"""
        self._write_bili()
        orig = alive.Main._llm
        calls = []

        async def boom(*a, **k):
            calls.append(1)
            raise AssertionError("浅醒不许调模型")

        alive.Main._llm = boom
        try:
            self.assertTrue(alive._maybe_light_wake(_ts(10, 0)))
        finally:
            alive.Main._llm = orig
        self.assertEqual(calls, [])


class TimelineCompressionTest(T1Base):
    def _fill_12(self):
        start = _ts(10, 0)
        for i in range(12):
            timeline.append_entry(start + i * 30 * 60 * 1000, "浅醒", "未读 0｜B站首页无新")

    def test_six_hours_twelve_rows_fits_300_chars_and_keeps_recent(self):
        """验收 2：6 小时 12 行 → ≤300 字，最近的时间优先。"""
        self._fill_12()
        out = timeline.compress_for_chat(now_ms=_ts(16, 0), hours=6, max_chars=300)
        self.assertLessEqual(len(out), 300)
        self.assertIn("15:30", out)
        self.assertNotIn("10:00", out)

    def test_exactly_one_hour_gap_is_marked(self):
        """时间线只记分钟：正好 1 小时的空白也要标出来（停机一小时验收）。"""
        timeline.append_entry(_ts(11, 0), "浅醒", "未读 0｜B站首页无新")
        timeline.append_entry(_ts(12, 0), "浅醒", "未读 0｜B站首页无新")
        out = timeline.compress_for_chat(now_ms=_ts(12, 30), hours=6, max_chars=300)
        self.assertIn("系统停过", out)
        self.assertIn("11:00–12:00", out)

    def test_full_day_block_keeps_early_entries(self):
        """一整天视图：早上 9 点的记录也要在，不能只给最近 6 小时。"""
        timeline.append_entry(_ts(9, 0), "浅醒", "未读 0｜B站首页无新")
        timeline.append_entry(_ts(9, 30), "浅醒", "未读 0｜B站首页无新")
        timeline.append_entry(_ts(10, 0), "浅醒", "未读 0｜B站首页无新")
        timeline.append_entry(_ts(12, 0), "深醒", "系统叫醒｜读 2 行时间线｜做了：查东西")
        timeline.append_entry(_ts(22, 0), "浅醒", "未读 1（主人 1）｜B站首页无新")
        out = timeline.compress_day_for_chat(now_ms=_ts(23, 30))
        self.assertIn("今天 2026-12-15 的完整时间线", out)
        self.assertIn("09:00、09:30、10:00 浅醒（未读 0、B站首页无新）", out)
        self.assertIn("10:00–12:00 系统停过，这段时间是空的", out)
        self.assertIn("12:00 你醒着", out)
        self.assertIn("22:00 你睁过一下眼", out)
        # C-29：自述要按时间线逐条说，记了的不能漏
        self.assertIn("按上面记的逐条说", out)
        self.assertIn("记了的不能漏", out)
        self.assertLessEqual(len(out), timeline.DAY_MAX_CHARS)
        out2 = timeline.compress_day_for_chat(
            now_ms=_ts(23, 30), since_ms=_ts(22, 0)
        )
        self.assertIn("你刚不在的 1 小时 30 分", out2)

    def test_care_entry_is_recorded_and_rendered(self):
        """C-29：主动搭话也要进时间线，她自述时才不会漏掉 20:00 的 care。"""
        timeline.append_entry(_ts(19, 58), "深醒", "系统叫醒｜读 12 行时间线")
        timeline.append_entry(_ts(20, 0), "搭话", "主动发了一条消息")
        out = timeline.compress_day_for_chat(now_ms=_ts(20, 30))
        self.assertIn("19:58 你醒着", out)
        self.assertIn("20:00 你主动找主人 · 主动发了一条消息", out)
        self.assertEqual(len(timeline.parse_day("2026-12-15")), 2)

    def test_blank_gap_is_explicit(self):
        """验收 3：11:00 到 14:00 没记录 → 明确写这段是空的。"""
        timeline.append_entry(_ts(11, 0), "浅醒", "未读 0｜B站首页无新")
        timeline.append_entry(_ts(14, 0), "浅醒", "未读 0｜B站首页无新")
        out = timeline.compress_for_chat(now_ms=_ts(14, 30), hours=6, max_chars=300)
        self.assertIn("系统停过", out)
        self.assertIn("这段时间是空的", out)
        self.assertIn("11:00–14:00", out)
        self.assertLessEqual(len(out), 300)


class WakeBoundaryTest(T1Base):
    def test_parse_relative_and_clock(self):
        now = _ts(18, 30)
        self.assertEqual(wake.parse_when("2 小时后", now), ("at", now + 2 * 3600 * 1000))
        self.assertEqual(wake.parse_when("20:30", now), ("at", _ts(20, 30)))

    def test_parse_tomorrow_and_tonight_with_clock(self):
        """她真机写的「明天 08:00」以前解析不了，必须认。"""
        now = _ts(23, 0)
        tomorrow8 = _ts(8, 0, "2026-12-16")
        self.assertEqual(wake.parse_when("明天 08:00", now), ("at", tomorrow8))
        self.assertEqual(wake.parse_when("明早 8:00", now), ("at", tomorrow8))
        self.assertEqual(
            wake.parse_when("今晚 8:30", _ts(19, 0)), ("at", _ts(20, 30))
        )

    def test_ten_minutes_is_clamped_to_thirty_with_notice(self):
        """验收 4：10 分钟后 → 截断为 30 分钟并返回提示。"""
        now = _ts(18, 30)
        res = wake.set_wake("10 分钟后", "试试", now_ms=now)
        self.assertTrue(res["ok"])
        self.assertEqual(res["at"], now + 30 * 60 * 1000)
        self.assertIn("最早只能 30 分钟", res["note"])

    def test_week_is_clamped_to_twelve_hours(self):
        """验收 5：一周后 → 截断 12 小时。"""
        now = _ts(18, 30)
        res = wake.set_wake("一周后", "太久以后", now_ms=now)
        self.assertTrue(res["ok"])
        self.assertEqual(res["at"], now + 12 * 3600 * 1000)
        self.assertIn("最长只能 12 小时", res["note"])

    def test_setting_another_alarm_does_not_replace_earlier_one(self):
        """闹钟排队：后定的不能冲掉已经定好的（22:16 不能被顺手定的明天冲掉）。"""
        now = _ts(9, 0)
        wake.set_wake("2 小时后", "先定的", now_ms=now)
        wake.set_wake("3 小时后", "后定的", now_ms=now + 60_000)
        data = wake.load()
        self.assertEqual(data["at"], now + 2 * 3600 * 1000)
        self.assertEqual(len(data["pending"]), 2)
        info = wake.consume_alarm(now_ms=now + 2 * 3600 * 1000)
        self.assertEqual(info["at"], now + 2 * 3600 * 1000)
        self.assertEqual(wake.load()["at"], now + 60_000 + 3 * 3600 * 1000)

    def test_restore_alarm_puts_consumed_item_back(self):
        """C-56：深醒在真正开始前取了闹钟却失败/被取消时，要能写回 pending。"""
        now = _ts(9, 0)
        wake.set_wake("2 小时后", "别丢我", now_ms=now)
        info = wake.consume_alarm(now_ms=now + 2 * 3600 * 1000)
        self.assertEqual(info["madeAt"], now)
        self.assertEqual(wake.load().get("pending"), [])
        self.assertTrue(wake.restore_alarm(info))
        data = wake.load()
        self.assertEqual(len(data["pending"]), 1)
        self.assertEqual(data["pending"][0]["at"], info["at"])
        self.assertEqual(data["at"], info["at"])

    def test_seventh_alarm_today_is_rejected(self):
        """2026-12-18 主人定：自定醒上限 6 次，第 7 次被拒。"""
        now = _ts(9, 0)
        for i in range(6):
            res = wake.set_wake("2 小时后", f"第 {i + 1} 次", now_ms=now + i * 1000)
            self.assertTrue(res["ok"], res.get("note"))
        at_before = wake.load()["at"]
        res = wake.set_wake("1 小时后", "第七次", now_ms=now + 7000)
        self.assertFalse(res["ok"])
        self.assertIn("最多加 6 次", res["note"])
        self.assertEqual(wake.load()["at"], at_before)

    def test_rest_silences_system_and_fallback(self):
        """2026-12-18 主人定：说「不想醒」后彻底静默（无 9 点保底/兜底/系统节奏）。"""
        rest_at = _ts(8, 0)
        res = wake.set_wake("不想醒", "今天想歇着", now_ms=rest_at)
        self.assertTrue(res["ok"])
        data = wake.load()
        self.assertTrue(data["rest"])
        self.assertEqual(data["at"], 0)
        self.assertIn("系统不会再自动叫醒", res["note"])

        self.assertEqual(alive._pick_wake_trigger(_ts(8, 30), {}, data), "")
        self.assertEqual(alive._pick_wake_trigger(_ts(10, 0), {}, data), "")
        # 12 小时兜底也不触发
        st = {"lastLiveAt": _ts(2, 0), "deepWakes": {"2026-12-15": 1}}
        self.assertEqual(alive._pick_wake_trigger(_ts(16, 0), st, data), "")

    def test_rest_keeps_queued_own_alarm(self):
        """先定了自己的闹钟再说「不想醒」：闹钟不能被清掉，到点仍会叫醒。"""
        now = _ts(8, 0)
        wake.set_wake("2 小时后", "自己定的", now_ms=now)
        before = wake.load()
        self.assertEqual(len(before["pending"]), 1)
        res = wake.set_wake("不想醒", "今天想歇着", now_ms=now + 60_000)
        self.assertTrue(res["ok"])
        data = wake.load()
        self.assertTrue(data["rest"])
        self.assertEqual(data["at"], before["at"])
        self.assertEqual(
            [p["at"] for p in data["pending"]], [p["at"] for p in before["pending"]]
        )
        st = {"lastLiveAt": _ts(7, 30), "deepWakes": {"2026-12-15": 1}}
        self.assertEqual(alive._pick_wake_trigger(data["at"], st, data), "alarm")

    def test_rest_still_allows_her_own_alarm(self):
        """rest 只管系统；她自己定的闹钟仍会叫醒。"""
        data = wake.load()
        data.update({"rest": True, "at": _ts(10, 0), "pending": [{"at": _ts(10, 0), "why": "自己定的"}]})
        wake.save(data)
        st = {"lastLiveAt": _ts(8, 0), "deepWakes": {"2026-12-15": 1}}
        self.assertEqual(
            alive._pick_wake_trigger(_ts(10, 0), st, wake.load()), "alarm"
        )

    def test_every_deep_wake_has_thirty_minute_min_gap(self):
        """两次深醒之间至少 30 分钟（自己的闹钟也受这个间隔约束）。"""
        data = {"at": _ts(9, 20), "why": "想醒"}
        st = {"lastLiveAt": _ts(8, 55), "deepWakes": {"2026-12-15": 1}}
        self.assertEqual(alive._pick_wake_trigger(_ts(9, 20), st, data), "")
        st2 = {"lastLiveAt": _ts(8, 50), "deepWakes": {"2026-12-15": 1}}
        self.assertEqual(alive._pick_wake_trigger(_ts(9, 20), st2, data), "alarm")

    def test_rest_does_not_get_extra_twelve_hour_fallback(self):
        """说了不想醒，12 小时兜底也不能再多叫一次。"""
        data = wake.load()
        data["rest"] = True
        wake.save(data)
        st = {"lastLiveAt": _ts(2, 0), "deepWakes": {"2026-12-15": 1}}
        self.assertEqual(alive._pick_wake_trigger(_ts(16, 0), st, data), "")


class WakeSchedulerTest(T1Base):
    def test_own_alarm_beats_system_quota(self):
        """闹钟到点不能走旧逻辑：系统额度用完，她自己的闹钟仍要醒。"""
        now = _ts(15, 5)
        st = {
            "lives": {"2026-12-15": 3},
            "lastLiveAt": _ts(14, 0),
            "deepWakes": {"2026-12-15": 3},
        }
        wd = {"at": _ts(15, 0), "why": "想看看那个视频讲完没有"}
        self.assertEqual(alive._pick_wake_trigger(now, st, wd), "alarm")

    def test_total_deep_wakes_capped_at_seven(self):
        """2026-12-18 主人定：总深醒上限 7。"""
        now = _ts(15, 5)
        st = {
            "lastLiveAt": _ts(14, 0),
            "deepWakes": {"2026-12-15": 7},
        }
        wd = {"at": _ts(15, 0), "why": "x"}
        self.assertEqual(alive._pick_wake_trigger(now, st, wd), "")
        st["deepWakes"]["2026-12-15"] = 6
        self.assertEqual(alive._pick_wake_trigger(now, st, wd), "alarm")

    def test_twelve_hour_fallback(self):
        now = _ts(15, 0)
        st = {"lastLiveAt": _ts(2, 0), "deepWakes": {"2026-12-15": 1}}
        self.assertEqual(alive._pick_wake_trigger(now, st, {}), "fallback")

    def test_system_rhythm(self):
        now = _ts(15, 10)
        st = {"lastLiveAt": _ts(12, 0), "deepWakes": {"2026-12-15": 1}, "lives": {}}
        self.assertEqual(alive._pick_wake_trigger(now, st, {}), "system")


    def test_loop_sleep_aligns_to_pending_alarm(self):
        """到点精度：有闹钟时睡到闹钟点，不再固定睡满 300s。"""
        now = _ts(22, 31)
        self.assertEqual(alive._sleep_seconds(now, _ts(23, 0)), 300)
        self.assertEqual(alive._sleep_seconds(_ts(22, 56), _ts(23, 0)), 240)
        self.assertEqual(alive._sleep_seconds(_ts(23, 1), _ts(23, 0)), 60)
        self.assertEqual(alive._sleep_seconds(now, 0), 300)


class RhythmTest(T1Base):
    """C-14：作息交给她（set_rhythm）＋弹性扩展；硬边界仍由代码守住。"""

    def test_defaults_match_current_constants(self):
        r = wake.rhythm_of({})
        self.assertEqual((r["activeFrom"], r["activeTo"]), ("09:00", "22:30"))
        self.assertEqual(r["gapHours"], 3.0)
        self.assertEqual(r["maxPerDay"], 3)
        self.assertEqual(r["fallbackHours"], 12.0)
        self.assertEqual(wake.today_extra({}, "2026-12-15"), 0)
        self.assertEqual(alive.MAX_DEEP_WAKES_PER_DAY, wake.HARD_TOTAL_DEEP_WAKES)
        self.assertIn("09:00–22:30", wake.rhythm_summary({}, now_ms=_ts(10, 0)))

    def test_out_of_range_values_are_clamped_and_reported(self):
        res = wake.set_rhythm(
            active_from="05:00",
            active_to="23:50",
            gap_hours="0.2",
            max_per_day="99",
            fallback_hours="100",
            extra_today="9",
            why="调一下",
            now_ms=_ts(18, 0),
        )
        self.assertTrue(res["ok"], res.get("note"))
        r = wake.load()["rhythm"]
        self.assertEqual((r["activeFrom"], r["activeTo"]), ("07:00", "23:30"))
        self.assertEqual(r["gapHours"], 1.0)
        self.assertEqual(r["maxPerDay"], 6)
        self.assertEqual(r["fallbackHours"], 24.0)
        self.assertEqual(r["today"]["extra"], 3)
        self.assertIn("07:00", res["note"])
        self.assertIn("23:30", res["note"])
        self.assertEqual(wake.load()["items"][-1]["kind"], "rhythm")

    def test_active_from_not_before_active_to(self):
        res = wake.set_rhythm(active_from="22:30", active_to="22:30", now_ms=_ts(18, 0))
        self.assertFalse(res["ok"])
        self.assertIn("早于", res["note"])
        self.assertNotIn("rhythm", wake.load())

    def test_short_window_is_expanded_to_six_hours(self):
        res = wake.set_rhythm(active_from="09:00", active_to="10:00", now_ms=_ts(18, 0))
        self.assertTrue(res["ok"], res.get("note"))
        r = wake.load()["rhythm"]
        self.assertEqual((r["activeFrom"], r["activeTo"]), ("09:00", "15:00"))
        self.assertIn("至少 6 小时", res["note"])

    def test_rhythm_tool_changes_only_given_fields(self):
        wake.set_rhythm(max_per_day="5", why="只改次数", now_ms=_ts(10, 0))
        r = wake.rhythm_of(wake.load())
        self.assertEqual(r["maxPerDay"], 5)
        self.assertEqual((r["activeFrom"], r["activeTo"]), ("09:00", "22:30"))
        self.assertEqual(r["gapHours"], 3.0)
        self.assertEqual(r["fallbackHours"], 12.0)
        res = wake.set_rhythm(why="空的", now_ms=_ts(10, 1))
        self.assertFalse(res["ok"])
        self.assertIn("没说改什么", res["note"])

    def test_scheduler_reads_new_rhythm(self):
        now = _ts(6, 0)
        st = {"lastLiveAt": _ts(6, 0), "deepWakes": {"2026-12-15": 1}, "lives": {}}
        self.assertEqual(alive._pick_wake_trigger(_ts(8, 0), st, {}), "")
        wake.set_rhythm(
            active_from="07:00",
            active_to="23:30",
            gap_hours="1",
            max_per_day="4",
            fallback_hours="18",
            why="改改",
            now_ms=now,
        )
        wd = wake.load()
        self.assertEqual(alive._pick_wake_trigger(_ts(8, 0), st, wd), "system")
        st2 = dict(st, lastLiveAt=_ts(7, 30))
        self.assertEqual(alive._pick_wake_trigger(_ts(8, 0), st2, wd), "")
        st3 = {
            "lastLiveAt": _ts(7, 30),
            "deepWakes": {"2026-12-15": 1},
            "lives": {"2026-12-15": 4},
        }
        self.assertEqual(alive._pick_wake_trigger(_ts(9, 30), st3, wd), "")
        st4 = {
            "lastLiveAt": _ts(20, 0, "2026-12-14"),
            "deepWakes": {"2026-12-15": 1},
            "lives": {"2026-12-15": 4},
        }
        self.assertEqual(alive._pick_wake_trigger(_ts(15, 0), st4, wd), "fallback")
        wake.set_rhythm(fallback_hours="24", now_ms=now + 1000)
        self.assertEqual(alive._pick_wake_trigger(_ts(15, 0), st4, wake.load()), "")

    def test_extra_today_only_affects_today_and_can_be_cancelled(self):
        now = _ts(10, 0)
        wake.set_rhythm(
            max_per_day="2", extra_today="1", why="今天想多醒一次", now_ms=now
        )
        data = wake.load()
        self.assertEqual(wake.today_extra(data, "2026-12-15"), 1)
        self.assertEqual(wake.today_extra(data, "2026-12-16"), 0)
        st = {
            "lastLiveAt": _ts(6, 0),
            "deepWakes": {"2026-12-15": 1},
            "lives": {"2026-12-15": 2},
        }
        self.assertEqual(alive._pick_wake_trigger(_ts(10, 5), st, data), "system")
        st["lives"]["2026-12-15"] = 3
        self.assertEqual(alive._pick_wake_trigger(_ts(10, 5), st, data), "")
        st_next = {
            "lastLiveAt": _ts(6, 0, "2026-12-16"),
            "deepWakes": {"2026-12-16": 1},
            "lives": {"2026-12-16": 2},
        }
        self.assertEqual(
            alive._pick_wake_trigger(_ts(10, 5, "2026-12-16"), st_next, data), ""
        )
        st_next["lives"]["2026-12-16"] = 1
        self.assertEqual(
            alive._pick_wake_trigger(_ts(10, 5, "2026-12-16"), st_next, data),
            "system",
        )
        wake.set_rhythm(extra_today="0", now_ms=now + 1000)
        self.assertEqual(wake.today_extra(wake.load(), "2026-12-15"), 0)

    def test_hard_boundaries_survive_rhythm_changes(self):
        wake.set_rhythm(
            active_from="07:00",
            active_to="23:30",
            gap_hours="1",
            max_per_day="6",
            fallback_hours="24",
            why="全放宽",
            now_ms=_ts(6, 0),
        )
        wd = wake.load()
        st = {"lastLiveAt": _ts(14, 0), "deepWakes": {"2026-12-15": 7}, "lives": {}}
        self.assertEqual(alive._pick_wake_trigger(_ts(15, 0), st, wd), "")
        st2 = {
            "lastLiveAt": _ts(14, 45),
            "deepWakes": {"2026-12-15": 1},
            "lives": {},
        }
        self.assertEqual(alive._pick_wake_trigger(_ts(15, 0), st2, wd), "")
        wd2 = dict(wd, at=_ts(15, 0))
        self.assertEqual(alive._pick_wake_trigger(_ts(15, 0), st2, wd2), "")

    def test_changing_rhythm_does_not_clear_rest(self):
        wake.set_wake("不想醒", "歇着", now_ms=_ts(8, 0))
        res = wake.set_rhythm(
            active_from="07:00", gap_hours="2", why="改作息", now_ms=_ts(8, 10)
        )
        self.assertTrue(res["ok"])
        data = wake.load()
        self.assertTrue(data["rest"])
        self.assertEqual(
            alive._pick_wake_trigger(
                _ts(10, 0), {"deepWakes": {"2026-12-15": 1}}, data
            ),
            "",
        )
        wake.set_wake("2 小时后", "先定", now_ms=_ts(9, 0))
        before = wake.load()["at"]
        wake.set_rhythm(max_per_day="5", why="再改", now_ms=_ts(9, 5))
        self.assertEqual(wake.load()["at"], before)

    def test_deep_wake_and_chat_prompts_show_current_rhythm(self):
        now = int(datetime.now().timestamp() * 1000)
        wake.set_rhythm(
            active_from="07:00",
            active_to="23:30",
            gap_hours="2",
            max_per_day="4",
            fallback_hours="18",
            extra_today="1",
            why="晚上多醒几次",
            now_ms=now,
        )
        prompts: list[str] = []

        async def fake_llm(prompt: str) -> str:
            prompts.append(prompt)
            if len(prompts) == 1:
                return "发呆一会儿"
            return "今天就这样。"

        main = alive.Main(None)
        main._llm = fake_llm
        with patch.object(alive, "_build_candidates", return_value=[]), patch.object(
            alive, "_drive_context", return_value=""
        ), patch.object(alive, "_pending_discarded", return_value=("", [])):
            asyncio.run(main._live_inner())
        self.assertIn("你现在的作息", prompts[0])
        self.assertIn("07:00–23:30", prompts[0])
        self.assertIn("每天系统叫醒最多 4 次", prompts[0])
        self.assertIn("今天额外多给 1 次", prompts[0])
        self.assertIn("晚上多醒几次", prompts[0])

        req = SimpleNamespace(prompt="在吗", system_prompt="")
        asyncio.run(alive.Main(None).on_llm_request(_Event("turn-rhythm"), req))
        self.assertIn("【你现在的作息】", req.system_prompt)
        self.assertIn("每天系统叫醒最多 4 次", req.system_prompt)


class ChatInjectionTest(T1Base):
    def _run_once(self, event, text="在吗"):
        req = SimpleNamespace(prompt=text, system_prompt="")
        main = alive.Main(None)
        asyncio.run(main.on_llm_request(event, req))
        return req

    def test_timeline_injected_once_per_turn_despite_three_tool_rounds(self):
        """验收 7：一次请求 3 轮工具 → 时间线只注入一次。"""
        now = int(datetime.now().timestamp() * 1000)
        timeline.append_entry(now, "浅醒", "未读 0｜B站首页无新")
        event = _Event("turn-abc", "在吗")
        first = self._run_once(event)
        second = self._run_once(event)
        third = self._run_once(event)
        # 全天块和最近 6 小时同一回合只注一次；有全天块时不再叠加最近 6 小时块
        self.assertEqual(first.system_prompt.count("的完整时间线"), 1)
        self.assertEqual(second.system_prompt.count("的完整时间线"), 0)
        self.assertEqual(third.system_prompt.count("的完整时间线"), 0)
        self.assertNotIn("【你刚不在的", first.system_prompt)
        # 没有今天记录时才走最近 6 小时回退（这里不走到）
        self.assertEqual(first.system_prompt.count("你刚不在的"), 0)

    def test_master_message_is_not_blocked_by_twelve_hour_sleep(self):
        """验收 6：设了 12 小时睡眠，主人来消息仍正常回复（钩子照常注入/记录）。"""
        now = int(datetime.now().timestamp() * 1000)
        wake.set_wake("一周后", "睡久点", now_ms=now)
        event = _Event("turn-master", "在吗")
        req = self._run_once(event)
        self.assertIn("【你刚不在的", req.system_prompt)
        draft = (alive.DRAFT_DIR / f"{alive._today()}.md").read_text(encoding="utf-8")
        self.assertIn("主人：在吗", draft)
        self.assertGreater(wake.load()["at"], now)


class DeepWakePromptTest(T1Base):
    """深醒时：告诉她被谁叫醒、给她看时间线，并能从草稿里顺手定下一次。"""

    def test_alarm_prompt_and_wish_are_applied(self):
        now = int(datetime.now().timestamp() * 1000)
        timeline.append_entry(now, "浅醒", "未读 0｜B站首页无新")
        prompts: list[str] = []

        async def fake_llm(prompt: str) -> str:
            prompts.append(prompt)
            if len(prompts) == 1:
                return "发呆一会儿"
            return "今天就这样。\n我想 20:30 再醒"

        main = alive.Main(None)
        main._llm = fake_llm
        with patch.object(alive, "_build_candidates", return_value=[]), patch.object(
            alive, "_drive_context", return_value=""
        ), patch.object(alive, "_pending_discarded", return_value=("", [])):
            produced, task = asyncio.run(
                main._live_inner(
                    trigger="alarm",
                    wake_info={"at": _ts(20, 0), "why": "看看那个视频"},
                )
            )
        self.assertEqual(task, "发呆一会儿")
        self.assertIn("你给自己定的 20:00 到了", prompts[0])
        self.assertIn("看看那个视频", prompts[0])
        self.assertIn("你不在的这段时间", prompts[0])
        self.assertIn("我想 <时间> 再醒", prompts[1])
        self.assertGreaterEqual(main._timeline_rows_read, 1)
        data = wake.load()
        self.assertGreater(data["at"], 0)
        self.assertIn("深醒时顺手定的", data["why"])
        draft = (alive.DRAFT_DIR / f"{alive._today()}.md").read_text(encoding="utf-8")
        self.assertNotIn("我想 20:30 再醒", draft)
        self.assertFalse(produced)

    def test_free_tool_loop_is_used_and_no_forced_choice(self):
        """C-18：深醒自由行动走工具循环，候选不再强制三选一。"""
        prompts: list[str] = []

        async def fake_llm(prompt: str) -> str:
            prompts.append(prompt)
            if len(prompts) == 1:
                return "查一下今天的新闻"
            return "写完了。\n我想 21:00 再醒"

        calls: list[str] = []

        async def fake_loop(task: str, trigger: str = ""):
            calls.append(task)
            return (
                True,
                "查到了：今天没有大事。",
                [{"name": "web_search", "args": "{}", "result": "no news"}],
            )

        main = alive.Main(None)
        main._llm = fake_llm
        main._run_free_tool_loop = fake_loop
        with patch.object(alive, "_build_candidates", return_value=[]), patch.object(
            alive, "_drive_context", return_value=""
        ), patch.object(alive, "_pending_discarded", return_value=("", [])):
            produced, task = asyncio.run(main._live_inner())
        self.assertEqual(task, "查一下今天的新闻")
        self.assertEqual(calls, ["查一下今天的新闻"])
        self.assertTrue(produced)  # 有真实工具调用
        self.assertIn("想做什么自己决定", prompts[0])
        self.assertNotIn("只能做一件", prompts[0])
        self.assertIn("查到了：今天没有大事", prompts[1])
        self.assertEqual(main._live_tool_calls[0]["name"], "web_search")


class PromptGuidanceTest(T1Base):
    """§3⑤：写日记的 prompt 末尾要有“顺手定闹钟”的入口。"""

    def test_diary_prompt_offers_wake_entry(self):
        _stub_astrbot()
        spec = importlib.util.spec_from_file_location(
            "diary_t1_under_test",
            ROOT / "plugins" / "astrbot_plugin_whale_diary" / "main.py",
        )
        diary = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(diary)
        prompt = diary._diary_prompt(
            "2026-12-15",
            "今天的事",
            "",
            "",
            "18:47 浅醒｜未读 0｜B站首页无新",
        )
        self.assertIn("我想 <时间> 再醒", prompt)
        self.assertIn("不想定就不定", prompt)
        self.assertIn("程序记的当天时间线", prompt)
        self.assertIn("不要复述", prompt)

    def test_diary_wish_helper_writes_inbox_and_removes_line(self):
        _stub_astrbot()
        spec = importlib.util.spec_from_file_location(
            "diary_t1_under_test2",
            ROOT / "plugins" / "astrbot_plugin_whale_diary" / "main.py",
        )
        diary = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(diary)
        diary.WAKE_WISH_INBOX = self.root / "diary-wishes.jsonl"
        out = diary._note_wake_wish("今天就这样。\n我想 2 小时后醒", "日记")
        self.assertNotIn("我想 2 小时后醒", out)
        self.assertIn("今天就这样。", out)
        line = diary.WAKE_WISH_INBOX.read_text(encoding="utf-8").strip()
        self.assertEqual(json.loads(line)["when"], "2 小时后")


class WishTest(T1Base):
    def test_extract_and_strip_wish_line(self):
        text = "今天就这样。\n我想 20:30 再醒\n下次接着看。"
        self.assertEqual(wake.extract_wish(text), "20:30")
        self.assertEqual(
            wake.extract_wish("我想 明天 08:00 再醒"), "明天 08:00"
        )
        stripped = wake.strip_wish_line(text)
        self.assertNotIn("我想 20:30 再醒", stripped)
        self.assertIn("今天就这样。", stripped)

    def test_wish_inbox_is_consumed_into_wake_json(self):
        now = _ts(18, 30)
        alive.WAKE_WISH_INBOX.write_text(
            json.dumps(
                {"when": "2 小时后", "text": "2 小时后", "source": "日记"},
                ensure_ascii=False,
            )
            + "\n",
            encoding="utf-8",
        )
        res = alive._consume_wake_wishes(now_ms=now)
        self.assertEqual(len(res), 1)
        self.assertTrue(res[0]["ok"])
        self.assertEqual(wake.load()["at"], now + 2 * 3600 * 1000)
        self.assertEqual(alive.WAKE_WISH_INBOX.read_text(encoding="utf-8"), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)
