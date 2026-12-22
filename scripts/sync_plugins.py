"""把 `plugins/` 同步到 `AstrBot/data/plugins/`（2026-12-13 审计 P1-4）。

两份插件目录内容必须一致，但改 `plugins/` 不重装就不生效、反过来改
`data/plugins/` 会被下次安装覆盖。这个脚本让「改一份 → 一条命令同步」成立。

用法：
    python scripts/sync_plugins.py            # 同步全部，打印差异
    python scripts/sync_plugins.py --check    # 只检查，不写（CI 用）
    python scripts/sync_plugins.py --only astrbot_plugin_whale_diary
    python scripts/sync_plugins.py --prune    # 再删掉目标里源已不存在的文件/插件代码

C-54（audit-ops P3-1）：
  - plan() 也反查目标目录，目标残留文件和已退役插件会被 --check 报出来；
  - --check / --only 不存在 / 有残留未 --prune 都返回非零；
  - 覆盖/删除前备份到 state/sync-backups/，中途失败按备份回滚，不留半同步；
  - 只清代码（跳过 data/、memory.db 等运行时产物），插件数据不删。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
SRC = ROOT / "plugins"
DST = ROOT / "AstrBot" / "data" / "plugins"
BACKUP_ROOT = ROOT / "state" / "sync-backups"


def digest(path: Path) -> str:
    h = hashlib.md5()
    h.update(path.read_bytes())
    return h.hexdigest()


def files_of(plugin: Path) -> dict[str, Path]:
    """插件目录下的可同步文件（跳过缓存和运行时产物）。"""
    out: dict[str, Path] = {}
    for p in plugin.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(plugin).as_posix()
        if "__pycache__" in rel or rel.endswith((".pyc", ".pyo")):
            continue
        # 运行时产物不进插件目录（审计 P1-2 的 0 字节 memory.db 就这类坑）
        if rel in ("memory.db",) or rel.startswith("data/"):
            continue
        out[rel] = p
    return out


def _names(only: str = "") -> list[str]:
    src_names = {p.name for p in SRC.iterdir() if p.is_dir()}
    dst_names = {p.name for p in DST.iterdir() if p.is_dir()}
    if only:
        if only not in src_names and only not in dst_names:
            raise KeyError(f"未知插件：{only}")
        return [only]
    return sorted(src_names | dst_names)


def plan(only: str = "") -> list[dict]:
    """返回每个插件的动作：new / update / prune / orphan / same。

    changed = 源里有、目标缺失或内容不同的文件（要复制）
    stale   = 目标里有、源里没有的文件（只在 --prune 时删除）
    orphan  = 目标有整个插件目录、源里已经没有（只删代码，运行时数据保留）
    """
    rows: list[dict] = []
    for name in _names(only):
        src_dir = SRC / name
        dst_dir = DST / name
        if not src_dir.is_dir():
            stale = sorted(files_of(dst_dir))
            if stale:
                rows.append(
                    {"name": name, "action": "orphan", "changed": [], "stale": stale}
                )
            continue
        src_files = files_of(src_dir)
        if not dst_dir.exists():
            rows.append(
                {
                    "name": name,
                    "action": "new",
                    "changed": sorted(src_files),
                    "stale": [],
                }
            )
            continue
        dst_files = files_of(dst_dir)
        changed = sorted(
            rel
            for rel, src in src_files.items()
            if rel not in dst_files or digest(src) != digest(dst_files[rel])
        )
        stale = sorted(rel for rel in dst_files if rel not in src_files)
        if changed:
            action = "update"
        elif stale:
            action = "prune"
        else:
            action = "same"
        rows.append(
            {"name": name, "action": action, "changed": changed, "stale": stale}
        )
    return rows


def _copy_over(src: Path, target: Path) -> None:
    """先写临时文件再替换，避免目标出现半截文件。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f"{target.name}.{os.getpid()}.sync-tmp")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, target)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _backup(target: Path, backup_dir: Path, name: str, rel: str) -> Path | None:
    if not target.exists():
        return None
    bp = backup_dir / name / rel
    bp.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(target, bp)
    return bp


