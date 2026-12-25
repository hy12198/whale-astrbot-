"""C-5：B 站视频读取工具的输出与能力口径。"""

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_bili_browse" / "main.py"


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
        info=lambda *a, **k: None, warning=lambda *a, **k: None, debug=lambda *a, **k: None
    )
    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = object
    event.filter = _Filter()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = object
    for name, mod in {
        "astrbot": pkg,
        "astrbot.api": api,
        "astrbot.api.event": event,
        "astrbot.api.provider": provider,
    }.items():
        sys.modules[name] = mod


def _load():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("bili_video_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


bili = _load()


@pytest.fixture(autouse=True)
def _isolate_explore(tmp_path, monkeypatch):
    monkeypatch.setattr(bili, "EXPLORE_FILE", tmp_path / "explore.json")
    if bili.vc is not None:
        monkeypatch.setattr(
            bili.vc,
            "load_settings",
            lambda: {**bili.vc.vm.DEFAULT_SETTINGS, "comment_rewrite": False},
        )
    if bili.vs is not None:
        monkeypatch.setattr(
            bili.vs,
            "load_settings",
            lambda: {**bili.vs.vm.DEFAULT_SETTINGS, "share_rewrite": False},
        )


class _Event:
    unified_msg_origin = "webchat:FriendMessage:owner"

    def get_sender_id(self):
        return bili.MASTER_WXID

    def plain_result(self, text):
        return text


def test_inject_recent_does_not_pass_raw_titles_as_watched(monkeypatch):
    """C-25：聊天注入不能再把首页/推荐流标题当成看过正文。"""
    monkeypatch.setattr(bili, "_load_state", lambda: {
        "rounds": [{
            "at": 1,
            "videos": [{"title": "恭喜 OpenAI，重回陆地神仙境！", "bvid": "BV1jpC9zuEPZ"}],
        }],
    })
    req = types.SimpleNamespace(system_prompt="", prompt="")
    asyncio.run(bili.Main(None).inject_recent(_Event(), req))
    assert "B站" in req.system_prompt
    assert "bili_feed" in req.system_prompt
    assert "bili_peek" in req.system_prompt
    assert "bili_video" in req.system_prompt
    assert "不能当看过" in req.system_prompt
    # 标题不再以裸文本注入聊天；避免模型整天反复聊同一批标题
    assert "恭喜 OpenAI" not in req.system_prompt


def test_bili_feed_uses_loggedin_feed_and_dedupes_seen(monkeypatch):
    feed = {
        "ok": True,
        "videos": [
            {"bvid": "BV1feedAAAAA", "title": "推荐一", "author": "UP", "duration": "3:20", "play": 123, "reason": "因为"},
            {"bvid": "BV1feedBBBBB", "title": "推荐二", "author": "UP2", "duration": "5:00", "play": 456, "reason": ""},
        ],
    }
    monkeypatch.setattr(bili, "_recommend_feed", lambda num, pages: feed)
    monkeypatch.setattr(bili, "_load_state", lambda: {"rounds": []})
    saved = []
    monkeypatch.setattr(bili, "_save_state", lambda state: saved.append(state))
    out = asyncio.run(bili.Main(None).bili_feed(_Event(), limit="2", pages="1"))
    assert "推荐一" in out and "BV1feedAAAAA" in out
    assert "推荐二" in out
    assert saved and saved[-1]["rounds"][-1]["source"] == "recommend"
    exp = bili.bs.load(bili.EXPLORE_FILE)
    assert bili.bs.is_recently_seen(exp, "BV1feedAAAAA")
    out2 = asyncio.run(bili.Main(None).bili_feed(_Event(), limit="2", pages="1"))
    assert "没有新候选" in out2


def test_bili_cover_uses_visual_description_without_spending_view_quota(monkeypatch):
    bvid = "BV1coverAAAA"
    monkeypatch.setattr(
        bili,
        "_cover_view",
        lambda target: {
            "ok": True,
            "bvid": target,
            "title": "一个封面很花的视频",
            "description": "封面是黑底大字，右边站着一个穿西装的人。",
        },
    )
    out = asyncio.run(bili.Main(None).bili_cover(_Event(), bvid=bvid))
    assert "B站封面" in out
    assert "黑底大字" in out
    assert "不代表看过" in out
    exp = bili.bs.load(bili.EXPLORE_FILE)
    assert exp["used"]["views"] == 0


def test_bili_video_stops_at_daily_deep_cap(monkeypatch):
    exp = bili.bs.load(bili.EXPLORE_FILE)
    exp["caps"]["views"] = 5
    exp["caps"]["deep"] = 1
    bili.bs.save(bili.EXPLORE_FILE, exp)
    calls = []

    def fake_read(bvid):
        calls.append(bvid)
        return {
            "ok": True,
            "bvid": bvid,
            "info": {"title": "测试", "author": "UP", "duration": 300},
            "subtitle": {"text": "字幕正文"},
        }

    monkeypatch.setattr(bili, "_read_video", fake_read)
    out1 = asyncio.run(bili.Main(None).bili_video(_Event(), bvid="BV1capAAAAAA"))
    out2 = asyncio.run(bili.Main(None).bili_video(_Event(), bvid="BV1capBBBBBB"))
    assert "字幕正文" in out1
    assert "深读" in out2 and "额度" in out2
    assert calls == ["BV1capAAAAAA"]
    exp = bili.bs.load(bili.EXPLORE_FILE)
    assert exp["used"]["deep"] == 1
    assert exp["used"]["views"] == 1


def test_watch_tick_marks_ready_transcript_but_not_tiny_asr(tmp_path, monkeypatch):
    watch_dir = tmp_path / "tmp"
    watch_dir.mkdir()
    monkeypatch.setattr(bili, "WATCH_DIR", watch_dir)
    good = "BV1watchAAAA"
    tiny = "BV1tinyAAAAA"
    bili.bs.add_pending_watch(bili.EXPLORE_FILE, good, title="长视频", duration=600)
    bili.bs.add_pending_watch(bili.EXPLORE_FILE, tiny, title="只有片头", duration=600)
    (watch_dir / f"{good}.txt").write_text("这是一段已经转写出来的正文。" * 10, encoding="utf-8")
    (watch_dir / f"{tiny}.txt").write_text("字幕by索兰娅", encoding="utf-8")
    assert bili._watch_tick() == 1
    exp = bili.bs.load(bili.EXPLORE_FILE)
    assert exp["watch"][good]["ready"] is True
    assert exp["watch"][good]["next"] is True
    assert exp["watch"][tiny]["ready"] is False
    assert "转写已生成" in "\n".join(bili.bs.open_items(exp))


def test_bili_video_does_not_treat_tiny_asr_as_read(monkeypatch):
    """C-72：长视频转写只有几个字（片头/水印）不能当正文，记入待续。"""
    bvid = "BV1lowinfoAA"

    monkeypatch.setattr(
        bili,
        "_read_video",
        lambda target: {
            "ok": True,
            "bvid": target,
            "info": {"title": "一个长视频", "author": "UP", "duration": 600},
            "transcript": {"state": "done", "text": "字幕by索兰娅"},
        },
    )
    out = asyncio.run(bili.Main(None).bili_video(_Event(), bvid=bvid))
    assert "深读状态：还没拿到正文" in out
    assert "本地转写只有 7 字" in out
    exp = bili.bs.load(bili.EXPLORE_FILE)
    assert bvid in exp["watch"]
    assert exp["watch"][bvid]["next"] is True


def test_bili_like_requires_view_and_records_action(monkeypatch):
    calls = []

    def fake_action(action, *args):
        calls.append((action, args))
        return {"ok": True, "message": "已点赞。"}

    monkeypatch.setattr(bili, "_social_action", fake_action)
    bvid = "BV1likeAAAAA"
    denied = asyncio.run(bili.Main(None).bili_like(_Event(), bvid=bvid))
    assert "还没打开" in denied
    bili.bs.consume(bili.EXPLORE_FILE, bvid, deep=False)
    out = asyncio.run(bili.Main(None).bili_like(_Event(), bvid=bvid))
    assert "已点赞" in out
    assert calls and calls[0][0] == "like"
    assert bili.bs.action_done_today(bili.bs.load(bili.EXPLORE_FILE), "like", bvid)


def test_bili_comment_requires_deep_read(monkeypatch):
    calls = []
    monkeypatch.setattr(
        bili,
        "_social_action",
        lambda action, *args: calls.append((action, args)) or {"ok": True, "message": "已发评论。"},
    )
    bvid = "BV1commentAA"
    bili.bs.consume(bili.EXPLORE_FILE, bvid, deep=False)
    denied = asyncio.run(bili.Main(None).bili_comment(_Event(), bvid=bvid, text="有点意思"))
    assert "还没深读" in denied
    bili.bs.consume(bili.EXPLORE_FILE, bvid, deep=True)
    out = asyncio.run(bili.Main(None).bili_comment(_Event(), bvid=bvid, text="有点意思"))
    assert "已发评论" in out
    assert calls and calls[0][0] == "comment"


def test_bili_share_requires_deep_read_and_queues(monkeypatch):
    bvid = "BV1shareAAAA"
    bili.bs.consume(bili.EXPLORE_FILE, bvid, deep=True)
    posted = []
    monkeypatch.setattr(bili, "_post_bili_share", lambda text, bv: posted.append((text, bv)) or {"ok": True})
    out = asyncio.run(bili.Main(None).bili_share(_Event(), bvid=bvid, text="远程软件这段挺有意思"))
    assert "排入分享队列" in out
    assert posted and posted[0][1] == bvid
    exp = bili.bs.load(bili.EXPLORE_FILE)
    assert exp["used"]["shares"] == 1
    assert bili.bs.action_done_today(exp, "share", bvid)
    again = asyncio.run(bili.Main(None).bili_share(_Event(), bvid=bvid, text="再发一次"))
    assert "已经主动分享过" in again


def test_bili_follow_requires_view_and_records(monkeypatch):
    bvid = "BV1followAAA"
    calls = []
    monkeypatch.setattr(
        bili,
        "_social_action",
        lambda action, *args: calls.append((action, args)) or {"ok": True, "message": "已关注 UP：UP"},
    )
    denied = asyncio.run(bili.Main(None).bili_follow(_Event(), bvid=bvid))
    assert "还没打开" in denied
    bili.bs.consume(bili.EXPLORE_FILE, bvid, deep=False)
    out = asyncio.run(bili.Main(None).bili_follow(_Event(), bvid=bvid))
    assert "已关注" in out
    assert calls and calls[0][0] == "follow"
    assert bili.bs.action_done_today(bili.bs.load(bili.EXPLORE_FILE), "follow", bvid)


def test_bili_request_quota_creates_pending_and_allow_command_approves():
    out = asyncio.run(
        bili.Main(None).bili_request_quota(_Event(), kind="views", amount="2", reason="想多看两条")
    )
    assert "已记下申请" in out
    exp = bili.bs.load(bili.EXPLORE_FILE)
    views_id = exp["requests"][-1]["id"]
    assert exp["requests"][-1]["status"] == "pending"

    out_deep = asyncio.run(
        bili.Main(None).bili_request_quota(_Event(), kind="deep", amount="5", reason="想多深读几条")
    )
    assert "已记下申请" in out_deep
    exp = bili.bs.load(bili.EXPLORE_FILE)
    deep_id = exp["requests"][-1]["id"]
    assert views_id != deep_id

    # Simulate AstrBot's non-greedy first-word args: the raw message must still
    # carry the full target id, otherwise allow-with-empty-id would approve the
    # wrong (latest) pending request.
    ev = _Event()
    ev.message_str = f"/bili allow {views_id}"

    async def run_allow():
        return [r async for r in bili.Main(None).bili(ev, args="allow")]

    replies = asyncio.run(run_allow())
    assert replies and "已批准" in replies[0]
    exp = bili.bs.load(bili.EXPLORE_FILE)
    by_id = {r["id"]: r for r in exp["requests"]}
    assert by_id[views_id]["status"] == "approved"
    assert by_id[deep_id]["status"] == "pending"
    assert exp["extra"]["views"] == 2
    assert exp["extra"]["deep"] == 0


def test_bili_request_quota_rejects_share_extra(monkeypatch):
    out = asyncio.run(bili.Main(None).bili_request_quota(_Event(), kind="shares", amount="2", reason="想多发"))
    assert "不支持申请加额" in out
    exp = bili.bs.load(bili.EXPLORE_FILE)
    assert not exp["requests"]


def test_bili_note_saves_question_for_later(monkeypatch):
    main = bili.Main(None)
    asyncio.run(main.bili_note(_Event(), bvid="BV1jpC9zuEPZ", note="看到一段实验", question="这个方法可靠吗"))
    exp = bili.bs.load(bili.EXPLORE_FILE)
    assert exp["notes"][-1]["question"] == "这个方法可靠吗"
    assert exp["interests"][-1]["text"] == "这个方法可靠吗"


def test_inject_warns_when_feed_login_fails(monkeypatch):
    monkeypatch.setattr(
        bili,
        "_load_state",
        lambda: {"rounds": [], "lastError": "B站登录已失效（-101 账号未登录）"},
    )
    req = types.SimpleNamespace(system_prompt="", prompt="")
    asyncio.run(bili.Main(None).inject_recent(_Event(), req))
    assert "B站最近一次取流失败" in req.system_prompt
    assert "重新扫码" in req.system_prompt


def test_quota_approval_by_owner_message(tmp_path):
    req_rec, _msg = bili.bs.add_request(bili.EXPLORE_FILE, "views", 5, "想多刷几条")
    assert req_rec["status"] == "pending"
    prompt = types.SimpleNamespace(system_prompt="", prompt="可以")
    asyncio.run(bili.Main(None).inject_recent(_Event(), prompt))
    exp = bili.bs.load(bili.EXPLORE_FILE)
    assert exp["extra"]["views"] == 5
    assert exp["requests"][0]["status"] == "approved"


def test_bili_command_group_rejected():
    inst = bili.Main.__new__(bili.Main)
    ev = types.SimpleNamespace(
        unified_msg_origin="webchat:GroupMessage:webchat!group:1",
        get_sender_id=lambda: bili.MASTER_WXID,
        plain_result=lambda t: t,
    )

    async def run():
        return [x async for x in inst.bili(ev)]

    out = asyncio.run(run())
    assert "只对主人" in "".join(map(str, out))


def test_format_video_has_supported_fields_and_honest_subtitle():
    out = bili._format_video({
        "ok": True,
        "info": {
            "title": "测试视频",
            "author": "某 UP",
            "stat": {"view": 100, "like": 5, "danmaku": 3, "reply": 2},
            "description": "简介",
            "tags": ["标签A"],
        },
        "subtitle": {"message": "该视频没有字幕"},
        "comments": {"comments": [{"user": "甲", "content": "热评", "like": 9}]},
        "frames": {"descriptions": ["画面里有一张桌子"]},
    })
    assert "标题：测试视频" in out
    assert "UP 主：某 UP" in out
    assert "播放 100" in out
    assert "该视频没有字幕" in out
    assert "不能假装" in out
    assert "热评" in out
    assert "画面里有一张桌子" in out


def test_bili_video_tool_rejects_missing_bv_and_formats(monkeypatch):
    main = bili.Main(None)
    monkeypatch.setattr(bili, "_read_video", lambda bvid: {
        "ok": True,
        "bvid": bvid,
        "info": {"title": "读到了", "author": "UP"},
        "subtitle": {"text": "字幕正文"},
    })
    bad = asyncio.run(main.bili_video(_Event(), bvid="没有 BV"))
    assert "需要 BV" in bad
    good = asyncio.run(main.bili_video(_Event(), url="https://www.bilibili.com/video/BV1jpC9zuEPZ/"))
    assert "标题：读到了" in good
    assert "字幕节选：字幕正文" in good


def test_bili_search_tool_returns_bv_and_handles_error(monkeypatch):
    main = bili.Main(None)
    monkeypatch.setattr(bili, "_search_video", lambda keyword, num=5: {
        "ok": True,
        "videos": [
            {"bvid": "BV1jpC9zuEPZ", "title": "小天才手表", "author": "王小七Fire",
             "play": 100, "duration": "17:10"},
        ],
    })
    out = asyncio.run(main.bili_search(_Event(), "小天才手表", "3"))
    assert "BV1jpC9zuEPZ" in out
    assert "小天才手表" in out
    assert "UP：王小七Fire" in out
    monkeypatch.setattr(bili, "_search_video", lambda keyword, num=5: {
        "ok": False, "error": "412 风控",
    })
    err = asyncio.run(main.bili_search(_Event(), "小天才手表", "3"))
    assert "B 站搜索失败" in err
    assert "412" in err
    assert "BV" in err
    # C-29：搜索失败只说明搜索这一步没成，不能扩成「视频读不到」
    assert "不代表视频读不到" in err
    assert "bili_video" in err


def test_tool_docs_tell_her_to_use_bili_video_directly_with_bv():
    """C-29：工具说明要讲清「有 BV 直接读；搜索失败≠读视频失败」。"""
    assert "不用先 bili_search" in bili.Main.bili_video.__doc__
    assert "搜索失败" in bili.Main.bili_video.__doc__
    search_doc = bili.Main.bili_search.__doc__
    assert "不要先搜" in search_doc
    assert "不等于视频读不到" in search_doc

def test_format_video_reads_local_transcript_when_no_subtitle():
    out = bili._format_video({
        "ok": True,
        "info": {"title": "讲 AI"},
        "subtitle": {"message": "该视频没有字幕"},
        "transcript": {"state": "done", "source": "local_asr", "text": "视频里讲了 AGI 的三个阶段"},
    })
    assert "没有官方字幕" in out
    assert "本地转写节选" in out
    assert "视频里讲了 AGI 的三个阶段" in out


def test_format_video_reports_running_transcript_without_pretending():
    out = bili._format_video({
        "ok": True,
        "info": {"title": "讲 AI"},
        "subtitle": {"message": "该视频没有字幕"},
        "transcript": {"state": "running", "job_id": "tj001032-WESP"},
    })
    assert "本地转写" in out
    assert "还没转完" in out
    assert "tj001032-WESP" in out
    assert "别假装看过" in out


def _load_read_video(tmp_path):
    mod = types.ModuleType("mcp_server")
    mod.DUTY_HOME = tmp_path

    async def bili_transcribe_start(bv):
        running = tmp_path / "tmp" / (bv + ".running")
        running.parent.mkdir(parents=True, exist_ok=True)
        running.write_text("123", encoding="utf-8")
        return json.dumps({"ok": True, "job_id": "tj-x"})

    mod.bili_transcribe_start = bili_transcribe_start
    old_argv = sys.argv[:]
    sys.argv = ["read_video.py", str(tmp_path), "BV1xxxxxxxxx"]
    sys.modules["mcp_server"] = mod
    try:
        spec = importlib.util.spec_from_file_location(
            "read_video_under_test", ROOT / "plugins" / "astrbot_plugin_bili_browse" / "read_video.py"
        )
        mod_rv = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod_rv)
    finally:
        sys.argv = old_argv
        sys.modules.pop("mcp_server", None)
    return mod_rv


