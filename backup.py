"""每天备份鲸鲸的数据（SQLite 用安全备份 API，文件直接复制）。

保留最近 7 天，超出的自动删除。
由计划任务 "WhaleAstrBot Backup" 每天 03:00 触发。
"""

import shutil
import sqlite3
import time
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
ARCHIVE = ROOT / "backup" / "daily"
KEEP_DAYS = 7

# SQLite 库：用 backup API，运行中的库也能安全备份
DB_FILES = [
    ROOT / "AstrBot" / "data" / "data_v4.db",
    ROOT
    / "AstrBot"
    / "data"
    / "plugins"
    / "astrbot_plugin_whale_diary"
    / "data"
    / "memory.db",
]

# 普通文件/目录：直接复制
COPY_DIRS = [
    (ROOT / "state", "state"),
    (ROOT / "memory", "memory"),
    (Path(r"D:\DeepSeekHarness\memory"), "xingxi"),
]


def backup_sqlite(src: Path, dst: Path) -> bool:
    if not src.exists():
        return False
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
        out = sqlite3.connect(dst)
        with out:
            con.backup(out)
        out.close()
        con.close()
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  ERR {src.name}: {exc}")
        return False


def main() -> None:
    stamp = time.strftime("%Y%m%d")
    target = ARCHIVE / stamp
    target.mkdir(parents=True, exist_ok=True)

    ok = 0
    for src in DB_FILES:
        if backup_sqlite(src, target / src.name):
            ok += 1
            print(f"  OK {src.name}")

    for src_dir, name in COPY_DIRS:
        if not src_dir.exists():
            continue
        try:
            shutil.copytree(
                src_dir, target / name, dirs_exist_ok=True, symlinks=False
            )
            ok += 1
            print(f"  OK {name}/")
        except OSError as exc:
            print(f"  ERR {name}/: {exc}")

    # 清理旧备份
    keep = {time.strftime("%Y%m%d", time.localtime(time.time() - i * 86400)) for i in range(KEEP_DAYS)}
    removed = 0
    for d in ARCHIVE.iterdir():
        if d.is_dir() and d.name.isdigit() and d.name not in keep:
            shutil.rmtree(d, ignore_errors=True)
            removed += 1

    size = sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
    print(
        f"[backup] {stamp}: {ok} 项，{size/1024/1024:.1f} MB，清理 {removed} 个旧备份"
    )


if __name__ == "__main__":
    main()

