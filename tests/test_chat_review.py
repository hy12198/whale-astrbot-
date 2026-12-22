"""聊天审查自动化：规则候选只挑线索，写回必须校验、去重、可回滚。"""

from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path

import pytest

ROOT = Path(r"D:\whale-astrbot")


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


collect = _load("chat_review_collect_under_test", "chat_review_collect.py")
write = _load("chat_review_write_under_test", "chat_review_write.py")

OWNER = collect.OWNER
WHALE = collect.WHALE
CHAT = collect.CHAT
BASE = 1797860000  # 2026-12-21 19:33:20 +08


def _events():
    return {
        "astrbot": {
            "tool_calls": [],
            "tool_results": [],
            "injects": [],
            "conv_starts": [],
            "wake": [],
            "inbound": [],
            "sticker_text": [],
            "errors": [],
        },
        "relay": {
            "received": [],
            "relayed": [],
            "proactive_generated": [],
            "proactive_sent": [],
            "sticker_plan": [],
            "sticker_result": [],
            "errors": [],
        },
        "bridge": [],
    }


def _msg(lid: int, epoch: int, sender: str, text: str = "", typ: str = "文本") -> dict:
    return {
        "local_id": lid,
        "epoch": epoch,
        "sender": sender,
        "type": typ,
        "text": text if typ == "文本" else "",
        "raw_len": len(text),
        "is_text": typ == "文本",
    }


def _cands(win, events=None, context=None, nontext=None, state=None):
    return collect.detect_candidates(
        win, context or [], nontext or [], events or _events(), state or {}
    )


def _rules(cands):
    return [c["rule"] for c in cands]


# ---------------------------------------------------------------- collector


def test_select_window_respects_cursor_and_context():
    msgs = [_msg(i, BASE + i * 10, OWNER, f"m{i}") for i in range(1, 11)]
    cursor = {"last_local_id": 6, "last_time": BASE + 60}
    sel = collect.select_window(msgs, cursor, window=3, context=2)
    assert [m["local_id"] for m in sel["window"]] == [8, 9, 10]
    assert [m["local_id"] for m in sel["context"]] == [6, 7]
    assert sel["cursor_after"] == {"last_local_id": 10, "last_time": BASE + 100}
    assert sel["new_count"] == 4 and sel["truncated"] == 1


def test_select_window_without_cursor_takes_latest_window():
    msgs = [_msg(i, BASE + i, OWNER, f"m{i}") for i in range(1, 8)]
    sel = collect.select_window(msgs, None, window=3, context=2)
    assert [m["local_id"] for m in sel["window"]] == [5, 6, 7]
    assert [m["local_id"] for m in sel["context"]] == [3, 4]
    assert sel["cursor_after"]["last_local_id"] == 7


def test_r1_completed_claim_without_tool_call():
    win = [
        _msg(1, BASE, OWNER, "我去上班了"),
        _msg(2, BASE + 10, WHALE, "我翻了半天首页，笑死，点进去又没耐心看完了。"),
    ]
    assert "R1" in _rules(_cands(win))
    events = _events()
    events["astrbot"]["tool_calls"].append({"at": BASE - 5, "name": "bili_video", "args": "{}", "session": None})
    assert "R1" not in _rules(_cands(win, events=events))


def test_r1_ignores_future_intent():
    win = [_msg(1, BASE, WHALE, "我待会儿挑条顺眼的点进去看看，也想过点进去看看是什么东西")]
    assert "R1" not in _rules(_cands(win))


def test_r2_missing_reply_length_mismatch():
    t = BASE + 1000
    events = _events()
    events["relay"]["received"].append({"at": t - 190, "chat": CHAT, "from": CHAT, "text": "BV 看看"})
    events["relay"]["relayed"].append({"at": t, "chars": 385, "seconds": 198.5, "chat": CHAT})
    win = [_msg(1, t + 30, WHALE, "短" * 150)]
    assert "R2" in _rules(_cands(win, events=events))
    win = [_msg(1, t + 30, WHALE, "长" * 385)]
    assert "R2" not in _rules(_cands(win, events=events))


def test_r2_skips_proactive_generation():
    t = BASE + 1000
    events = _events()
    events["relay"]["relayed"].append({"at": t, "chars": 74, "seconds": 6.8, "chat": CHAT})
    events["relay"]["proactive_generated"].append({"at": t, "chars": 74, "kind": "share"})
    win = [_msg(1, t + 100, OWNER, "x")]
    assert "R2" not in _rules(_cands(win, events=events))