def test_transcript_of_reads_existing_local_asr_file(tmp_path):
    rv = _load_read_video(tmp_path)
    (tmp_path / "tmp").mkdir()
    (tmp_path / "tmp" / "BV1xxxxxxxxx.txt").write_text("讲的是 AGI。", encoding="utf-8")
    out = asyncio.run(rv.transcript_of("BV1xxxxxxxxx"))
    assert out["state"] == "done"
    assert out["source"] == "local_asr"
    assert out["text"] == "讲的是 AGI。"


def test_transcript_of_starts_background_job_when_missing(tmp_path):
    rv = _load_read_video(tmp_path)
    out = asyncio.run(rv.transcript_of("BV1xxxxxxxxx"))
    assert out["state"] == "running"
    assert out["job_id"] == "tj-x"

def _comment_voice_settings(monkeypatch):
    settings = {**bili.vc.vm.DEFAULT_SETTINGS, "comment_rewrite": True}
    monkeypatch.setattr(bili.vc, "load_settings", lambda: settings)
    monkeypatch.setattr(bili.vc, "_append_log", lambda record: None)
    return settings


def test_bili_comment_rewrites_fishbag_before_posting(monkeypatch):
    assert bili.vc is not None
    _comment_voice_settings(monkeypatch)
    calls = []

    async def fake_chat(settings, messages, *, max_tokens=None, temperature=None, thinking=None):
        calls.append({"thinking": thinking, "messages": messages})
        return {
            "content": "画完三个框到开口之间要不要留一拍停顿？停多久啊。",
            "latency_s": 0.5,
            "usage": {},
        }

    monkeypatch.setattr(bili.vc.vm, "chat_completion", fake_chat)
    target = "BV1924y127Xw"
    bili.bs.consume(bili.EXPLORE_FILE, target, deep=True)
    posted = {}

    def fake_action(kind, bvid, body, rpid, root):
        posted.update(kind=kind, bvid=bvid, body=body, rpid=rpid, root=root)
        return {"ok": True, "message": "已发评论。"}

    monkeypatch.setattr(bili, "_social_action", fake_action)
    out = asyncio.run(
        bili.Main(None).bili_comment(
            _Event(), bvid=target, text="三个框画下来挺清楚，求补一个练习法。"
        )
    )
    assert posted["kind"] == "comment"
    assert posted["bvid"] == target
    assert posted["body"] == "画完三个框到开口之间要不要留一拍停顿？停多久啊。"
    assert calls and calls[0]["thinking"] == {"type": "disabled"}
    assert "已过鱼八股门禁改写" in out
    actions = [
        a for a in (bili.bs.load(bili.EXPLORE_FILE).get("actions") or []) if a.get("kind") == "comment"
    ]
    assert actions and actions[-1]["result"] == posted["body"][:100]


