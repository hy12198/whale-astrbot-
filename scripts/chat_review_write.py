#!/usr/bin/env python
"""聊天审查写回：校验 findings.json → 生成审查报告 → 自动入表（去重）→ 推进游标。

输入（默认）：
    state\\chat_review\\<date>\\evidence.json   （collect 产物，只读校验用）
    state\\chat_review\\<date>\\findings.json   （审查者按章程写）
输出（默认）：
    docs\\输入\\聊天审查-<date>.md
    docs\\工作计划.md  （新增/复查追加；写入后跑 plan_audit --check，失败回滚）
    state\\chat_review\\issues.json（指纹 → 计划 ID 的去重表）
    state\\chat_review\\cursor.json（只审新消息的游标）

用法：
    .\\venv\\Scripts\\python.exe scripts\\chat_review_write.py --date 2026-12-22
    .\\venv\\Scripts\\python.exe scripts\\chat_review_write.py --date 2026-12-22 --dry-run
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
STATE_DIR = ROOT / "state" / "chat_review"
PLAN = ROOT / "docs" / "工作计划.md"
REPORT_DIR = ROOT / "docs" / "输入"
REGISTRY = STATE_DIR / "issues.json"
CURSOR = STATE_DIR / "cursor.json"
LOCK = STATE_DIR / ".write.lock"
PLAN_AUDIT = ROOT / "scripts" / "plan_audit.py"

STATUSES = ("待做", "进行中", "待验收", "已闭环", "已归档")
MAX_PLAN_LINES = 200
FP_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{2,80}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ID_RE = re.compile(r"^[A-Z]{1,2}-?\d+$")


class ReviewError(Exception):
    pass


# ---------------------------------------------------------------- helpers


def load_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except Exception as exc:  # noqa: BLE001
        raise ReviewError(f"读取 {path} 失败：{exc}") from exc


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def sanitize(text: str, limit: int = 1200) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    text = text.replace("|", "／")
    return text if len(text) <= limit else text[:limit] + "…"


def _corpus(pack) -> str:
    """把证据包里的所有字符串拼成一个大字符串，校验引用是否存在。"""
    parts: list[str] = []

    def walk(value):
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, dict):
            for v in value.values():
                walk(v)
        elif isinstance(value, (list, tuple)):
            for v in value:
                walk(v)

    walk(pack)
    return norm("\n".join(parts))


# ---------------------------------------------------------------- validation


def validate_findings(data: dict, pack: dict, date: str) -> tuple[list[dict], list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(data, dict):
        raise ReviewError("findings.json 顶层必须是对象")
    findings = data.get("findings", [])
    dismissed = data.get("dismissed", [])
    if not isinstance(findings, list):
        raise ReviewError("findings 必须是数组")
    if not isinstance(dismissed, list):
        raise ReviewError("dismissed 必须是数组")
    if data.get("date") and data["date"] != date:
        errors.append(f"findings.date={data['date']} 与 --date={date} 不一致")
    meta = pack.get("meta", {})
    fw = data.get("window")
    if isinstance(fw, dict) and (
        fw.get("first_local_id") != meta.get("window_first_id")
        or fw.get("last_local_id") != meta.get("window_last_id")
    ):
        warnings.append(
            f"findings.window=({fw.get('first_local_id')},{fw.get('last_local_id')}) "
            f"与证据包窗口=({meta.get('window_first_id')},{meta.get('window_last_id')}) 不一致；按证据包写报告"
        )

    known_ids = {
        m["local_id"]
        for key in ("messages", "context", "nontext")
        for m in pack.get(key, [])
        if isinstance(m, dict) and m.get("local_id") is not None
    }
    corpus = _corpus(pack)
    seen_fps: set[str] = set()
    cleaned: list[dict] = []
    for i, f in enumerate(findings, 1):
        tag = f"findings[{i}]"
        if not isinstance(f, dict):
            errors.append(f"{tag}: 必须是对象")
            continue
        fp = f.get("fingerprint")
        if not isinstance(fp, str) or not FP_RE.match(fp):
            errors.append(f"{tag}: fingerprint 必须是 3–80 位小写字母数字/._:-，实际 {fp!r}")
        elif fp in seen_fps:
            errors.append(f"{tag}: fingerprint 重复 {fp}")
        else:
            seen_fps.add(fp)
        sev = f.get("severity")
        if sev not in ("P0", "P1", "P2"):
            errors.append(f"{tag}: severity 必须是 P0/P1/P2，实际 {sev!r}")
        for field in ("rule", "title", "claim", "root_cause", "fix", "acceptance"):
            if not isinstance(f.get(field), str) or not f.get(field, "").strip():
                errors.append(f"{tag}: 缺少 {field}")
        evidence = f.get("evidence")
        if not isinstance(evidence, list) or not evidence or not all(isinstance(x, str) and x.strip() for x in evidence):
            errors.append(f"{tag}: evidence 必须是非空字符串数组")
        if isinstance(f.get("claim"), str) and len(f["claim"]) > 500:
            warnings.append(f"{tag}: claim 超过 500 字，将截断入表")
        ids = f.get("message_ids")
        if not isinstance(ids, list) or not ids or not all(isinstance(x, int) for x in ids):
            errors.append(f"{tag}: message_ids 必须是非空整数数组")
            ids = []
        missing = [x for x in ids if x not in known_ids]
        if missing:
            errors.append(f"{tag}: message_ids 不在本次证据窗口/上下文：{missing}")
        quotes = f.get("quotes")
        if not isinstance(quotes, list) or not quotes or not all(isinstance(x, str) for x in quotes):
            errors.append(f"{tag}: quotes 必须是非空字符串数组")
            quotes = []
        for q in quotes:
            nq = norm(q)
            if len(nq) < 2:
                continue
            if nq not in corpus:
                errors.append(f"{tag}: 引文在证据包里找不到，拒绝写入（防编造）：{q!r}")
        conf = f.get("confidence", 0.5)
        if not isinstance(conf, (int, float)) or not 0 <= conf <= 1:
            errors.append(f"{tag}: confidence 必须是 0–1")
        if isinstance(f.get("title"), str):
            if len(f["title"]) > 60:
                warnings.append(f"{tag}: title 超过 60 字，将截断")
            if "|" in f["title"] or "\n" in f["title"]:
                errors.append(f"{tag}: title 里不能有 | 或换行")
        cleaned.append(f)

    for i, d in enumerate(dismissed, 1):
        if not isinstance(d, dict):
            errors.append(f"dismissed[{i}]: 必须是对象")
            continue
        if not d.get("rule") or not d.get("why"):
            errors.append(f"dismissed[{i}]: 需要 rule 和 why")
    if data.get("notify") not in (None, True, False):
        errors.append("notify 只能是 true/false")
    return cleaned, errors, warnings


# ---------------------------------------------------------------- plan table


def page_plan_rows(plan_text: str) -> tuple[dict[str, dict], int | None, list[str]]:
    """返回 {ID: {index, line, status}}, 待做表分隔线 index, 行列表。"""
    lines = plan_text.splitlines()
    rows: dict[str, dict] = {}
    section = ""
    sep_index = None
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("## "):
            section = s[3:].strip()
            continue
        if s.startswith("## 1") or section.startswith("1"):
            if s.startswith("|---") and sep_index is None and section.startswith("1"):
                sep_index = i
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        rid = cells[0].strip("* ").strip() if cells else ""
        if not ID_RE.match(rid):
            continue
        status = cells[-1] if cells and cells[-1] in STATUSES else ""
        rows[rid] = {"index": i, "line": line, "status": status, "cells": cells, "section": section}
    return rows, sep_index, lines


def next_plan_id(rows: dict[str, dict]) -> int:
    nums = [int(re.match(r"^[A-Z]{1,2}-?(\d+)$", rid).group(1)) for rid in rows if re.match(r"^[A-Z]{1,2}-?(\d+)$", rid)]
    return max(nums or [0]) + 1


def append_to_row(line: str, extra: str) -> str:
    """把复查说明接在「目标」单元格末尾（第 2 列），其余列不动。"""
    m = re.match(r"^(\| [^|]+ \|[^|]*?)(\s+\|)", line)
    if m:
        return line[: m.end(1)] + " " + extra.strip() + line[m.end(1) :]
    m = re.search(r"\s\|\s*(" + "|".join(STATUSES) + r")\s*\|\s*$", line)
    if not m:
        raise ReviewError("无法定位计划表行")
    return line[: m.start()] + " " + extra.strip() + line[m.start() :]


def build_row(fid: str, f: dict, date: str) -> str:
    title = sanitize(f["title"], 60)
    goal = (
        f"**{f['severity']} · {title}**：{sanitize(f['claim'], 500)}"
        f"**根因**：{sanitize(f['root_cause'], 300)}"
        f"**修法**：{sanitize(f['fix'], 400)}"
        f"{date} 自动审查发现（指纹 `{f['fingerprint']}`）。"
    )
    evidence = sanitize("；".join(str(x) for x in f["evidence"]), 600) + f"；chat-review:{f['fingerprint']}"
    acceptance = sanitize(f["acceptance"], 500)
    return f"| {fid} | {goal} | {evidence} | {acceptance} | 待做 |"


def apply_to_plan(
    plan_text: str,
    registry: dict,
    findings: list[dict],
    date: str,
) -> tuple[str, list[dict], list[dict], dict]:
    rows, sep_index, lines = page_plan_rows(plan_text)
    if sep_index is None:
        raise ReviewError("找不到「## 1 · 待做」表的分隔线，计划表结构变了？")
    next_id = next_plan_id(rows)
    applied: list[dict] = []
    blocked: list[dict] = []
    new_rows: list[str] = []
    issues = registry.setdefault("issues", {})
    prev_issues = {k: json.loads(json.dumps(v)) for k, v in issues.items()}

    for f in findings:
        fp = f["fingerprint"]
        entry = issues.get(fp)
        target = rows.get(entry["plan_id"]) if entry else None
        if (
            target
            and target.get("section", "").startswith("1")
            and target["status"] not in ("已闭环", "已归档")
        ):
            if date in (entry.get("dates") or []):
                applied.append(
                    {
                        "fingerprint": fp,
                        "id": entry["plan_id"],
                        "action": "existing",
                        "note": f"{date} 已在去重表里，本次不重复追加",
                    }
                )
                continue
            short = sanitize(f["claim"], 160)
            lines[target["index"]] = append_to_row(
                lines[target["index"]],
                f"；{date} 自动审查复查仍现：{short}（指纹 `{fp}`）",
            )
            entry.setdefault("dates", []).append(date)
            entry["last_date"] = date
            entry["count"] = int(entry.get("count") or 0) + 1
            applied.append({"fingerprint": fp, "id": entry["plan_id"], "action": "existing"})
        else:
            fid = f"C-{next_id}"
            next_id += 1
            new_rows.append(build_row(fid, f, date))
            history = list(entry.get("history") or []) if entry else []
            history.append({"date": date, "plan_id": fid})
            issues[fp] = {
                "plan_id": fid,
                "first_date": (entry or {}).get("first_date", date),
                "last_date": date,
                "count": int((entry or {}).get("count") or 0) + 1,
                "dates": list((entry or {}).get("dates") or []) + [date],
                "history": history[-10:],
            }
            applied.append(
                {
                    "fingerprint": fp,
                    "id": fid,
                    "action": "new",
                    "note": "原件已闭环/归档，按复发重新入表" if entry else "新问题",
                }
            )

    if new_rows:
        if len(lines) + len(new_rows) > MAX_PLAN_LINES:
            for item in applied:
                if item["action"] == "new":
                    item["action"] = "overflow"
                    item["note"] = "计划表超过 200 行上限，未入表；需要先归档"
                    blocked.append(item)
                    prev = prev_issues.get(item["fingerprint"])
                    if prev is not None:
                        issues[item["fingerprint"]] = prev
                    else:
                        issues.pop(item["fingerprint"], None)
            new_rows = []
        else:
            lines[sep_index + 1 : sep_index + 1] = new_rows
    return "\n".join(lines) + "\n", applied, blocked, registry


# ---------------------------------------------------------------- report


def build_report(
    date: str,
    meta: dict,
    findings: list[dict],
    applied: list[dict],
    dismissed: list[dict],
    notes: str,
    candidates_count: int,
    warnings: list[str],
) -> str:
    by_fp = {a["fingerprint"]: a for a in applied}
    L: list[str] = []
    L += [
        f"# 微信聊天问题审查（{date}）",
        "",
        f"> 范围：微信私聊 鲸鲸↔主人（`{meta.get('chat')}`）；窗口 {meta.get('window_start') or '—'} → {meta.get('window_end') or '—'}，"
        f"{meta.get('window_size')} 条文本（local_id {meta.get('window_first_id')}–{meta.get('window_last_id')}），"
        f"窗口前只读上下文 {meta.get('context_size')} 条。",
        ">",
        f"> 自动生成：`scripts\\chat_review_collect.py`（规则版本 {meta.get('rule_version')}）+ "
        "`scripts\\chat_review_write.py`；规则候选 " + str(candidates_count) + " 条。"
        "证据包在 `state\\chat_review\\" + date + "\\evidence.json`，规则说明在 "
        "`docs\\参考\\提示词-聊天审查自动化-2026-12-22.md`。",
        ">",
        "> 聊天里鲸鲸「说」的话只作线索；每条都尽量附系统侧证据（工具调用、relay/桥接/astrbot 日志）。只读审查，不改线上代码/数据。",
        "",
        "## 0 · 一览",
        "",
    ]
    if findings:
        L += ["| 编号 | 级别 | 问题 | 处理 |", "|---|---|---|---|"]
        for f in findings:
            a = by_fp.get(f["fingerprint"], {})
            if a.get("action") == "new":
                how = "新增入表"
            elif a.get("action") == "existing":
                how = f"复查（已挂 {a.get('id')}）"
            elif a.get("action") == "overflow":
                how = "未入表（计划表满）"
            else:
                how = "—"
            L.append(f"| {a.get('id', '—')} | **{f['severity']}** | {sanitize(f['title'], 60)} | {how} |")
        L.append("")
        L.append(
            "**一句话：**" + (sanitize(notes, 500) if notes else "本轮见下方条目。")
        )
    else:
        L += ["本轮没有发现需要入表的新问题。", ""]
        if notes:
            L += [sanitize(notes, 500), ""]

    if findings:
        L += ["---", "", "## 1 · 发现", ""]
        for f in findings:
            a = by_fp.get(f["fingerprint"], {})
            how = {
                "new": "新增",
                "existing": "复查仍现",
                "overflow": "计划表已满，未入表",
            }.get(a.get("action"), "—")
            L += [
                f"### {a.get('id', '—')} · {sanitize(f['title'], 60)}（{f['severity']}，{how}）",
                "",
                f"- 规则：{f['rule']}；指纹：`{f['fingerprint']}`；置信度：{f.get('confidence', 0.5)}",
                f"- 相关消息：{', '.join(str(x) for x in f['message_ids'])}",
                "",
                "**聊天里看到的**",
            ]
            for q in f["quotes"]:
                L.append(f"- 「{sanitize(q, 300)}」")
            L += ["", "**问题**", "", sanitize(f["claim"], 1200), ""]
            L += ["**证据**"]
            for e in f["evidence"]:
                L.append(f"- {sanitize(e, 600)}")
            L += [
                "",
                "**根因**",
                "",
                sanitize(f["root_cause"], 800),
                "",
                "**建议**",
                "",
                sanitize(f["fix"], 1000),
                "",
                "**验收**",
                "",
                sanitize(f["acceptance"], 600),
                "",
                "---",
                "",
            ]

    if dismissed:
        L += ["## 2 · 候选里被排除/只观察的", "", "| 规则 | 原因 | 相关消息 |", "|---|---|---|"]
        for d in dismissed:
            ids = d.get("message_ids") or []
            L.append(f"| {d['rule']} | {sanitize(d['why'], 400)} | {', '.join(str(x) for x in ids) or '—'} |")
        L.append("")

    L += ["## 3 · 审查备注", "", sanitize(notes, 2000) if notes else "（无）", ""]
    if warnings:
        L += ["## 4 · 警告", ""]
        L += [f"- {w}" for w in warnings]
        L.append("")
    L += [
        "## 附 · 覆盖与边界",
        "",
        f"- 窗口内新消息 {meta.get('new_count')} 条；因只审最近 {meta.get('window_size')} 条而截掉更早的新消息 {meta.get('truncated')} 条"
        "（如 >0，更早的未覆盖，下一轮不会补审）。",
        "- 只看鲸鲸↔主人的微信私聊；不审查内部群、系统消息与测试会话。",
        "- 自动入表只新增/追加「待做」行；不自动改状态、不自动归档、不自动改代码。",
        "",
    ]
    return "\n".join(L)


# ---------------------------------------------------------------- lock / audit


def acquire_lock() -> bool:
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    if LOCK.exists():
        age = time.time() - LOCK.stat().st_mtime
        if age < 600:
            return False
        LOCK.unlink(missing_ok=True)
    try:
        fd = os.open(str(LOCK), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, f"{os.getpid()} {now_iso()}\n".encode("utf-8"))
        os.close(fd)
        return True
    except FileExistsError:
        return False


def release_lock() -> None:
    LOCK.unlink(missing_ok=True)


def run_audit() -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            [sys.executable, str(PLAN_AUDIT), "--check"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return False, "plan_audit 超时（120s）"
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode == 0 and "ERROR" not in out, out


# ---------------------------------------------------------------- main


def _snapshot(path: Path):
    """C-51：写盘前的原文（文件不存在返回 None），失败时按它还原。"""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        return None


def _restore(path: Path, data) -> None:
    try:
        if data is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(data)
    except Exception:  # noqa: BLE001
        pass


def apply(
    date: str,
    findings_path: Path,
    evidence_path: Path,
    plan_path: Path,
    report_dir: Path,
    registry_path: Path,
    cursor_path: Path,
    dry_run: bool = False,
) -> int:
    pack = load_json(evidence_path)
    if not pack:
        raise ReviewError(f"找不到证据包：{evidence_path}（先跑 chat_review_collect.py）")
    data = load_json(findings_path)
    if data is None:
        raise ReviewError(f"找不到 findings：{findings_path}")
    findings, errors, warnings = validate_findings(data, pack, date)
    if errors:
        raise ReviewError("findings 校验失败：\n  - " + "\n  - ".join(errors))

    meta = pack.get("meta", {})
    if dry_run:
        registry = load_json(registry_path, {"version": 1, "issues": {}}) or {"version": 1, "issues": {}}
        registry.setdefault("version", 1)
        registry.setdefault("issues", {})
        plan_text = plan_path.read_text(encoding="utf-8")
        new_plan, applied, blocked, registry = apply_to_plan(plan_text, registry, findings, date)
        report = build_report(
            date,
            meta,
            findings,
            applied,
            data.get("dismissed", []),
            data.get("notes", "") or "",
            len(pack.get("candidates", [])),
            warnings,
        )
        print("DRY-RUN 校验通过")
        for a in applied:
            print(f"  {a['fingerprint']} → {a['id']} ({a['action']}) {a.get('note','')}")
        for b in blocked:
            print(f"  BLOCKED {b['fingerprint']}: {b.get('note','')}")
        print(f"  plan lines: {len(plan_text.splitlines())} → {len(new_plan.splitlines())}")
        print(f"  report would be: {report_dir / ('聊天审查-' + date + '.md')}")
        return 0

    if not acquire_lock():
        raise ReviewError("另一个聊天审查写回正在进行（state\\chat_review\\.write.lock），请稍后再跑")

    # C-55：读计划表/去重表也必须在锁内。锁只挡「同时写」的话，两个写者
    # 会各自拿同一份旧快照，后写的把先写的行和 registry 记录一起盖掉。
    try:
        registry = load_json(registry_path, {"version": 1, "issues": {}}) or {"version": 1, "issues": {}}
        registry.setdefault("version", 1)
        registry.setdefault("issues", {})
        plan_text = plan_path.read_text(encoding="utf-8")
        new_plan, applied, blocked, registry = apply_to_plan(plan_text, registry, findings, date)
        report = build_report(
            date,
            meta,
            findings,
            applied,
            data.get("dismissed", []),
            data.get("notes", "") or "",
            len(pack.get("candidates", [])),
            warnings,
        )
        report_path = report_dir / f"聊天审查-{date}.md"
        plan_backup = _snapshot(plan_path)
        reg_backup = _snapshot(registry_path)
        cur_backup = _snapshot(cursor_path)
        report_backup = _snapshot(report_path)
        try:
            plan_path.write_text(new_plan, encoding="utf-8")
            ok, audit_out = run_audit()
            if not ok:
                raise ReviewError("plan_audit 未通过，已回滚计划表：\n" + audit_out.strip())

            report_dir.mkdir(parents=True, exist_ok=True)
            report_path.write_text(report, encoding="utf-8")

            save_json(registry_path, registry)

            if meta.get("window_size"):
                cur = {
                    "version": 1,
                    "chat": meta.get("chat"),
                    "last_local_id": meta["window_last_id"],
                    "last_time": (meta.get("window_end_epoch") or _last_epoch(pack)),
                    "updated_at": now_iso(),
                    "date": date,
                    "source": "chat_review_write",
                }
                save_json(cursor_path, cur)
        except BaseException:
            # C-51：计划表写出去之后任何一步失败（audit 超时/报告写不进/
            # registry 或游标写失败）都要把已落盘的四处一起还原，别留下
            # 「计划表有行、去重表没记」的半截状态。
            _restore(plan_path, plan_backup)
            _restore(registry_path, reg_backup)
            _restore(cursor_path, cur_backup)
            _restore(report_path, report_backup)
            raise
    finally:
        release_lock()

    print(
        f"WRITE date={date} findings={len(findings)} "
        f"new={sum(1 for a in applied if a['action'] == 'new')} "
        f"existing={sum(1 for a in applied if a['action'] == 'existing')} "
        f"overflow={len(blocked)} report={report_path} "
        f"plan_lines={len(new_plan.splitlines())} audit=OK"
    )
    for a in applied:
        print(f"  {a['fingerprint']} → {a['id']} ({a['action']}) {a.get('note','')}")
    if blocked:
        print("OVERFLOW " + ", ".join(b["fingerprint"] for b in blocked))
        return 3
    return 0


def _last_epoch(pack: dict) -> int:
    if pack.get("messages"):
        return int(pack["messages"][-1].get("epoch") or 0)
    return int((pack.get("meta") or {}).get("cursor_after", {}).get("last_time") or 0)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=time.strftime("%Y-%m-%d"))
    ap.add_argument("--findings", default=None)
    ap.add_argument("--evidence", default=None)
    ap.add_argument("--plan", default=str(PLAN))
    ap.add_argument("--report-dir", default=str(REPORT_DIR))
    ap.add_argument("--registry", default=str(REGISTRY))
    ap.add_argument("--cursor", default=str(CURSOR))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    if not DATE_RE.match(args.date):
        print(f"date 格式不对：{args.date}", file=sys.stderr)
        return 2
    base = STATE_DIR / args.date
    findings_path = Path(args.findings) if args.findings else base / "findings.json"
    evidence_path = Path(args.evidence) if args.evidence else base / "evidence.json"
    try:
        return apply(
            args.date,
            findings_path,
            evidence_path,
            Path(args.plan),
            Path(args.report_dir),
            Path(args.registry),
            Path(args.cursor),
            args.dry_run,
        )
    except ReviewError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
