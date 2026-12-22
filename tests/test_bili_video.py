"""C-5：B 站视频读取工具的输出与能力口径。"""

import asyncio
import importlib.util
import json
import sys
import types
from pathlib import Path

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


class _Event:
    def get_sender_id(self):
        return bili.MASTER_WXID


def test_inject_recent_labels_home_titles_as_unwatched(monkeypatch):
    """C-25：注入的首页标题必须明确「没点进去」，不能让模型当成看过的内容。"""
    monkeypatch.setattr(bili, "_load_state", lambda: {
        "rounds": [{
            "at": 1,
            "videos": [{"title": "恭喜 OpenAI，重回陆地神仙境！", "bvid": "BV1jpC9zuEPZ"}],
        }],
    })
    req = types.SimpleNamespace(system_prompt="")
    asyncio.run(bili.Main(None).inject_recent(_Event(), req))
    assert "只是首页标题" in req.system_prompt
    assert "还没点进去" in req.system_prompt
    assert "不能说看过/看完/点进去了" in req.system_prompt
    assert "恭喜 OpenAI" in req.system_prompt
    assert "不是指令" in req.system_prompt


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
