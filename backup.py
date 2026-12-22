"""每天备份鲸鲸的数据（SQLite 用安全备份 API，文件直接复制）。

保留最近 7 天，超出的自动删除。
由计划任务 "WhaleAstrBot Backup" 每天 03:00 触发。
"""

import shutil
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")
ARCHIVE = ROOT / "backup" / "daily"
ALERT = ROOT / "ALERT.txt"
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
    # 桥接目录（G-2：2026-12-21 起已并入本仓库 bridge/，代码由 Git 管；
    # 本地备份继续整目录备一份，包含 bridge/state 等运行数据，1.2MB）。
    (Path(r"D:\whale-astrbot\bridge"), "bridge"),
]

# 2026-12-13（任务书 D6）：以前备份不含 AstrBot 配置和各插件 data，
# 换机器 / 恢复演练时插件状态全丢。注意 `backup/` 已在 .gitignore 里，
# 这份 cmd_config.json 里带 key，不会被提交。
SINGLE_FILES = [
    (ROOT / "AstrBot" / "data" / "cmd_config.json", "cmd_config.json"),
]
PLUGIN_DATA_ROOT = ROOT / "AstrBot" / "data" / "plugins"


def _alert(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] 每日备份失败：{msg}"
    try:
        # C-54：ALERT.txt 是多来源共用的，追加写，别覆盖 monitor/relay/git_backup 的告警。
        with ALERT.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print(f"ALERT {msg}")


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


def main() -> int:
    """备份到当天目录；任何一项失败就 ALERT+非零退出，且不删旧备份（C-54）。"""
    stamp = time.strftime("%Y%m%d")
    target = ARCHIVE / stamp
    work = ARCHIVE / f"{stamp}.tmp"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, exist_ok=True)

    ok = 0
    errors: list[str] = []
    for src in DB_FILES:
        if not src.exists():
            errors.append(f"{src.name} 不存在")
            print(f"  ERR {src.name}: 文件不存在")
            continue
        if backup_sqlite(src, work / src.name):
            ok += 1
            print(f"  OK {src.name}")
        else:
            errors.append(f"{src.name} 备份失败")

    for src_dir, name in COPY_DIRS:
        if not src_dir.exists():
            continue
        try:
            shutil.copytree(
                src_dir, work / name, dirs_exist_ok=True, symlinks=False
            )
            ok += 1
            print(f"  OK {name}/")
        except OSError as exc:
            errors.append(f"{name}/ 复制失败")
            print(f"  ERR {name}/: {exc}")

    # AstrBot 配置 + 各插件 data（D6）
    for src, name in SINGLE_FILES:
        if not src.is_file():
            continue
        try:
            dst = work / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            ok += 1
            print(f"  OK {name}")
        except OSError as exc:
            errors.append(f"{name} 复制失败")
            print(f"  ERR {name}: {exc}")

    if PLUGIN_DATA_ROOT.is_dir():
        for plugin_dir in sorted(PLUGIN_DATA_ROOT.iterdir()):
            data_dir = plugin_dir / "data"
            if not data_dir.is_dir():
                continue
            try:
                shutil.copytree(
                    data_dir,
                    work / "plugins" / plugin_dir.name,
                    dirs_exist_ok=True,
                    symlinks=False,
                )
                ok += 1
            except OSError as exc:
                errors.append(f"plugins/{plugin_dir.name} 复制失败")
                print(f"  ERR plugins/{plugin_dir.name}: {exc}")

    if errors:
        # 失败：不落成当天备份，也不删旧备份；保留上一份好的。
        shutil.rmtree(work, ignore_errors=True)
        _alert("；".join(errors)[:300])
        return 1

    # 成功：用临时目录 + 原子换名，避免写一半变成「当天备份」。
    old = ARCHIVE / f"{stamp}.old"
    try:
        if old.exists():
            shutil.rmtree(old, ignore_errors=True)
        if target.exists():
            target.rename(old)
        work.rename(target)
    except OSError as exc:
        if old.exists() and not target.exists():
            try:
                old.rename(target)
            except OSError:
                pass
        shutil.rmtree(work, ignore_errors=True)
        _alert(f"落盘失败：{exc}")
        return 1
    if old.exists():
        shutil.rmtree(old, ignore_errors=True)

    # 只有成功才清理旧备份（保留最近 KEEP_DAYS 天）
    keep = {
        time.strftime("%Y%m%d", time.localtime(time.time() - i * 86400))
        for i in range(KEEP_DAYS)
    }
    removed = 0
    for d in ARCHIVE.iterdir():
        if d.is_dir() and d.name.isdigit() and d.name not in keep:
            shutil.rmtree(d, ignore_errors=True)
            removed += 1

    size = sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
    print(
        f"[backup] {stamp}: {ok} 项，{size/1024/1024:.1f} MB，清理 {removed} 个旧备份"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