def _restore(rec: dict) -> None:
    target: Path = rec["target"]
    backup: Path | None = rec["backup"]
    if backup is not None:
        _copy_over(backup, target)
    elif rec["kind"] == "copy":
        # 原来没有、这次新建的，回滚时删掉
        try:
            target.unlink()
        except FileNotFoundError:
            pass


def sync(rows: list[dict], prune: bool = False) -> int:
    """执行复制（--prune 时也删残留）；任一步失败都按备份回滚。"""
    ops: list[tuple[str, str, str]] = []
    for row in rows:
        name = row["name"]
        if row["action"] == "orphan":
            if prune:
                for rel in row["stale"]:
                    ops.append(("delete", name, rel))
            continue
        for rel in row["changed"]:
            ops.append(("copy", name, rel))
        if prune:
            for rel in row["stale"]:
                ops.append(("delete", name, rel))

    prepared: list[dict] = []
    backup_dir = BACKUP_ROOT / time.strftime("%Y%m%d-%H%M%S")
    for kind, name, rel in ops:
        target = DST / name / rel
        if kind == "delete" and not target.is_file():
            continue  # 计划后已被别人删了
        src = SRC / name / rel if kind == "copy" else None
        if src is not None and not src.is_file():
            raise OSError(f"源文件不见了：{src}")
        prepared.append(
            {
                "kind": kind,
                "name": name,
                "rel": rel,
                "src": src,
                "target": target,
                "backup": _backup(target, backup_dir, name, rel)
                if target.exists()
                else None,
            }
        )

    applied: list[dict] = []
    try:
        for rec in prepared:
            if rec["kind"] == "copy":
                _copy_over(rec["src"], rec["target"])
            else:
                rec["target"].unlink()
            applied.append(rec)
    except Exception:
        for rec in reversed(applied):
            try:
                _restore(rec)
            except OSError:
                pass
        raise
    if prepared and backup_dir.exists():
        print(f"备份在 {backup_dir}")
    return len(applied)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--only", default="")
    parser.add_argument("--prune", action="store_true")
    args = parser.parse_args(argv)

    if not SRC.is_dir() or not DST.is_dir():
        print(f"目录不存在：{SRC} / {DST}")
        return 2

    try:
        rows = plan(args.only)
    except KeyError as exc:
        print(exc.args[0])
        return 2

    changed = [r for r in rows if r["action"] != "same"]
    for row in changed:
        bits = []
        if row["changed"]:
            bits.append(f"源更新 {len(row['changed'])} 个文件")
        if row["stale"]:
            bits.append(f"目标残留 {len(row['stale'])} 个文件")
        detail = "、".join(bits)
        print(f"{row['action']:7} {row['name']}: {detail}")
        if row["stale"] and not row["changed"]:
            print(f"        残留：{', '.join(row['stale'][:5])}")

    if not changed:
        print(f"全部一致（{len(rows)} 个插件）")
        return 0
    if args.check:
        print(f"有 {len(changed)} 个插件需要同步")
        return 1

    try:
        written = sync(rows, prune=args.prune)
    except Exception as exc:  # noqa: BLE001
        print(f"同步失败，已回滚：{exc}")
        return 1

    # 不带 --prune 时残留不会删；同步完再检查一次，别假报成功。
    try:
        remaining = [r for r in plan(args.only) if r["action"] != "same"]
    except KeyError as exc:
        print(exc.args[0])
        return 2
    if remaining:
        print(
            f"已写 {written} 个文件，但目标仍有 {len(remaining)} 个插件/文件残留；"
            "加 --prune 才会清理（备份到 state/sync-backups/）"
        )
        return 1
    print(f"已同步 {written} 个文件（{len(changed)} 个插件）")
    if any(r["changed"] for r in rows):
        print("提示：如果 AstrBot 正在运行，重启后才会加载新插件代码。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