def test_bili_comment_blocks_when_rewrite_still_fishbag(monkeypatch):
    assert bili.vc is not None
    _comment_voice_settings(monkeypatch)

    async def fake_chat(settings, messages, *, max_tokens=None, temperature=None, thinking=None):
        return {"content": "讲得挺清楚，求指教。", "latency_s": 0.5, "usage": {}}

    monkeypatch.setattr(bili.vc.vm, "chat_completion", fake_chat)
    target = "BV1924y127Xw"
    bili.bs.consume(bili.EXPLORE_FILE, target, deep=True)
    called = []
    monkeypatch.setattr(
        bili, "_social_action", lambda *a, **k: called.append(a) or {"ok": True, "message": "x"}
    )
    out = asyncio.run(
        bili.Main(None).bili_comment(
            _Event(), bvid=target, text="三个框画下来挺清楚，求补一个练习法。"
        )
    )
    assert "评论未发送" in out
    assert called == []

def _share_voice_settings(monkeypatch):
    settings = {**bili.vs.vm.DEFAULT_SETTINGS, "share_rewrite": True}
    monkeypatch.setattr(bili.vs, "load_settings", lambda: settings)
    monkeypatch.setattr(bili.vs, "_append_log", lambda record: None)
    return settings


def test_bili_share_rewrites_fishbag_before_posting(monkeypatch):
    assert bili.vs is not None
    _share_voice_settings(monkeypatch)
    calls = []

    async def fake_chat(settings, messages, *, max_tokens=None, temperature=None, thinking=None):
        calls.append({"thinking": thinking, "messages": messages})
        return {
            "content": (
                "刚刷到个短片，讲穷人写有钱和没钱怎么写，写穷那段全是绿铁皮门、"
                "三百米外的公厕、泡面剩的粉料包这种细节。"
            ),
            "latency_s": 0.5,
            "usage": {},
        }

    monkeypatch.setattr(bili.vs.vm, "chat_completion", fake_chat)
    target = "BV1MkmUzREtw"
    bili.bs.consume(bili.EXPLORE_FILE, target, deep=True)
    posted = {}

    def fake_post(body, bvid):
        posted.update(body=body, bvid=bvid)
        return {"ok": True}

    monkeypatch.setattr(bili, "_post_bili_share", fake_post)
    out = asyncio.run(
        bili.Main(None).bili_share(
            _Event(),
            bvid=target,
            text="今天刷到一个很有意思的视频，讲沟通技巧，推荐大家看看，很有启发。",
        )
    )
    assert posted["bvid"] == target
    assert posted["body"].startswith("刚刷到个短片")
    assert f"https://www.bilibili.com/video/{target}" in posted["body"]
    assert calls and calls[0]["thinking"] == {"type": "disabled"}
    assert "已过鱼八股门禁改写" in out
    actions = [
        a for a in (bili.bs.load(bili.EXPLORE_FILE).get("actions") or []) if a.get("kind") == "share"
    ]
    assert actions and actions[-1]["bvid"] == target


def test_bili_share_blocks_when_rewrite_still_fishbag(monkeypatch):
    assert bili.vs is not None
    _share_voice_settings(monkeypatch)

    async def fake_chat(settings, messages, *, max_tokens=None, temperature=None, thinking=None):
        return {
            "content": "今天刷到一个很有意思的视频，讲沟通技巧，推荐大家看看，很有启发。",
            "latency_s": 0.5,
            "usage": {},
        }

    monkeypatch.setattr(bili.vs.vm, "chat_completion", fake_chat)
    target = "BV1MkmUzREtw"
    bili.bs.consume(bili.EXPLORE_FILE, target, deep=True)
    called = []
    monkeypatch.setattr(
        bili, "_post_bili_share", lambda *a, **k: called.append(a) or {"ok": True}
    )
    out = asyncio.run(
        bili.Main(None).bili_share(
            _Event(),
            bvid=target,
            text="今天刷到一个很有意思的视频，讲沟通技巧，推荐大家看看，很有启发。",
        )
    )
    assert "分享没发" in out
    assert called == []