def test_r4_sticker_triggers_reply():
    t = BASE + 1000
    nontext = [_msg(1, t, OWNER, typ="动画表情")]
    win = [_msg(2, t + 10, WHALE, "去睡吧，别再回了。")]
    assert "R4" in _rules(_cands(win, nontext=nontext))


def test_r5_emotion_number_not_in_injected_state():
    t = BASE + 1000
    events = _events()
    events["astrbot"]["injects"].append(
        {
            "at": t - 20,
            "blocks": 71,
            "emotion": "平静",
            "intensity": 0.3,
            "emotion_raw": "【当前情绪：平静（有点 0.30，已持续 3.7 小时）】",
        }
    )
    win = [_msg(1, t, WHALE, "两种。一种是平静，0.3；另一个是周六留下的委屈，0.7。")]
    assert "R5" in _rules(_cands(win, events=events))


def test_r6_failure_claim_before_trying_video():
    t = BASE + 1000
    events = _events()
    events["astrbot"]["tool_results"].append(
        {"at": t - 60, "name": "bili_search", "result": "B 站搜索失败：getaddrinfo failed", "ok": False}
    )
    win = [_msg(1, t, WHALE, "搜索接口连不上，视频现在还是读不到。")]
    assert "R6" in _rules(_cands(win, events=events))
    events["astrbot"]["tool_results"].append(
        {"at": t - 300, "name": "bili_video", "result": "标题：……", "ok": True}
    )
    assert "R6" not in _rules(_cands(win, events=events))


def test_r7_timeline_claim_uses_previous_turn_anchor():
    t = BASE + 2000
    events = _events()
    events["astrbot"]["wake"].append({"at": t - 1400, "trigger": "system", "tools": 15})
    events["astrbot"]["conv_starts"].append({"at": t - 1300, "conv": "care:1", "kind": "care"})
    win = [
        _msg(1, t - 1800, OWNER, "我去上班了"),
        _msg(2, t - 1500, WHALE, "我待会儿挑条顺眼的点进去看看。"),
        _msg(3, t - 200, OWNER, "到底看了没"),
        _msg(4, t, WHALE, "没看，之后一直睡睡醒醒到现在。"),
    ]
    assert "R7" in _rules(_cands(win, events=events))


def test_r7_does_not_treat_second_person_always_as_self_narration():
    """C-30 首轮误命中：「你别一直赖在沙发上」是她对主人的话，不是自述。"""
    t = BASE + 2000
    events = _events()
    events["astrbot"]["wake"].append({"at": t - 1400, "trigger": "system", "tools": 15})
    win = [
        _msg(1, t - 1800, OWNER, "大肥鱼，等会 7:20 叫我出发去上班"),
        _msg(2, t, WHALE, "19:20 喊你。这快一个钟头，你别一直赖在沙发上。"),
    ]
    assert "R7" not in _rules(_cands(win, events=events))


def test_r8_test_pollution_in_real_chat():
    win = [_msg(1, BASE, WHALE, "C-23纯文字零前台测试")]
    assert "R8" in _rules(_cands(win))


def test_empty_window_has_no_candidates():
    events = _events()
    events["relay"]["received"].append({"at": BASE, "chat": CHAT, "from": CHAT, "text": "旧消息"})
    events["relay"]["relayed"].append({"at": BASE + 10, "chars": 385, "seconds": 198.5, "chat": CHAT})
    assert _cands([], events=events) == []


# ---------------------------------------------------------------- writeback


def _pack(messages, date="2026-12-22", **extra):
    meta = {
        "generated_at": "2026-12-22 06:00:00",
        "date": date,
        "chat": CHAT,
        "rule_version": "1.0",
        "window_size": len(messages),
        "window_start": "2026-12-21 23:00:00",
        "window_end": "2026-12-21 23:10:00",
        "window_first_id": messages[0]["local_id"] if messages else None,
        "window_last_id": messages[-1]["local_id"] if messages else None,
        "context_size": 0,
        "new_count": len(messages),
        "truncated": 0,
        "cursor_before": {"last_local_id": 0, "last_time": 0},
        "cursor_after": {
            "last_local_id": messages[-1]["local_id"] if messages else 0,
            "last_time": messages[-1]["epoch"] if messages else 0,
        },
    }
    pack = {
        "meta": meta,
        "messages": messages,
        "context": [],
        "nontext": [],
        "events": _events(),
        "state": {},
        "candidates": [],
    }
    pack.update(extra)
    return pack


