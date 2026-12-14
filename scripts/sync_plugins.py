"""把 `plugins/` 同步到 `AstrBot/data/plugins/`（2026-12-13 审计 P1-4）。

两份插件目录内容必须一致，但改 `plugins/` 不重装就不生效、反过来改
`data/plugins/` 会被下次安装覆盖。这个脚本让「改一份 → 一条命令同步」成立。

用法：
    python scripts/sync_plugins.py            # 同步全部，打印差异
    python scripts/sync_plugins.py --check    # 只检查，不写（CI 用）
    python scripts/sync_plugins.py --only astrbot_plugin_whale_diary
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
SRC = ROOT / "plugins"
DST = ROOT / "AstrBot" / "data" / "plugins"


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


def plan(only: str = "") -> list[tuple[str, str, list[str]]]:
    """返回 [(插件名, 动作, [文件列表])]，动作 = new / update / same。"""
    rows: list[tuple[str, str, list[str]]] = []
    for plugin in sorted(SRC.iterdir()):
        if not plugin.is_dir():
            continue
        if only and plugin.name != only:
            continue
        src_files = files_of(plugin)
        dst_dir = DST / plugin.name
        if not dst_dir.exists():
            rows.append((plugin.name, "new", sorted(src_files)))
            continue
        changed = [
            rel
            for rel, src in src_files.items()
            if not (dst_dir / rel).exists() or digest(src) != digest(dst_dir / rel)
        ]
        rows.append((plugin.name, "update" if changed else "same", changed))
    return rows


def sync(rows: list[tuple[str, str, list[str]]]) -> int:
    written = 0
    for name, action, files in rows:
        if action == "same":
            continue
        src_dir = SRC / name
        dst_dir = DST / name
        for rel in files:
            target = dst_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_dir / rel, target)
            written += 1
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--only", default="")
    args = parser.parse_args(argv)

    if not SRC.is_dir() or not DST.is_dir():
        print(f"目录不存在：{SRC} / {DST}")
        return 2

    rows = plan(args.only)
    changed = [r for r in rows if r[1] != "same"]
    for name, action, files in rows:
        if action == "same":
            continue
        print(f"{action:7} {name}: {len(files)} 个文件 -> {', '.join(files[:5])}")

    if not changed:
        print(f"全部一致（{len(rows)} 个插件）")
        return 0
    if args.check:
        print(f"有 {len(changed)} 个插件需要同步")
        return 1
    written = sync(rows)
    print(f"已同步 {written} 个文件（{len(changed)} 个插件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
