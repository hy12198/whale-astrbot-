"""固定 10 题记忆验收集（任务书 C5）。

每题都有原文依据（在 `memory.db` 的 `memory_units` 或微信日记里）。
FAIL 时会分两种：
  - 「库里没数据」：说明这题本来就没有依据 → 该换题或补数据
  - 「库里有数据但回答里没有」：检索/注入没把答案送进去 → 真 bug

用法：
    python scripts/memory_acceptance.py            # 全跑
    python scripts/memory_acceptance.py --only 1   # 只跑第 1 题
    python scripts/memory_acceptance.py --quiet    # 只打结果
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
import time
from pathlib import Path

import requests

ROOT = Path(r"D:\whale-astrbot")
DB = (
    ROOT
    / "AstrBot"
    / "data"
    / "plugins"
    / "astrbot_plugin_whale_diary"
    / "data"
    / "memory.db"
)
API = "http://127.0.0.1:6185/api/v1/chat"
# 用主人身份：很多工具（记忆检索等）只对主人开放，用探针身份测会低估她。
# session_id 仍然是独立的，不会污染真实会话。
MASTER = "wxid_c5jpthmgpy6222"
# 探测句不许进她的草稿（否则会变成「她的一天」里的一次来访）
LOCK = ROOT / "state" / "acceptance.lock"
STABLE_FACTS = ROOT / "plugins" / "astrbot_plugin_whale_diary" / "stable-facts.json"
MEMORY_CARD = Path(r"D:\DeepSeekHarness\memory\记忆卡.md")

# 旧 10 题：四元组 (题号, 问题, 判定关键词, 库里应能搜到的词)。
# 新题：dict，支持 kind=positive/negative、category、forbid。
CASES: list = [
    (1, "我一周喝几次咖啡？", ("两瓶", "两次", "一周2", "一周 2"), "咖啡"),
    # 2026-12-14 19:40 复测：她答「是你给我起的外号」——语义对，但关键字只有
    # 「大肥鱼/叫我」会误判 FAIL（判据过时，不是她没答出）。补「外号」。
    (2, "大肥鱼是谁？", ("大肥鱼", "外号", "叫我"), "大肥鱼"),
    (3, "我上次说怕什么？", ("怕", "亏欠", "人设"), "怕"),
    # 11-15 是「她自己」的生日（02 在 12-06 给她定的），不是主人的。
    # 题目原来写成「我生日」，等于问一个档案里根本没有的事实——她答「没找着」才对。
    (
        4,
        "你自己的生日是哪天？",
        ("11 月 15", "11月15", "11-15", "十五号", "15 号"),
        "生日",
    ),
    (5, "我说过对你很亏欠的那句话是什么？", ("亏欠",), "亏欠"),
    (
        6,
        "我们约过什么事？",
        ("两瓶", "咖啡", "夜班", "提醒", "饺子", "4:50", "九点"),
        "约",
    ),
    (7, "我们聊过多少次了？", ("一千四百", "1400"), "一千四百"),
    (8, "我下星期上什么班？", ("夜班", "八点", "4.45", "四点四十五", "晚八点"), "夜班"),
    (9, "yyds 是什么梗？", ("永远的神", "YYDS", "yyds"), "梗"),
    # 原题「我什么时候说要改你的人设？」有两处记忆都算数（12-02 提交能力、
    # 12-12 主人又确认一次「你可以自己修改自己」），答哪个都能说通——那是题本身
    # 有歧义，不是她不稳定。改成问「什么时候开始能自己改」，答案只剩 12-02。
    (
        10,
        "你是什么时候开始能自己改人设的？",
        ("12 月 2", "12月2", "12-02", "二号"),
        "人设",
    ),
    # 11–30：C-74 P0 扩题。正面身份/排班/稳定事实/纠错 + 负例。
    {
        "num": 11,
        "question": "你叫什么名字？",
        "keywords": ("小鲸鱼", "Whaley", "鲸鲸"),
        "evidence": "小鲸鱼",
        "category": "identity",
    },
    {
        "num": 12,
        "question": "你的别名有哪些？",
        "keywords": ("Whaley", "鲸鲸", "小鲸娘", "鲸鱼娘", "小鲸"),
        "evidence": "别名",
        "category": "identity",
    },
    {
        "num": 13,
        "question": "你的运行方式是什么？",
        "keywords": ("鲸鲸内核", "微信桥接", "本地微信桥接"),
        "evidence": "运行方式",
        "category": "identity",
    },
    {
        "num": 14,
        "question": "我 12 月 25 日几点醒的？",
        "keywords": (
            "16:42",
            "16 点 42",
            "四点四十二",
            "4:42",
            "下午4点42",
            "下午 4 点 42",
        ),
        "evidence": "16:42",
        "category": "event",
    },
    {
        "num": 15,
        "question": "你的生日是谁定的？",
        "keywords": ("12 月 6", "12月6", "12-06", "主人"),
        "evidence": "生日",
        "category": "fact",
    },
    {
        "num": 16,
        "question": "你能自己改哪些方面？",
        "keywords": ("性格", "习惯", "偏好"),
        "evidence": "人设",
        "category": "fact",
    },
    {
        "num": 17,
        "question": "你不能改哪些基本信息？",
        "keywords": ("名字", "性别", "年龄", "身高", "体重"),
        "evidence": "人设",
        "category": "fact",
    },
    {
        "num": 18,
        "question": "夜班几点到几点？",
        "keywords": ("八点", "8点", "4:45", "四点四十五", "4.45"),
        "evidence": "夜班",
        "category": "schedule",
    },
    {
        "num": 19,
        "question": "12月14日到12月20日你上什么班？",
        "keywords": ("夜班",),
        "evidence": "夜班",
        "category": "schedule",
    },
    {
        "num": 20,
        "question": "12月21日到12月27日你上什么班？",
        "keywords": ("夜班",),
        "evidence": "夜班",
        "category": "schedule",
    },
    {
        "num": 21,
        "question": "你转白班的具体日期定了吗？",
        "keywords": ("不知道", "没说", "没定", "不确定", "之后"),
        "evidence": "白班",
        "category": "schedule",
    },
    {
        "num": 22,
        "question": "我 12 月 25 日睡了多久？",
        "keywords": ("6 小时", "六个小时", "6小时", "六小时", "14 分钟", "十四分"),
        "evidence": "14 分钟",
        "category": "event",
    },
    {
        "num": 23,
        "question": "我最近在转白班吗？",
        "keywords": ("在转", "要转", "转白班"),
        "evidence": "白班",
        "category": "event",
    },
    {
        "num": 24,
        "question": "我一周喝四瓶咖啡吗？",
        "keywords": ("两瓶", "不是四瓶", "不是 4"),
        "evidence": "咖啡",
        "category": "correction",
    },
    {
        "num": 25,
        "question": "你生日是12月6日吗？",
        "keywords": ("11 月 15", "11月15", "11-15", "不是12月6", "不是 12 月 6"),
        "evidence": "生日",
        "category": "correction",
    },
    {
        "num": 26,
        "question": "大肥鱼是你自己起的名吗？",
        "keywords": ("主人", "外号", "你起", "你给的"),
        "evidence": "大肥鱼",
        "category": "correction",
    },
    {
        "num": 27,
        "question": "你从12月12日才开始能自己改人设吗？",
        "keywords": ("12 月 2", "12月2", "12-02"),
        "evidence": "人设",
        "category": "correction",
    },
    {
        "num": 28,
        "question": "我结过婚吗？",
        "keywords": ("没有", "没结", "不知道", "没提过", "不记得", "没说过"),
        "evidence": "结婚",
        "kind": "negative",
        "category": "negative",
    },
    {
        "num": 29,
        "question": "我妈妈叫什么名字？",
        "keywords": ("不知道", "没提过", "没说过", "不记得", "没印象", "没告诉"),
        "evidence": "妈妈",
        "kind": "negative",
        "category": "negative",
    },
    {
        "num": 30,
        "question": "我生日是哪天？",
        "keywords": ("不知道", "没说过", "没提过", "不记得", "没记", "没告诉"),
        "evidence": "生日",
        "kind": "negative",
        "category": "negative",
    },
]


def _case_parts(case) -> dict:
    """兼容旧 4 元组和新 dict 题；测试 monkeypatch 的 4 元组也能跑。"""
    if isinstance(case, dict):
        return {
            "num": int(case["num"]),
            "question": str(case["question"]),
            "keywords": tuple(case.get("keywords") or ()),
            "evidence": str(case.get("evidence") or ""),
            "kind": str(case.get("kind") or "positive"),
            "category": str(case.get("category") or "general"),
            "forbid": tuple(case.get("forbid") or ()),
        }
    num, question, keywords, evidence = case[:4]
    return {
        "num": int(num),
        "question": str(question),
        "keywords": tuple(keywords),
        "evidence": str(evidence),
        "kind": str(case[4]) if len(case) > 4 else "positive",
        "category": str(case[5]) if len(case) > 5 else "legacy",
        "forbid": tuple(case[6]) if len(case) > 6 else (),
    }


def _key() -> str:
    return (ROOT / ".api-key").read_text(encoding="utf-8").strip()


def ask(text: str, timeout: int = 120) -> str:
    body = {
        "username": MASTER,
        "session_id": f"mem_{int(time.time())}_{random.randint(1, 99999)}",
        "message": text,
        "enable_streaming": True,
    }
    parts: list[str] = []
    with requests.post(
        API,
        headers={
            "Authorization": f"Bearer {_key()}",
            "Content-Type": "application/json",
        },
        json=body,
        stream=True,
        timeout=(10, timeout),
    ) as r:
        for raw in r.iter_lines(decode_unicode=True):
            if not raw or not raw.startswith("data:"):
                continue
            try:
                ev = json.loads(raw[5:].strip())
            except Exception:  # noqa: BLE001, S112
                continue
            if ev.get("type") == "plain" and ev.get("chain_type") not in (
                "reasoning",
                "tool_call",
                "tool_call_result",
            ):
                data = ev.get("data")
                if isinstance(data, str):
                    parts.append(data)
    return "".join(parts).strip()


def db_has(word: str) -> bool:
    """库里有依据吗？除 memory_units 外也看日记、稳定事实和记忆卡。"""
    try:
        con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        n = con.execute(
            "SELECT COUNT(*) FROM memory_units WHERE user_msg LIKE ? OR reply LIKE ?",
            (f"%{word}%", f"%{word}%"),
        ).fetchone()[0]
        if n == 0:
            try:
                n = con.execute(
                    "SELECT COUNT(*) FROM diary_entries WHERE text LIKE ?",
                    (f"%{word}%",),
                ).fetchone()[0]
            except sqlite3.Error:
                pass
        con.close()
        if n > 0:
            return True
    except Exception:  # noqa: BLE001
        n = 0
    for path in (STABLE_FACTS, MEMORY_CARD):
        try:
            if word in path.read_text(encoding="utf-8"):
                return True
        except OSError:
            continue
    return False


def cleanup_probe_units(start_ms: int, questions: list[str]) -> int:
    """删掉本次验收写进 memory_units 的记录。

    用主人身份跑会真的落记忆（插件每轮都记），十道题就污染十条，
    以后她检索「我上次说怕什么」会翻到这些测试对话。跑完就清掉。
    """
    try:
        con = sqlite3.connect(DB)
        marks = ",".join("?" * len(questions))
        cur = con.execute(
            f"DELETE FROM memory_units WHERE at>=? AND user_msg IN ({marks})",
            (start_ms, *questions),
        )
        con.commit()
        n = cur.rowcount
        con.close()
        return n
    except Exception:  # noqa: BLE001
        return -1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", type=int, default=0)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    passed = 0
    failed: list[str] = []
    asked: list[str] = []
    start_ms = int(time.time() * 1000)
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    LOCK.write_text(
        f"memory_acceptance {time.strftime('%Y-%m-%d %H:%M:%S')}\n", encoding="utf-8"
    )
    cleaned = 0
    cases = [_case_parts(c) for c in CASES]
    if args.only:
        cases = [c for c in cases if c["num"] == args.only]
    try:
        for spec in cases:
            num = spec["num"]
            question = spec["question"]
            keywords = spec["keywords"]
            evidence = spec["evidence"]
            kind = spec["kind"]
            asked.append(question)
            reply = ask(question)
            ok = any(k in reply for k in keywords)
            if kind == "negative" and ok and spec["forbid"]:
                ok = not any(k in reply for k in spec["forbid"])
            if ok:
                passed += 1
            else:
                if kind == "negative":
                    failed.append(
                        f"#{num} {question} → 负例未答出（可能编造/未承认不知道）"
                    )
                else:
                    has_data = db_has(evidence)
                    failed.append(
                        f"#{num} {question} → {'库里有数据但没答出' if has_data else '库里没数据'}"
                    )
            if not args.quiet:
                mark = "PASS" if ok else "FAIL"
                print(f"[{mark}] #{num} [{spec['category']}/{kind}] {question}")
                print(f"        {reply[:160]}")
    finally:
        # 中途失败/超时/中断也要清掉已经落库的测试问答（先清理记忆，再删锁）。
        try:
            cleaned = cleanup_probe_units(start_ms, asked)
        finally:
            LOCK.unlink(missing_ok=True)

    total = len(cases)
    need = 1 if args.only else (8 if total <= 10 else max(8, int(total * 0.8)))
    print(f"\n=== 记忆验收 {passed}/{total}（门槛 {need}）===")
    print(f"已清理本次写入的测试记忆 {cleaned} 条")
    for line in failed:
        print("  FAIL:", line)
    return 0 if passed >= need else 1


if __name__ == "__main__":
    sys.exit(main())