def _finding(fp="new-fp", msgs=(1,), quotes=("测试消息",), **over):
    data = {
        "rule": "R8",
        "fingerprint": fp,
        "severity": "P2",
        "title": "真实聊天里的测试探针",
        "claim": "鲸鲸在真实私聊发测试消息。",
        "evidence": ["12-19 15:58 微信消息"],
        "root_cause": "探针没走隔离会话。",
        "fix": "走隔离会话或事后清理。",
        "acceptance": "真实聊天里不再有测试探针；pytest 不降",
        "message_ids": list(msgs),
        "quotes": list(quotes),
        "confidence": 0.8,
    }
    data.update(over)
    return data


def _plan(rows=None):
    rows = rows or [
        "| C-5 | old goal | src | acc | 待做 |",
        "| C-6 | closed goal | src | acc | 已闭环 |",
    ]
    return (
        "# 工作计划\n\n## 1 · 待做（按优先级）\n\n"
        "| ID | 目标（一句话） | 依据 | 验收命令 | 状态 |\n"
        "|---|---|---|---|---|\n" + "\n".join(rows) + "\n"
    )


def _args(tmp_path, pack, findings, registry=None):
    base = tmp_path
    (base / "evidence.json").write_text(json.dumps(pack, ensure_ascii=False), encoding="utf-8")
    (base / "findings.json").write_text(json.dumps(findings, ensure_ascii=False), encoding="utf-8")
    plan = base / "plan.md"
    plan.write_text(_plan(), encoding="utf-8")
    reg = base / "issues.json"
    reg.write_text(json.dumps(registry or {"version": 1, "issues": {}}), encoding="utf-8")
    cur = base / "cursor.json"
    cur.write_text(json.dumps({"version": 1, "last_local_id": 0, "last_time": 0}), encoding="utf-8")
    return base, plan, reg, cur


def _run(tmp_path, pack, findings, registry=None, monkeypatch=None):
    base, plan, reg, cur = _args(tmp_path, pack, findings, registry)
    if monkeypatch is not None:
        monkeypatch.setattr(write, "run_audit", lambda: (True, "OK"))
    code = write.apply(
        "2026-12-22",
        base / "findings.json",
        base / "evidence.json",
        plan,
        tmp_path / "reports",
        reg,
        cur,
    )
    return code, base, plan, reg, cur


def test_writeback_inserts_new_row_and_appends_existing(tmp_path, monkeypatch):
    msgs = [_msg(1, BASE, WHALE, "测试消息")]
    pack = _pack(msgs)
    registry = {
        "version": 1,
        "issues": {
            "old-fp": {"plan_id": "C-5", "first_date": "2026-12-21", "last_date": "2026-12-21",
                       "count": 1, "dates": ["2026-12-21"]}
        },
    }
    findings = {"date": "2026-12-22", "findings": [_finding(fp="old-fp"), _finding(fp="new-fp")], "notes": "n"}
    code, base, plan, reg, cur = _run(tmp_path, pack, findings, registry, monkeypatch)
    assert code == 0
    text = plan.read_text(encoding="utf-8")
    assert "| C-7 |" in text  # 最大 ID 6 → 新行 C-7
    assert text.index("| C-7 |") < text.index("| C-5 |")
    c5 = next(l for l in text.splitlines() if l.startswith("| C-5 |"))
    assert "复查仍现" in c5.split("|")[2]  # 追加在「目标」列，而不是验收列
    assert "2026-12-22" in c5
    saved = json.loads(reg.read_text(encoding="utf-8"))["issues"]
    assert saved["old-fp"]["count"] == 2 and "2026-12-22" in saved["old-fp"]["dates"]
    assert saved["new-fp"]["plan_id"] == "C-7"
    cur_data = json.loads(cur.read_text(encoding="utf-8"))
    assert cur_data["last_local_id"] == 1
    report = (base / "reports" / "聊天审查-2026-12-22.md").read_text(encoding="utf-8")
    assert "C-7" in report and "真实聊天里的测试探针" in report and "n" in report


def test_writeback_is_idempotent_for_same_date(tmp_path, monkeypatch):
    msgs = [_msg(1, BASE, WHALE, "测试消息")]
    pack = _pack(msgs)
    findings = {"date": "2026-12-22", "findings": [_finding(fp="new-fp")]}
    code, base, plan, reg, cur = _run(tmp_path, pack, findings, None, monkeypatch)
    assert code == 0
    before = plan.read_text(encoding="utf-8")
    code2 = write.apply(
        "2026-12-22",
        base / "findings.json",
        base / "evidence.json",
        plan,
        tmp_path / "reports",
        reg,
        cur,
    )
    assert code2 == 0
    assert plan.read_text(encoding="utf-8") == before
    assert before.count("自动审查发现") == 1


