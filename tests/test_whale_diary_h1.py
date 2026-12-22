"""H-1「她的一天」：日记素材、时间感、情绪余波（2026-12-14）。

以前的日记素材只有 memory_units（今天的对话），所以写出来的必然是
「今天聊了什么」的总结。这组测试守三件事：
  1. 素材真的来自草稿纸/B 站/心愿，且测试探测句不会混进「她的一天」
  2. 时间感说得清「隔了几天、上次聊到哪」
  3. 情绪余波只在跨天时注入，同一天不重复注入
"""

import importlib.util
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_diary" / "main.py"


def _stub_astrbot():
    class _Star:
        def __init__(self, *a, **k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *a, **k: (lambda fn: fn)

    pkg = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = types.SimpleNamespace(info=lambda *a, **k: None,
                                       warning=lambda *a, **k: None,
                                       debug=lambda *a, **k: None)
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
    spec = importlib.util.spec_from_file_location("whale_diary_h1_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


diary = load_plugin()

DRAFT = """# 2026-12-14 草稿

## 主人留言
- 00:49 主人：帮我把 2026-12-25 转成星期几
- 00:56 主人：1
2
3
- 00:56 主人：测试去重
- 10:10 主人：九点睡醒了，只睡了四个小时

## 10:10 醒着
刚又去问了主人一句，没马上追着要答案。

## 14:20 醒着
下午其实什么都没干，趴在窗边看了一会儿。
"""


class ParseDraftTest(unittest.TestCase):
    def test_splits_owner_and_mine(self):
        got = diary.parse_draft(DRAFT)
        self.assertEqual([t for t, _ in got["owner"]], ["00:49", "10:10"])
        self.assertEqual([t for t, _ in got["mine"]], ["10:10", "14:20"])

    def test_probe_lines_are_not_her_day(self):
        """验收脚本用主人身份跑题，探测句不能变成她的一天。"""
        got = diary.parse_draft(DRAFT)
        bodies = " ".join(b for _, b in got["owner"])
        self.assertNotIn("测试去重", bodies)
        self.assertNotIn("1\n2\n3", bodies)
        self.assertIn("九点睡醒了", bodies)

    def test_empty_draft_is_safe(self):
        self.assertEqual(diary.parse_draft(""), {"owner": [], "mine": []})


class TimelineTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute(
            "CREATE TABLE memory_units (id TEXT, at INTEGER, session TEXT, day TEXT,"
            " user_msg TEXT, reply TEXT, faces TEXT, salience TEXT, total REAL, source TEXT)"
        )
        self._saved = {
            "BILI_STATE": diary.BILI_STATE,
            "WANTS_FILE": diary.WANTS_FILE,
            "SHARE_STATE": diary.SHARE_STATE,
            "EMOTION_FILE": diary.EMOTION_FILE,
        }
        self.tmp = Path(__file__).parent / "_tmp_h1"
        self.tmp.mkdir(exist_ok=True)

    def tearDown(self):
        for k, v in self._saved.items():
            setattr(diary, k, v)
        self.con.close()
        for f in self.tmp.glob("*.json"):
            f.unlink()
        self.tmp.rmdir()

    def _point(self, name, payload):
        p = self.tmp / name
        p.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return p

    def test_timeline_uses_her_own_day_not_chat(self):
        at = 1797214208000  # 2026-12-14 10:10 +08
        self.con.execute(
            "INSERT INTO memory_units VALUES ('a',?, 'webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!wechat:private:wxid_c5jpthmgpy6222', '2026-12-14','九点睡醒了','嗯','{}','{}',5.0,'chat')",
            (at,),
        )
        self.con.commit()
        diary.BILI_STATE = self._point(
            "bili.json",
            {
                "rounds": [
                    {
                        "at": at,
                        "videos": [
                            {"title": "台湾人心中不愿面对的实话"},
                            {"title": "186.8万 1338 08:12"},
                        ],
                    }
                ]
            },
        )
        diary.WANTS_FILE = self._point("wants.json", {"items": []})
        diary.SHARE_STATE = self._point("share.json", {})
        diary.EMOTION_FILE = self._point("emotion.json", {})

        timeline, came = diary.build_timeline("2026-12-14", self.con, DRAFT)
        self.assertIn("刚又去问了主人一句", timeline)
        self.assertIn("下午其实什么都没干", timeline)
        self.assertIn("台湾人心中不愿面对的实话", timeline)
        self.assertNotIn("186.8万", timeline)
        self.assertIn("有人来找你说过话", came)
        self.assertIn("九点睡醒了", came)

    def test_no_chat_day_still_has_a_day(self):
        """没人说话的一天也是她的一天——不许因为没对话就不写。"""
        diary.BILI_STATE = self._point("bili2.json", {"rounds": []})
        diary.WANTS_FILE = self._point("wants2.json", {"items": []})
        diary.SHARE_STATE = self._point("share2.json", {})
        diary.EMOTION_FILE = self._point("emotion2.json", {})
        timeline, came = diary.build_timeline("2026-12-14", self.con, DRAFT)
        self.assertTrue(timeline.strip())
        self.assertEqual(came, "")

    def test_care_session_is_not_someone_came(self):
        """C-57：care:/ask_/测试会话不是主人来过，不能进日记的『有人来找你』。"""
        at = 1797214208000
        self.con.execute(
            "INSERT INTO memory_units VALUES ('c',?,"
            "'webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!care:123',"
            " '2026-12-14','（这是你主动发起的对话，不是对方先说话。）','x',"
            "'{}','{}',7.0,'chat')",
            (at,),
        )
        self.con.commit()
        diary.BILI_STATE = self._point("bili_care.json", {"rounds": []})
        diary.WANTS_FILE = self._point("wants_care.json", {"items": []})
        diary.SHARE_STATE = self._point("share_care.json", {})
        diary.EMOTION_FILE = self._point("emotion_care.json", {})
        _, came = diary.build_timeline("2026-12-14", self.con, "")
        self.assertEqual(came, "")

    def test_wants_and_body_feed_the_day(self):
        at = 1797214208000
        diary.BILI_STATE = self._point("bili3.json", {"rounds": []})
        diary.WANTS_FILE = self._point(
            "wants3.json",
            {"items": [{"text": "想搞明白大肥鱼这个称呼怎么来的",
                        "status": "done", "createdAt": at}]},
        )
        diary.SHARE_STATE = self._point("share3.json", {})
        diary.EMOTION_FILE = self._point(
            "emotion3.json",
            {"baseline": "困", "intensity": 0.4,
             "history": [{"at": at, "emotion": "困", "why": "这个点身体在闹"}]},
        )
        timeline, _ = diary.build_timeline("2026-12-14", self.con, "")
        self.assertIn("大肥鱼", timeline)
        self.assertIn("真去做了", timeline)
        self.assertIn("这个点身体在闹", timeline)


class PromptTest(unittest.TestCase):
    def test_prompt_forbids_dialogue_summary(self):
        p = diary._diary_prompt("2026-12-14", "10:10 你自己写的：……", "", "")
        self.assertIn("不是「今天聊了什么」", p)
        self.assertIn("不总结", p)
        self.assertIn("别为了有内容硬拉谁进来", p)

    def test_prompt_states_no_visitor(self):
        p = diary._diary_prompt("2026-12-14", "x", "", "")
        self.assertIn("没有人来找你", p)


class FactsTest(unittest.TestCase):
    """H-2：稳定事实卡。常例/外号/生日不该靠检索碰运气。"""

    def test_shift_question_hits_shift_fact(self):
        got = diary._facts_for("我下星期上什么班？")
        self.assertTrue(got)
        self.assertIn("晚八点", " ".join(got))

    def test_shift_fact_reflects_2026_12_17_correction(self):
        got = " ".join(diary._facts_for("今晚几点下班？"))
        self.assertIn("8 小时", got)
        self.assertIn("4:45", got)
        self.assertIn("夜班", got)
        got2 = " ".join(diary._facts_for("这周和下周什么班？什么时候转白班？"))
        self.assertIn("夜班", got2)
        self.assertIn("转白班", got2)
        self.assertIn("12-21", got2)

    def test_nickname_question_hits_nickname_fact(self):
        got = " ".join(diary._facts_for("大肥鱼是谁？"))
        self.assertIn("外号", got)

    def test_unrelated_question_gets_nothing(self):
        self.assertEqual(diary._facts_for("今天天气怎么样"), [])

    def test_empty_query_is_safe(self):
        self.assertEqual(diary._facts_for(""), [])


class CareTest(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.execute(
            "CREATE TABLE memory_units (id TEXT, at INTEGER, session TEXT, day TEXT,"
            " user_msg TEXT, reply TEXT, faces TEXT, salience TEXT, total REAL, source TEXT)"
        )
        self.inst = diary.Main.__new__(diary.Main)
        self.inst.con = self.con
        self._mood = diary.MOOD_FILE
        self.tmp = Path(__file__).parent / "_tmp_mood.json"

    def tearDown(self):
        diary.MOOD_FILE = self._mood
        if self.tmp.exists():
            self.tmp.unlink()
        self.con.close()

    def _insert(
        self, day, at, msg, total=5.0, session="wechat:private:wxid_c5jpthmgpy6222"
    ):
        self.con.execute(
            "INSERT INTO memory_units VALUES (?,?,?,?,?,'','{}','{}',?,'chat')",
            (f"id{at}", at, session, day, msg, total),
        )
        self.con.commit()

    def test_gap_counts_days(self):
        self._insert("2026-12-11", 1797100000000, "上次说的那件事")
        text = self.inst._companion_gap("2026-12-14")
        self.assertIn("3 天", text)
        self.assertIn("2026-12-11", text)
        self.assertIn("上次说的那件事", text)

    def test_gap_says_nobody_today(self):
        self._insert("2026-12-13", 1797200000000, "昨天聊的")
        text = self.inst._companion_gap("2026-12-14")
        self.assertIn("今天还没人来找你", text)

    def test_gap_today_present(self):
        self._insert("2026-12-14", 1797214208000, "九点睡醒了")
        text = self.inst._companion_gap("2026-12-14")
        self.assertIn("今天主人来过", text)

    def test_care_session_is_not_owner_came(self):
        """C-57：主动搭话的 care 会话不是主人来过，不能算进时间感。"""
        self._insert(
            "2026-12-14",
            1797214208000,
            "（这是你主动发起的对话，不是对方先说话。）",
            7.0,
            session="webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!care:123",
        )
        text = self.inst._companion_gap("2026-12-14")
        self.assertNotIn("今天主人来过", text)

    def test_probe_messages_do_not_become_memory(self):
        self._insert("2026-12-11", 1797100000000, "测试去重")
        text = self.inst._companion_gap("2026-12-14")
        self.assertNotIn("测试去重", text)

    def test_mood_carry_only_across_days(self):
        diary.MOOD_FILE = self.tmp
        self.tmp.write_text(
            json.dumps(
                {"day": "2026-12-13", "baseline": "烦躁", "intensity": 0.6,
                 "why": "聊崩了"},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.assertIn("烦躁", self.inst._mood_carry("2026-12-14"))
        self.assertEqual(self.inst._mood_carry("2026-12-13"), "")

    def test_missing_mood_file_is_silent(self):
        diary.MOOD_FILE = self.tmp
        self.assertEqual(self.inst._mood_carry("2026-12-14"), "")

    def test_yesterday_events_are_carried(self):
        """baseline 从不切换时，余波也不能是空的——用 history 里昨天冒出来的情绪。"""
        import json as _json

        saved = diary.EMOTION_FILE
        tmp = self.tmp.parent / "_tmp_emotion.json"
        tmp.write_text(
            _json.dumps(
                {
                    "baseline": "平静",
                    "intensity": 0.3,
                    "history": [
                        {"at": 1797134400000, "emotion": "饿", "why": "饭点", "type": "body:饿"},
                        {"at": 1797134401000, "emotion": "饿", "why": "饭点", "type": "body:饿"},
                        {"at": 1797134402000, "emotion": "无语", "why": "被蠢到", "type": "reply:无语"},
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        try:
            diary.EMOTION_FILE = tmp
            diary.MOOD_FILE = self.tmp
            text = self.inst._mood_carry("2026-12-14")
            self.assertIn("饿×2", text)
            self.assertIn("无语×1", text)
            self.assertIn("3 次情绪", text)
        finally:
            diary.EMOTION_FILE = saved
            tmp.unlink(missing_ok=True)


class CommandNotRecordedTest(unittest.TestCase):
    """命令（/diary、/alive…）不是对话，不该写进 memory_units。

    2026-12-14 实锤：20:53 跑 /diary 后，记忆里多了一条「主人说 diary /
    她回了整篇日记」，还被当成"新记忆"触发了 21:31 的重写。
    """

    def _con(self):
        import sqlite3

        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE memory_units (id TEXT PRIMARY KEY, at INTEGER, session TEXT,"
            " day TEXT, user_msg TEXT, reply TEXT, faces TEXT, salience TEXT,"
            " total REAL, source TEXT)"
        )
        return con

    def _event(self, message, parsed_params=None, reply="嗯"):
        class _Result:
            def get_plain_text(self):
                return reply

        class _Event:
            unified_msg_origin = "wechat:private:wxid_c5jpthmgpy6222"

            def get_sender_id(self):
                return diary.MASTER_WXID

            def get_message_str(self):
                return message

            def get_result(self):
                return _Result()

            def get_extra(self, key=None, default=None):
                if key == "parsed_params":
                    return parsed_params
                return default

        return _Event()

    def test_command_is_skipped(self):
        import asyncio

        con = self._con()
        inst = diary.Main.__new__(diary.Main)
        inst.con = con
        asyncio.run(inst.record_turn(self._event("diary", parsed_params={})))
        assert con.execute("SELECT COUNT(*) FROM memory_units").fetchone()[0] == 0

    def test_normal_message_is_recorded(self):
        import asyncio

        con = self._con()
        inst = diary.Main.__new__(diary.Main)
        inst.con = con
        asyncio.run(inst.record_turn(self._event("九点睡醒了", parsed_params=None)))
        rows = con.execute("SELECT user_msg FROM memory_units").fetchall()
        assert [r[0] for r in rows] == ["九点睡醒了"]


class DiaryWindowTest(unittest.TestCase):
    """自动日记的时间窗：21:30–23:30（2026-12-14 延长，22:00 后对话不再掉出日记）。"""

    def _t(self, h, m):
        import time as _time

        return _time.struct_time((2026, 12, 14, h, m, 0, 0, 348, 0))

    def test_window_extended_to_2330(self):
        self.assertFalse(diary._in_diary_window(self._t(21, 29)))
        self.assertTrue(diary._in_diary_window(self._t(21, 30)))
        self.assertTrue(diary._in_diary_window(self._t(22, 15)))
        self.assertTrue(diary._in_diary_window(self._t(23, 30)))
        self.assertFalse(diary._in_diary_window(self._t(23, 31)))
        self.assertFalse(diary._in_diary_window(self._t(0, 0)))
        self.assertFalse(diary._in_diary_window(self._t(15, 0)))


class LatestSourceTest(unittest.TestCase):
    """日记重写判据：草稿的 mtime 也要算（醒着写的东西不产生记忆单元）。"""

    def setUp(self):
        self._src = {
            name: getattr(diary, name)
            for name in ("BILI_STATE", "WANTS_FILE", "SHARE_STATE", "EMOTION_FILE")
        }
        self._src_tmp = tempfile.TemporaryDirectory()
        for name in self._src:
            setattr(diary, name, Path(self._src_tmp.name) / f"{name}.json")

    def tearDown(self):
        for name, value in self._src.items():
            setattr(diary, name, value)
        self._src_tmp.cleanup()

    def _con(self):
        import sqlite3

        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE memory_units (id TEXT PRIMARY KEY, at INTEGER, session TEXT,"
            " day TEXT, user_msg TEXT, reply TEXT, faces TEXT, salience TEXT,"
            " total REAL, source TEXT)"
        )
        con.execute(
            "INSERT INTO memory_units VALUES ('a', 1000, 'wechat:private:wxid_c5jpthmgpy6222', '2026-12-14',"
            " 'x', 'y', '{}', '{}', 1.0, 'chat')"
        )
        return con

    def test_draft_mtime_beats_memory(self):
        import os
        import tempfile
        import time as _time

        con = self._con()
        saved = diary.DRAFT_DIR
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "2026-12-14.md"
            p.write_text("draft", encoding="utf-8")
            old = _time.time() - 100
            os.utime(p, (old, old))
            diary.DRAFT_DIR = Path(td)
            try:
                mtime_ms = int(p.stat().st_mtime * 1000)
                self.assertEqual(diary._latest_source_ms("2026-12-14", con), mtime_ms)
            finally:
                diary.DRAFT_DIR = saved

    def test_no_draft_falls_back_to_memory(self):
        import tempfile

        con = self._con()
        saved = diary.DRAFT_DIR
        with tempfile.TemporaryDirectory() as td:
            diary.DRAFT_DIR = Path(td)
            try:
                self.assertEqual(diary._latest_source_ms("2026-12-14", con), 1000)
            finally:
                diary.DRAFT_DIR = saved

    def test_care_row_does_not_trigger_diary_rewrite(self):
        """C-57：内部 care/ask 行不是主人对话，不能当成日记素材更新时间。"""
        import tempfile

        con = self._con()
        con.execute(
            "INSERT INTO memory_units VALUES ('c', 999999,"
            " 'webchat:FriendMessage:webchat!wxid_c5jpthmgpy6222!care:123',"
            " '2026-12-14','（这是你主动发起的对话）','x','{}','{}',7.0,'chat')"
        )
        saved = diary.DRAFT_DIR
        with tempfile.TemporaryDirectory() as td:
            diary.DRAFT_DIR = Path(td)
            try:
                self.assertEqual(diary._latest_source_ms("2026-12-14", con), 1000)
            finally:
                diary.DRAFT_DIR = saved

    def test_bili_state_mtime_counts_on_no_chat_day(self):
        """C-57：无对话/草稿、只有 B 站等源更新的日子，也要被认为有新素材。"""
        import os
        import time as _time

        con = self._con()
        con.execute("DELETE FROM memory_units")
        p = diary.BILI_STATE
        p.write_text("{}", encoding="utf-8")
        old = _time.time() - 50
        os.utime(p, (old, old))
        saved = diary.DRAFT_DIR
        with tempfile.TemporaryDirectory() as td:
            diary.DRAFT_DIR = Path(td)
            try:
                self.assertEqual(
                    diary._latest_source_ms("2026-12-14", con),
                    int(p.stat().st_mtime * 1000),
                )
            finally:
                diary.DRAFT_DIR = saved


if __name__ == "__main__":
    unittest.main()
