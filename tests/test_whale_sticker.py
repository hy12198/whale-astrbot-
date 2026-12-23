"""C-70/C-71：表情包改名同步索引、情绪目录精确选图。"""

import asyncio
import hashlib
import importlib.util
import json
import sys
import types
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
PLUGIN = ROOT / "plugins" / "astrbot_plugin_whale_sticker" / "main.py"
MASTER = "wxid_c5jpthmgpy6222"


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
        info=lambda *a, **k: None,
        warning=lambda *a, **k: None,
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
        sys.modules[name] = mod


def load_plugin():
    _stub_astrbot()
    spec = importlib.util.spec_from_file_location("whale_sticker_under_test", PLUGIN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sticker = load_plugin()


class FakeEvent:
    def __init__(self, sender=MASTER):
        self.unified_msg_origin = "webchat:FriendMessage:u1"
        self._sender = sender

    def get_sender_id(self):
        return self._sender


class Req:
    prompt = "今天天气真好"
    system_prompt = ""


def _tree(tmp_path, monkeypatch):
    root = tmp_path / "stickers"
    d = root / "开心"
    d.mkdir(parents=True)
    (d / "auto-a.jpg").write_bytes(b"jpg-a")
    (d / "开心_海豹笑.jpg").write_bytes(b"jpg-b")
    monkeypatch.setattr(sticker, "STICKER_DIR", root)
    state = tmp_path / "emotion-state.json"
    state.write_text(json.dumps({"baseline": "开心"}), encoding="utf-8")
    monkeypatch.setattr(sticker, "EMOTION_STATE", state)
    return root


def _metadata(root, old_rel="开心/auto-a.jpg"):
    (root / ".auto-index.json").write_text(
        json.dumps(
            {
                "version": 1,
                "files": {
                    "k1": {"file": old_rel, "category": "开心"},
                    "k2": {"file": "无语/x.png", "category": "无语"},
                },
                "updatedAt": 0,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (root / ".hash-cache.json").write_text(
        json.dumps(
            {
                old_rel: ["7:0", hashlib.sha256((root / old_rel).read_bytes()).hexdigest()],
                "无语/x.png": ["3:0", "unused"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (root / ".whale-presets-v1.json").write_text(
        json.dumps({"version": 1, "files": [old_rel, "无语/x.png"]}, ensure_ascii=False),
        encoding="utf-8",
    )


def test_prompt_requires_emotion_folder_and_exact_filename(monkeypatch, tmp_path):
    root = tmp_path / "stickers"
    (root / "开心").mkdir(parents=True)
    (root / "开心" / "开心_海豹笑.jpg").write_bytes(b"jpg")
    monkeypatch.setattr(sticker, "STICKER_DIR", root)
    inst = sticker.Main.__new__(sticker.Main)
    inst.categories = ["开心"]
    inst.chances = {}
    req = Req()
    asyncio.run(inst.inject_sticker_help(FakeEvent(), req))
    p = req.system_prompt
    assert "sticker_catalog" in p
    assert "[[sticker:情绪/文件名]]" in p
    assert "不再随机抽" in p
    assert "send_message_to_user" in p
    assert "旧的临时改名工具" in p


def test_catalog_lists_current_emotion_and_query(tmp_path, monkeypatch):
    root = _tree(tmp_path, monkeypatch)
    inst = sticker.Main.__new__(sticker.Main)
    out = asyncio.run(inst.sticker_catalog(FakeEvent()))
    assert "当前情绪底色：开心" in out
    assert "开心/开心_海豹笑.jpg" in out
    assert "开心/auto-a.jpg" in out
    out = asyncio.run(inst.sticker_catalog(FakeEvent(), "开心", "海豹"))
    assert "开心/开心_海豹笑.jpg" in out
    assert "开心/auto-a.jpg" not in out
    out = asyncio.run(inst.sticker_catalog(FakeEvent(), "不存在"))
    assert "没有情绪文件夹" in out
    out = asyncio.run(inst.sticker_catalog(FakeEvent("stranger")))
    assert "只对主人开放" in out


def test_rename_updates_all_metadata(tmp_path, monkeypatch):
    root = _tree(tmp_path, monkeypatch)
    _metadata(root)
    inst = sticker.Main.__new__(sticker.Main)
    old = root / "开心" / "auto-a.jpg"
    out = asyncio.run(inst.sticker_rename(FakeEvent(), str(old), "开心_新名字.jpg"))
    assert "改好了" in out
    new = root / "开心" / "开心_新名字.jpg"
    assert new.exists() and not old.exists()
    idx = json.loads((root / ".auto-index.json").read_text(encoding="utf-8"))
    assert idx["files"]["k1"]["file"] == "开心/开心_新名字.jpg"
    assert idx["files"]["k2"]["file"] == "无语/x.png"
    assert idx["updatedAt"] != 0
    cache = json.loads((root / ".hash-cache.json").read_text(encoding="utf-8"))
    assert "开心/开心_新名字.jpg" in cache
    assert "开心/auto-a.jpg" not in cache
    presets = json.loads((root / ".whale-presets-v1.json").read_text(encoding="utf-8"))
    assert presets["files"][0] == "开心/开心_新名字.jpg"


def test_rename_accepts_catalog_relative_path(tmp_path, monkeypatch):
    root = _tree(tmp_path, monkeypatch)
    _metadata(root)
    inst = sticker.Main.__new__(sticker.Main)
    out = asyncio.run(inst.sticker_rename(FakeEvent(), "开心/auto-a.jpg", "开心_相对路径.jpg"))
    assert "改好了" in out
    assert (root / "开心" / "开心_相对路径.jpg").exists()
    cache = json.loads((root / ".hash-cache.json").read_text(encoding="utf-8"))
    assert "开心/开心_相对路径.jpg" in cache
    assert "开心/auto-a.jpg" not in cache


def test_rename_appends_original_extension_and_rejects_escape(tmp_path, monkeypatch):
    root = _tree(tmp_path, monkeypatch)
    _metadata(root)
    inst = sticker.Main.__new__(sticker.Main)
    out = asyncio.run(inst.sticker_rename(FakeEvent(), str(root / "开心" / "auto-a.jpg"), "开心_带空格 名字"))
    assert "改好了" in out
    assert (root / "开心" / "开心_带空格 名字.jpg").exists()
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"x")
    assert not sticker._rename_sticker_file(outside, "x.jpg")["ok"]
    # metadata not updated for outside
    cache = json.loads((root / ".hash-cache.json").read_text(encoding="utf-8"))
    assert "开心/auto-a.jpg" not in cache
    assert "无语/x.png" in cache


def test_repair_renamed_metadata_uses_hash_cache(tmp_path, monkeypatch):
    root = tmp_path / "stickers"
    d = root / "开心"
    d.mkdir(parents=True)
    new = d / "开心_新名字.jpg"
    new.write_bytes(b"same-content")
    old_rel = "开心/auto-old.jpg"
    new_rel = "开心/开心_新名字.jpg"
    h = hashlib.sha256(b"same-content").hexdigest()
    (root / ".hash-cache.json").write_text(
        json.dumps({old_rel: ["12:0", h]}, ensure_ascii=False), encoding="utf-8"
    )
    (root / ".auto-index.json").write_text(
        json.dumps({"version": 1, "files": {"k": {"file": old_rel}}, "updatedAt": 0},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    (root / ".whale-presets-v1.json").write_text(
        json.dumps({"version": 1, "files": [old_rel]}, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(sticker, "STICKER_DIR", root)
    res = sticker._repair_renamed_metadata()
    assert res["changed"] == 1
    idx = json.loads((root / ".auto-index.json").read_text(encoding="utf-8"))
    cache = json.loads((root / ".hash-cache.json").read_text(encoding="utf-8"))
    presets = json.loads((root / ".whale-presets-v1.json").read_text(encoding="utf-8"))
    assert idx["files"]["k"]["file"] == new_rel
    assert new_rel in cache and old_rel not in cache
    assert presets["files"] == [new_rel]