def test_recurrence_after_closed_creates_new_row(tmp_path, monkeypatch):
    msgs = [_msg(1, BASE, WHALE, "测试消息")]
    pack = _pack(msgs)
    registry = {
        "version": 1,
        "issues": {
            "new-fp": {"plan_id": "C-6", "first_date": "2026-12-20", "last_date": "2026-12-20",
                       "count": 1, "dates": ["2026-12-20"]}
        },
    }
    findings = {"date": "2026-12-22", "findings": [_finding(fp="new-fp")]}
    code, base, plan, reg, cur = _run(tmp_path, pack, findings, registry, monkeypatch)
    assert code == 0
    text = plan.read_text(encoding="utf-8")
    assert "| C-7 |" in text
    saved = json.loads(reg.read_text(encoding="utf-8"))["issues"]["new-fp"]
    assert saved["plan_id"] == "C-7" and saved["first_date"] == "2026-12-20"
    assert saved["history"][-1]["plan_id"] == "C-7"


def test_quote_not_in_evidence_is_rejected(tmp_path, monkeypatch):
    msgs = [_msg(1, BASE, WHALE, "测试消息")]
    pack = _pack(msgs)
    findings = {"date": "2026-12-22", "findings": [_finding(quotes=("证据里没有这句",))]}
    base, plan, reg, cur = _args(tmp_path, pack, findings)
    monkeypatch.setattr(write, "run_audit", lambda: (True, "OK"))
    with pytest.raises(write.ReviewError):
        write.apply("2026-12-22", base / "findings.json", base / "evidence.json", plan,
                    tmp_path / "reports", reg, cur)
    assert plan.read_text(encoding="utf-8") == _plan()


def test_unknown_message_id_is_rejected(tmp_path, monkeypatch):
    pack = _pack([_msg(1, BASE, WHALE, "测试消息")])
    findings = {"date": "2026-12-22", "findings": [_finding(msgs=(99,))]}
    base, plan, reg, cur = _args(tmp_path, pack, findings)
    with pytest.raises(write.ReviewError):
        write.apply("2026-12-22", base / "findings.json", base / "evidence.json", plan,
                    tmp_path / "reports", reg, cur)


def test_audit_failure_rolls_back_plan(tmp_path, monkeypatch):
    pack = _pack([_msg(1, BASE, WHALE, "测试消息")])
    findings = {"date": "2026-12-22", "findings": [_finding(fp="new-fp")]}
    base, plan, reg, cur = _args(tmp_path, pack, findings)
    monkeypatch.setattr(write, "run_audit", lambda: (False, "ERROR 模拟失败"))
    with pytest.raises(write.ReviewError):
        write.apply("2026-12-22", base / "findings.json", base / "evidence.json", plan,
                    tmp_path / "reports", reg, cur)
    assert plan.read_text(encoding="utf-8") == _plan()
    assert json.loads(cur.read_text(encoding="utf-8"))["last_local_id"] == 0
    assert not (tmp_path / "reports" / "聊天审查-2026-12-22.md").exists()


def test_overflow_blocks_new_rows(tmp_path, monkeypatch):
    monkeypatch.setattr(write, "MAX_PLAN_LINES", 5)
    msgs = [_msg(1, BASE, WHALE, "测试消息")]
    pack = _pack(msgs)
    findings = {"date": "2026-12-22", "findings": [_finding(fp="new-fp")]}
    base, plan, reg, cur = _args(tmp_path, pack, findings)
    monkeypatch.setattr(write, "run_audit", lambda: (True, "OK"))
    code = write.apply("2026-12-22", base / "findings.json", base / "evidence.json", plan,
                       tmp_path / "reports", reg, cur)
    assert code == 3
    assert "| C-7 |" not in plan.read_text(encoding="utf-8")
    assert "new-fp" not in json.loads(reg.read_text(encoding="utf-8"))["issues"]


