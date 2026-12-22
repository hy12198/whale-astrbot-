"""plan_audit 的 C-54 修复：带后缀 ID、ISO 到期、只归档 §4、失败回滚、正文行数。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")


def _load():
    spec = importlib.util.spec_from_file_location(
        "plan_audit_under_test", ROOT / "scripts" / "plan_audit.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _setup(tmp_path, monkeypatch, plan_text: str, today: str = "2027-01-02"):
    mod = _load()
    plan = tmp_path / "工作计划.md"
    archive = tmp_path / "计划归档.md"
    plan.write_text(plan_text, encoding="utf-8")
    archive.write_text(
        "# 计划归档\n\n## 2026-12\n\n| ID | 一句话 | 闭环日 | 证据 |\n|---|---|---|---|\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "PLAN", plan)
    monkeypatch.setattr(mod, "ARCHIVE", archive)
    monkeypatch.setattr(mod, "today", lambda: today)
    return mod, plan, archive


def test_ids_with_suffix_and_trailing_status_are_parsed():
    mod = _load()
    text = (
        "## 1 · 待做（按优先级）\n\n"
        "| ID | 目标 | 依据 | 验收命令 | 状态 |\n"
        "|---|---|---|---|---|\n"
        "| D4-v | 发图她能描述 | 本轮 | 真机 | 已闭环 2026-12-14 00:52（真机：过） |\n"
        "| M-1a | #4 生日 | x | y | 已闭环 |\n"
    )
    info = mod.parse(text)
    assert info["ids"] == {"D4-v": 1, "M-1a": 1}
    assert {r["id"]: r["status"] for r in info["open"]} == {
        "D4-v": "已闭环",
        "M-1a": "已闭环",
    }


def test_due_dates_are_compared_as_dates(tmp_path, monkeypatch, capsys):
    text = (
        "## 4 · 冷却中（已闭环，到期进归档）\n\n"
        "| ID | 一句话 | 闭环日 | 到期 |\n"
        "|---|---|---|---|\n"
        "| A-1 | due today | 2026-12-20 | 2026-12-31 |\n"
        "| A-2 | near | 2026-12-20 | 2027-01-01 |\n"
        "| A-3 | far | 2026-12-20 | 2027-01-10 |\n"
        "| A-4 | manual | 2026-12-20 | 主表闭环 |\n"
    )
    mod, _plan, _archive = _setup(tmp_path, monkeypatch, text, today="2026-12-31")
    assert mod.check() == 0
    out = capsys.readouterr().out
    assert "该归档 1 条：A-1" in out
    assert "3 天内到期 1 条：A-2" in out
    assert "主表闭环占位 1" in out


def test_invalid_due_date_is_an_error(tmp_path, monkeypatch, capsys):
    text = (
        "## 4 · 冷却中（已闭环，到期进归档）\n\n"
        "| ID | 一句话 | 闭环日 | 到期 |\n"
        "|---|---|---|---|\n"
        "| A-1 | bad | 2026-12-20 | 尽快 |\n"
    )
    mod, _plan, _archive = _setup(tmp_path, monkeypatch, text)
    assert mod.check() == 1
    assert "冷却到期不是日期" in capsys.readouterr().out


def test_apply_only_moves_section4_and_uses_due_month(tmp_path, monkeypatch, capsys):
    text = (
        "## 1 · 待做（按优先级）\n\n"
        "| ID | 目标 | 依据 | 验收命令 | 状态 |\n"
        "|---|---|---|---|---|\n"
        "| D-1 | main row | x | y | 已闭环 |\n"
        "\n## 4 · 冷却中（已闭环，到期进归档）\n\n"
        "| ID | 一句话 | 闭环日 | 到期 |\n"
        "|---|---|---|---|\n"
        "| A-1 | old | 2027-12-20 | 2027-12-30 |\n"
        "| B-1 | future | 2027-12-20 | 2028-02-01 |\n"
    )
    mod, plan, archive = _setup(tmp_path, monkeypatch, text, today="2028-01-02")
    assert mod.apply() == 0
    plan_text = plan.read_text(encoding="utf-8")
    archive_text = archive.read_text(encoding="utf-8")
    assert "| D-1 |" in plan_text
    assert "| A-1 |" not in plan_text
    assert "| B-1 |" in plan_text
    assert "| A-1 | old | 2027-12-20 | 主表冷却到期 |" in archive_text
    assert "## 2027-12" in archive_text
    assert "archived:" in capsys.readouterr().out


def test_apply_refuses_when_check_has_errors(tmp_path, monkeypatch, capsys):
    text = (
        "## 1 · 待做（按优先级）\n\n"
        "| ID | 目标 | 依据 | 验收命令 | 状态 |\n"
        "|---|---|---|---|---|\n"
        "| A-1 | dup | x | y | 已闭环 |\n"
        "\n## 4 · 冷却中（已闭环，到期进归档）\n\n"
        "| ID | 一句话 | 闭环日 | 到期 |\n"
        "|---|---|---|---|\n"
        "| A-1 | old | 2026-12-20 | 2026-12-30 |\n"
    )
    mod, plan, archive = _setup(tmp_path, monkeypatch, text)
    before_plan = plan.read_bytes()
    before_archive = archive.read_bytes()
    assert mod.apply() == 1
    assert plan.read_bytes() == before_plan
    assert archive.read_bytes() == before_archive
    assert "ID 重复" in capsys.readouterr().out


def test_apply_restores_plan_when_archive_write_fails(tmp_path, monkeypatch, capsys):
    text = (
        "## 4 · 冷却中（已闭环，到期进归档）\n\n"
        "| ID | 一句话 | 闭环日 | 到期 |\n"
        "|---|---|---|---|\n"
        "| A-1 | old | 2026-12-20 | 2026-12-30 |\n"
    )
    mod, plan, archive = _setup(tmp_path, monkeypatch, text)
    before_plan = plan.read_bytes()
    before_archive = archive.read_bytes()
    real = mod._atomic_write

    def fake(path, text_):
        if path == mod.ARCHIVE:
            raise OSError("disk full")
        return real(path, text_)

    monkeypatch.setattr(mod, "_atomic_write", fake)
    assert mod.apply() == 1
    assert plan.read_bytes() == before_plan
    assert archive.read_bytes() == before_archive
    assert "已回滚" in capsys.readouterr().out
    assert not list(tmp_path.glob("*.tmp"))


def test_manual_due_is_not_auto_archived(tmp_path, monkeypatch, capsys):
    text = (
        "## 4 · 冷却中（已闭环，到期进归档）\n\n"
        "| ID | 一句话 | 闭环日 | 到期 |\n"
        "|---|---|---|---|\n"
        "| M-1a | manual | 2026-12-20 | 主表闭环 |\n"
    )
    mod, plan, _archive = _setup(tmp_path, monkeypatch, text)
    before = plan.read_bytes()
    assert mod.check() == 0
    assert mod.apply() == 0
    assert plan.read_bytes() == before
    assert "没有到期的条目" in capsys.readouterr().out


def test_line_cap_ignores_doc_map_and_history(tmp_path, monkeypatch):
    text = (
        "## 1 · 待做（按优先级）\n\n"
        "| ID | 目标 | 依据 | 验收命令 | 状态 |\n"
        "|---|---|---|---|---|\n"
        "| D-1 | one | x | y | 已闭环 |\n"
        "\n## 5 · 文档地图（只读，不进主表）\n\n"
        + "".join(f"| doc{i} | 用途{i} |\n" for i in range(40))
    )
    mod, _plan, _archive = _setup(tmp_path, monkeypatch, text)
    monkeypatch.setattr(mod, "MAX_LINES", 8)
    info = mod.parse(text)
    assert info["body_lines"] == 6  # 到 §5 标题之前；文档地图不算
    assert mod.check() == 0  # 40 行文档地图不会把正文顶爆


def test_completed_more_than_pending_warns(tmp_path, monkeypatch, capsys):
    text = (
        "## 1 · 待做（按优先级）\n\n"
        "| ID | 目标 | 依据 | 验收命令 | 状态 |\n"
        "|---|---|---|---|---|\n"
        "| A-1 | done | x | y | 已闭环 |\n"
        "| A-2 | done | x | y | 已闭环 |\n"
        "| A-3 | todo | x | y | 待做 |\n"
    )
    mod, _plan, _archive = _setup(tmp_path, monkeypatch, text)
    assert mod.check() == 0
    assert "已闭环 2 条 > 未闭环 1 条" in capsys.readouterr().out
