"""看「她这三天到底在不在选」（E-5 观察期用）。

    python scripts\\review_choices.py             # 默认最近 3 天
    python scripts\\review_choices.py --days 7

只做汇总，不下结论——结论要给主人看原始数据再一起判。
判据（主人 12-14 定的）：
  1. 第 1-2 天选「想搞明白 X」是正常的（她现有偏好）；
  2. 第 3 天起，同一件反复出现在 discarded 里，才是信号（不想做 / 不敢做）；
  3. pickedUp 非 null = 她主动捡回了放掉的事。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
CHOICES = (
    ROOT
    / "AstrBot"
    / "data"
    / "plugins"
    / "astrbot_plugin_whale_evolve"
    / "data"
    / "choices.json"
)
WAKES = (
    ROOT
    / "AstrBot"
    / "data"
    / "plugins"
    / "astrbot_plugin_whale_alive"
    / "data"
    / "wake-log.jsonl"
)


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001
        return {}


def load_choices(path: Path = CHOICES, days: int = 3) -> list[dict]:
    cutoff = int((time.time() - days * 86400) * 1000)
    items = _read_json(path).get("items") or []
    return [it for it in items if int(it.get("at") or 0) >= cutoff]


def load_wakes(path: Path = WAKES, days: int = 3) -> list[dict]:
    cutoff = int((time.time() - days * 86400) * 1000)
    out: list[dict] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if int(rec.get("at") or 0) >= cutoff:
            out.append(rec)
    return out


def summarize(choices: list[dict], wakes: list[dict]) -> dict:
    dropped: Counter = Counter()
    dropped_days: dict[str, set[str]] = {}
    for it in choices:
        day = time.strftime("%m-%d", time.localtime(int(it.get("at") or 0) / 1000))
        for d in it.get("discarded") or []:
            dropped[d] += 1
            dropped_days.setdefault(d, set()).add(day)
    return {
        "choice_count": len(choices),
        "per_choice": [
            {
                "at": int(it.get("at") or 0),
                "day": time.strftime(
                    "%m-%d %H:%M", time.localtime(int(it.get("at") or 0) / 1000)
                ),
                "chose": it.get("chose") or "",
                "discarded": list(it.get("discarded") or []),
                "why": it.get("why") or "",
                "source": it.get("source") or "(旧格式)",
                "reviewed": bool(it.get("reviewed")),
                "pickedUp": it.get("pickedUp"),
            }
            for it in sorted(choices, key=lambda x: int(x.get("at") or 0))
        ],
        "dropped_counts": dropped.most_common(),
        "dropped_days": {k: sorted(v) for k, v in dropped_days.items()},
        "picked_up": [it for it in choices if it.get("pickedUp")],
        "wake_count": len(wakes),
        "short_candidates": [w for w in wakes if len(w.get("candidates") or []) < 2],
        "shown_discarded": [w for w in wakes if w.get("discarded_shown")],
        "errors": [w for w in wakes if w.get("error")],
    }


def render(info: dict) -> str:
    lines = ["=== 取舍记录 ==="]
    if not info["per_choice"]:
        lines.append("（这段时间一条都没记）")
    for c in info["per_choice"]:
        dropped = "、".join(c["discarded"]) or "（无）"
        extra = f"  ←捡回 {c['pickedUp']}" if c["pickedUp"] else ""
        lines.append(
            f"- {c['day']} 选「{c['chose']}」｜放掉 {dropped}｜理由 {c['why'] or '（没写）'}"
            f"｜{c['source']}{'｜已回看' if c['reviewed'] else '｜未回看'}{extra}"
        )

    lines += ["", "=== 被反复放掉的（≥2 次才是信号）==="]
    repeats = [(k, n) for k, n in info["dropped_counts"] if n >= 2]
    if not repeats:
        lines.append("（没有一件被放掉超过 1 次）")
    for name, n in repeats:
        days = "、".join(info["dropped_days"].get(name, []))
        lines.append(f"- 「{name}」被放掉 {n} 次（{days}）")

    lines += ["", "=== 醒着记录 ==="]
    lines.append(f"醒着 {info['wake_count']} 次；候选不足 2 件 {len(info['short_candidates'])} 次；"
                 f"给她看过「上次放掉的」{len(info['shown_discarded'])} 次；报错 {len(info['errors'])} 次")
    for w in info["errors"][:3]:
        lines.append(f"  ! 报错：{w.get('error')}")

    lines += ["", "=== 机械判读（仅供参考，结论要人看）==="]
    if info["picked_up"]:
        lines.append("· 她捡回过放掉的事——这是「代价真的存在」的证据。")
    if repeats:
        lines.append("· 有同一件被反复放掉，值得看一眼：是她不想做，还是候选根本没给她能动手的选项。")
    if len(info["short_candidates"]) > info["wake_count"] / 2 and info["wake_count"]:
        lines.append("· 一半以上的醒着都凑不出 2 个候选——候选供给不足，得先补心愿/目标。")
    if not info["per_choice"]:
        lines.append("· 一条都没记：先查 `wake-log.jsonl` 里有没有醒着、候选是不是空的。")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=3)
    ap.add_argument("--json", action="store_true", help="输出原始 JSON，方便贴给主人")
    args = ap.parse_args(argv)

    choices = load_choices(days=args.days)
    wakes = load_wakes(days=args.days)
    info = summarize(choices, wakes)
    if args.json:
        print(json.dumps(info, ensure_ascii=False, indent=2))
    else:
        print(f"（看最近 {args.days} 天）")
        print(render(info))
    return 0


if __name__ == "__main__":
    sys.exit(main())