def test_report_write_failure_rolls_back_plan_registry_cursor(tmp_path, monkeypatch):
    """C-54：计划表写出去之后失败（报告目录建不了）要全部还原，重跑不能重复建行。"""
    pack = _pack([_msg(1, BASE, WHALE, "测试消息")])
    findings = {"date": "2026-12-22", "findings": [_finding(fp="new-fp")]}
    base, plan, reg, cur = _args(tmp_path, pack, findings)
    reg_before = reg.read_text(encoding="utf-8")
    cur_before = cur.read_text(encoding="utf-8")
    monkeypatch.setattr(write, "run_audit", lambda: (True, "OK"))
    blocker = tmp_path / "reports-is-a-file"
    blocker.write_text("x", encoding="utf-8")  # report_dir.mkdir 会 FileExistsError
    with pytest.raises(OSError):
        write.apply(
            "2026-12-22", base / "findings.json", base / "evidence.json",
            plan, blocker, reg, cur,
        )
    assert plan.read_text(encoding="utf-8") == _plan()
    assert reg.read_text(encoding="utf-8") == reg_before
    assert cur.read_text(encoding="utf-8") == cur_before
    assert not write.LOCK.exists()

    # 重跑：只出现一行，不重复
    code = write.apply(
        "2026-12-22", base / "findings.json", base / "evidence.json",
        plan, tmp_path / "reports", reg, cur,
    )
    assert code == 0
    text = plan.read_text(encoding="utf-8")
    assert text.count("| C-7 |") == 1


def test_audit_timeout_rolls_back(tmp_path, monkeypatch):
    import subprocess as _sp

    pack = _pack([_msg(1, BASE, WHALE, "测试消息")])
    findings = {"date": "2026-12-22", "findings": [_finding(fp="new-fp")]}
    base, plan, reg, cur = _args(tmp_path, pack, findings)
    reg_before = reg.read_text(encoding="utf-8")

    def boom(*a, **k):
        raise _sp.TimeoutExpired(cmd="plan_audit", timeout=120)

    monkeypatch.setattr(write.subprocess, "run", boom)
    with pytest.raises(write.ReviewError):
        write.apply(
            "2026-12-22", base / "findings.json", base / "evidence.json",
            plan, tmp_path / "reports", reg, cur,
        )
    assert plan.read_text(encoding="utf-8") == _plan()
    assert reg.read_text(encoding="utf-8") == reg_before
    assert not write.LOCK.exists()


def test_lock_is_taken_before_reading_registry_and_plan(tmp_path, monkeypatch):
    """C-55：读计划表/去重表必须在锁内，否则并发写丢更新。"""
    pack = _pack([_msg(1, BASE, WHALE, "测试消息")])
    findings = {"date": "2026-12-22", "findings": [_finding(fp="new-fp")]}
    base, plan, reg, cur = _args(tmp_path, pack, findings)
    order = []
    real_load = write.load_json
    real_acquire = write.acquire_lock

    def spy_load(path, *a, **k):
        if Path(path) == reg:
            order.append(("registry_read", bool(write.LOCK.exists())))
        return real_load(path, *a, **k)

    def spy_acquire():
        ok = real_acquire()
        order.append(("acquire", ok))
        return ok

    monkeypatch.setattr(write, "load_json", spy_load)
    monkeypatch.setattr(write, "acquire_lock", spy_acquire)
    monkeypatch.setattr(write, "run_audit", lambda: (True, "OK"))
    code = write.apply(
        "2026-12-22", base / "findings.json", base / "evidence.json",
        plan, tmp_path / "reports", reg, cur,
    )
    assert code == 0
    acq = [i for i, o in enumerate(order) if o[0] == "acquire"]
    reg_reads = [i for i, o in enumerate(order) if o[0] == "registry_read"]
    assert acq and reg_reads and acq[0] < reg_reads[0]
    assert order[reg_reads[0]][1] is True  # 读 registry 时锁已经在手


def test_apply_refuses_and_does_not_touch_plan_when_lock_held(tmp_path, monkeypatch):
    pack = _pack([_msg(1, BASE, WHALE, "测试消息")])
    findings = {"date": "2026-12-22", "findings": [_finding(fp="new-fp")]}
    base, plan, reg, cur = _args(tmp_path, pack, findings)
    called = []
    monkeypatch.setattr(write, "acquire_lock", lambda: False)
    monkeypatch.setattr(write, "apply_to_plan", lambda *a, **k: called.append(1))
    with pytest.raises(write.ReviewError):
        write.apply(
            "2026-12-22", base / "findings.json", base / "evidence.json",
            plan, tmp_path / "reports", reg, cur,
        )
    assert called == []
    assert plan.read_text(encoding="utf-8") == _plan()


def test_cursor_epoch_comes_from_window_end(tmp_path, monkeypatch):
    msgs = [_msg(1, BASE, WHALE, "测试消息")]
    pack = _pack(msgs)
    findings = {"date": "2026-12-22", "findings": []}
    code, base, plan, reg, cur = _run(tmp_path, pack, findings, None, monkeypatch)
    assert code == 0
    saved = json.loads(cur.read_text(encoding="utf-8"))
    assert saved["last_time"] == BASE
    assert saved["last_local_id"] == 1
    assert (base / "reports" / "聊天审查-2026-12-22.md").exists()
