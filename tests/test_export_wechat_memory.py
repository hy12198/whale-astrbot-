"""C-50：export_wechat_memory 只导主人私聊；跳过 / 命令与其回执；--rebuild 可清理历史污染。"""
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OWNER = "wechat:private:wxid_c5jpthmgpy6222"
PROBE = "wechat:private:selftest_chat"


def _load():
    spec = importlib.util.spec_from_file_location(
        "export_wechat_memory", ROOT / "scripts" / "export_wechat_memory.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _content(role: str, text: str) -> str:
    return json.dumps(
        {"type": role, "message": [{"type": "plain", "text": text}]},
        ensure_ascii=False,
    )


def _make_db(path: Path, rows: list[tuple[int, str, str, str, str]]) -> None:
    con = sqlite3.connect(path)
    con.execute(
        """
        CREATE TABLE platform_message_history (
            created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL,
            id INTEGER NOT NULL, platform_id VARCHAR NOT NULL,
            user_id VARCHAR NOT NULL, sender_id VARCHAR, sender_name VARCHAR,
            content JSON NOT NULL, turn_id VARCHAR, context_event_id VARCHAR,
            is_active BOOLEAN NOT NULL, PRIMARY KEY (id)
        )
        """
    )
    for rid, created_at, user_id, role, text in rows:
        con.execute(
            "INSERT INTO platform_message_history"
            " (created_at, updated_at, id, platform_id, user_id, sender_id, content, is_active)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (created_at, created_at, rid, "webchat", user_id, user_id.split(":")[-1],
             _content(role, text), 1),
        )
    con.commit()
    con.close()


def test_load_lines_only_owner_chat_skips_commands_and_probes(tmp_path):
    mod = _load()
    db = tmp_path / "db.sqlite"
    _make_db(
        db,
        [
            (1, "2026-12-12 07:00:00", OWNER, "user", "早"),
            (2, "2026-12-12 07:00:02", OWNER, "bot", "早呀"),
            (3, "2026-12-12 07:01:00", OWNER, "user", "/wants do"),
            (4, "2026-12-12 07:01:02", OWNER, "bot", "没有可做的心愿。"),
            (5, "2026-12-12 07:02:00", OWNER, "user", "在吗"),
            (6, "2026-12-12 07:02:02", OWNER, "bot", "在。"),
            (7, "2026-12-12 07:03:00", PROBE, "user", "探针问题"),
            (8, "2026-12-12 07:03:02", PROBE, "bot", "探针回复"),
            (9, "2026-12-12 07:04:00", OWNER, "user", "路径 a/b 不是命令"),
            (10, "2026-12-12 07:04:02", OWNER, "bot", "收到"),
            (11, "2026-12-12 07:05:00", OWNER, "user", "/wants do"),
            (12, "2026-12-12 07:05:02", OWNER, "bot", "没有可做的心愿。"),
            # 30 分钟后她自己的提醒（也是 bot 行）不能被上一条命令吃掉
            (13, "2026-12-12 07:35:00", OWNER, "bot", "22:08 了，该晾衣服了。"),
        ],
    )
    lines = mod.load_lines(db_path=db, owner_user_id=OWNER)
    assert [(ln.who, ln.text) for ln in lines] == [
        (mod.MASTER_NAME, "早"),
        (mod.BOT_NAME, "早呀"),
        (mod.MASTER_NAME, "在吗"),
        (mod.BOT_NAME, "在。"),
        (mod.MASTER_NAME, "路径 a/b 不是命令"),
        (mod.BOT_NAME, "收到"),
        (mod.BOT_NAME, "22:08 了，该晾衣服了。"),
    ]


def test_rebuild_cleans_pollution_but_default_keeps_existing(tmp_path, monkeypatch):
    mod = _load()
    db = tmp_path / "db.sqlite"
    _make_db(
        db,
        [
            (1, "2026-12-12 07:00:00", OWNER, "user", "早"),
            (2, "2026-12-12 07:00:02", OWNER, "bot", "早呀"),
            (3, "2026-12-12 07:01:00", OWNER, "user", "/wants do"),
            (4, "2026-12-12 07:01:02", OWNER, "bot", "没有可做的心愿。"),
        ],
    )
    archive = tmp_path / "archive"
    (archive / "微信日记").mkdir(parents=True)
    (archive / "微信原始").mkdir(parents=True)
    diary = archive / "微信日记" / "2026-12-12.md"
    raw = archive / "微信原始" / "2026-12-12.txt"
    diary.write_text(
        "# 2026-12-12\n\n"
        "> 微信 · 私聊 · 4 条 · 完整原话见 `微信原始/2026-12-12.txt`\n\n"
        "- **02**：/wants do\n"
        "- **小鲸鱼（Whaley）**：没有可做的心愿。\n"
        "- **02**：早\n"
        "- **小鲸鱼（Whaley）**：早呀\n",
        encoding="utf-8",
    )
    raw.write_text(
        "[2026-12-12 15:01:00] 02：/wants do\n"
        "[2026-12-12 15:01:02] 小鲸鱼（Whaley）：没有可做的心愿。\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "DB", db)
    monkeypatch.setattr(mod, "ARCHIVE", archive)
    monkeypatch.setattr(mod, "DIARY_DIR", archive / "微信日记")
    monkeypatch.setattr(mod, "RAW_DIR", archive / "微信原始")
    monkeypatch.setattr(mod, "LOG", tmp_path / "export.log")

    # 默认「只增不减」：旧文件条数更多，保持原样。
    mod.main(["--since", "2026-12-12"])
    assert "/wants do" in diary.read_text(encoding="utf-8")

    # --rebuild：清掉命令与回执，只留下正常对话。
    mod.main(["--since", "2026-12-12", "--rebuild"])
    cleaned = diary.read_text(encoding="utf-8")
    assert "/wants do" not in cleaned
    assert "没有可做的心愿" not in cleaned
    assert "早" in cleaned and "早呀" in cleaned
    assert "2 条" in cleaned
    assert "/wants do" not in raw.read_text(encoding="utf-8")
    assert "没有可做的心愿" not in raw.read_text(encoding="utf-8")
