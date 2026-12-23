"""鲸鲸表情包插件：把旧家 162 张表情包的使用方式交给模型。

2026-12-23 C-70/C-71 起：
- 发送规则改为在情绪文件夹里精确点名，不再从文件夹随机抽：
  `[[sticker:情绪/文件名]]`；只有单图文件夹可以省略文件名。
- 改名用内置 `sticker_rename`，同时更新 .auto-index.json、
  .hash-cache.json、.whale-presets-v1.json；旧的临时改名工具不再使用。
- `sticker_catalog` 按当前情绪或指定情绪列出文件名（文件名就是画面注释），
  让模型按情绪和具体内容选图。
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import threading
import time
from pathlib import Path

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

MASTER_WXID = "wxid_c5jpthmgpy6222"
DATA_DIR = Path(__file__).parent / "data"
# 直接读 relay 实际发图用的图库，不用插件自带副本（副本会和 relay 漂移）
STICKER_DIR = Path(r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_sticker\data\stickers")
CATEGORIES_FILE = Path(r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_sticker\data\sticker-categories.json")
EMOTION_STATE = Path(r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_emotion\data\emotion-state.json")
# 与 whale-relay.STICKER_EXTS 保持一致；relay 不接受 bmp，这里也不能列出/改成它。
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
_META_LOCK = threading.RLock()

SEED = "对方说「老板居然提前下班」→ 回「还不快跑 [[sticker:开心/开心_绿领巾海豹坐滑板大笑.jpg]]」"


def _is_master(event: AstrMessageEvent) -> bool:
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _available_categories() -> list[str]:
    if not STICKER_DIR.exists():
        return []
    cats: list[str] = []
    for d in sorted(STICKER_DIR.iterdir()):
        if d.is_dir() and _category_files(d.name):
            cats.append(d.name)
    return cats


def _chances() -> dict[str, float]:
    try:
        raw = json.loads(CATEGORIES_FILE.read_text(encoding="utf-8-sig"))
        if isinstance(raw, list):
            return {
                str(item.get("label")): float(item.get("chance") or 0)
                for item in raw
                if isinstance(item, dict) and item.get("label")
            }
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[whale-sticker] 分类概率读取失败: {exc}")
    return {}


def _valid_category(category: str) -> bool:
    if not category or category in (".", ".."):
        return False
    if any(sep in category for sep in ("/", "\\", ":")):
        return False
    return Path(category).name == category


def _category_dir(category: str) -> Path | None:
    category = (category or "").strip()
    if not _valid_category(category):
        return None
    try:
        root = STICKER_DIR.resolve()
        d = (root / category).resolve()
    except OSError:
        return None
    if d.parent != root or not d.is_dir():
        return None
    return d


def _category_files(category: str) -> list[Path] | None:
    d = _category_dir(category)
    if d is None:
        return None
    try:
        root = STICKER_DIR.resolve()
        return sorted(
            (
                p
                for p in d.iterdir()
                if p.is_file()
                and p.suffix.lower() in IMAGE_SUFFIXES
                and p.resolve().is_relative_to(root)
            ),
            key=lambda p: p.name.lower(),
        )
    except OSError as exc:
        logger.warning(f"[whale-sticker] 读文件夹失败 {category}: {exc}")
        return None


def _meta_path(name: str) -> Path:
    return STICKER_DIR / name


def _load_json_file(path: Path):
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _atomic_write_json(path: Path, data) -> None:
    tmp = path.with_name(path.name + f".tmp-{os.getpid()}-{time.time_ns()}")
    try:
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, path)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _current_emotion() -> str:
    try:
        data = json.loads(EMOTION_STATE.read_text(encoding="utf-8-sig"))
        return str(data.get("baseline") or "")
    except Exception:  # noqa: BLE001
        return ""


def _normalize_new_name(old_path: Path, new_name: str) -> tuple[str | None, str]:
    new_name = (new_name or "").strip()
    if not new_name:
        return None, "new_name 不能为空"
    if any(ch in new_name for ch in '<>:"/\\|?*'):
        return None, "new_name 不能包含路径分隔符或 Windows 非法字符"
    if new_name in (".", "..") or new_name.endswith((" ", ".")):
        return None, "new_name 不能是 . / ..，也不能以空格或点结尾"
    p = Path(new_name)
    if not p.suffix:
        new_name += old_path.suffix
        p = Path(new_name)
    if p.suffix.lower() not in IMAGE_SUFFIXES:
        return None, f"new_name 必须是支持的图片扩展名（{'、'.join(sorted(IMAGE_SUFFIXES))}）"
    if len(new_name) > 150:
        return None, "new_name 太长"
    return new_name, ""


def _resolve_sticker_path(raw: str | Path) -> Path | None:
    """解析表情包路径：接受完整路径或 sticker_catalog 返回的 `情绪/文件名`。"""
    raw = str(raw or "").strip()
    if not raw:
        return None
    try:
        root = STICKER_DIR.resolve()
        p = Path(raw)
        if not p.is_absolute():
            p = root / p
        p = p.resolve()
        if not p.is_relative_to(root):
            return None
        return p
    except (OSError, ValueError):
        return None


def _rename_sticker_file(old_path: Path | str, new_name: str) -> dict:
    """改名并同步三份索引/缓存；返回 dict。"""
    old = _resolve_sticker_path(old_path)
    if old is None:
        return {"ok": False, "error": "文件不在表情包目录内"}
    try:
        root = STICKER_DIR.resolve()
        old_rel = old.relative_to(root).as_posix()
    except (OSError, ValueError):
        return {"ok": False, "error": "文件不在表情包目录内"}
    if not old.is_file() or old.suffix.lower() not in IMAGE_SUFFIXES:
        return {"ok": False, "error": "源文件不存在或不是图片"}
    if old.parent == root or old.parent.parent != root:
        return {"ok": False, "error": "只允许改表情包分类文件夹内的一级图片"}

    clean_name, why = _normalize_new_name(old, new_name)
    if clean_name is None:
        return {"ok": False, "error": why}
    new = old.with_name(clean_name)
    try:
        if new.resolve().parent != old.parent:
            return {"ok": False, "error": "只能改同一目录下的文件名"}
    except OSError:
        return {"ok": False, "error": "目标路径不合法"}
    if new.exists():
        return {"ok": False, "error": f"目标文件已存在：{clean_name}"}
    new_rel = new.relative_to(root).as_posix()

    # 先把三份元数据读进来并确认可解析；读不了就不动文件。
    index_path = _meta_path(".auto-index.json")
    cache_path = _meta_path(".hash-cache.json")
    presets_path = _meta_path(".whale-presets-v1.json")
    try:
        index = _load_json_file(index_path)
        cache = _load_json_file(cache_path)
        presets = _load_json_file(presets_path)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"元数据解析失败，未改名：{exc}"}

    originals = {}
    updates = {}

    if isinstance(index, dict) and isinstance(index.get("files"), dict):
        original = json.loads(json.dumps(index, ensure_ascii=False))
        changed = False
        for rec in index["files"].values():
            if not isinstance(rec, dict):
                continue
            if str(rec.get("file") or "").replace("\\", "/") == old_rel:
                rec["file"] = new_rel
                changed = True
        if changed:
            index["updatedAt"] = int(time.time() * 1000)
            originals[index_path] = original
            updates[index_path] = index

    if isinstance(cache, dict) and old_rel in cache:
        original = json.loads(json.dumps(cache, ensure_ascii=False))
        cache = dict(cache)
        cache[new_rel] = cache.pop(old_rel)
        originals[cache_path] = original
        updates[cache_path] = cache

    if isinstance(presets, dict) and isinstance(presets.get("files"), list):
        original = json.loads(json.dumps(presets, ensure_ascii=False))
        new_files = [new_rel if str(x).replace("\\", "/") == old_rel else x for x in presets["files"]]
        if new_files != presets["files"]:
            presets = dict(presets)
            presets["files"] = new_files
            originals[presets_path] = original
            updates[presets_path] = presets

    try:
        old.rename(new)
    except OSError as exc:
        return {"ok": False, "error": f"改名失败：{exc}"}

    written: list[Path] = []
    try:
        for path, data in updates.items():
            _atomic_write_json(path, data)
            written.append(path)
    except Exception as exc:  # noqa: BLE001
        # 尽量回滚文件名和已写的元数据。
        try:
            new.rename(old)
        except OSError:
            pass
        for path in written:
            try:
                _atomic_write_json(path, originals[path])
            except Exception:
                pass
        return {"ok": False, "error": f"索引更新失败，已尝试回滚：{exc}"}

    return {
        "ok": True,
        "from": str(old),
        "to": str(new),
        "name": clean_name,
        "updated": [p.name for p in updates],
    }


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _repair_renamed_metadata() -> dict:
    """修复外部改名造成的索引/缓存陈旧：按内容哈希找新文件名并改写引用。

    只修补 hash-cache 里有旧路径且旧路径已消失、同内容新文件存在的项。
    正常改名用 sticker_rename 会直接同步，这个函数是启动时的兜底。
    """
    cache_path = _meta_path(".hash-cache.json")
    index_path = _meta_path(".auto-index.json")
    presets_path = _meta_path(".whale-presets-v1.json")
    try:
        cache = _load_json_file(cache_path)
        index = _load_json_file(index_path)
        presets = _load_json_file(presets_path)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[whale-sticker] 元数据读取失败，跳过修复: {exc}")
        return {"ok": False, "changed": 0, "error": str(exc)}
    if not isinstance(cache, dict):
        return {"ok": True, "changed": 0}

    root = STICKER_DIR.resolve()
    try:
        images = [
            p
            for p in root.rglob("*")
            if p.is_file()
            and p.suffix.lower() in IMAGE_SUFFIXES
            and p.parent.parent == root
        ]
    except OSError:
        return {"ok": True, "changed": 0}

    known = {str(k).replace("\\", "/"): v for k, v in cache.items()}
    missing = [k for k in known if not (root / k).is_file()]
    if not missing:
        return {"ok": True, "changed": 0}

    candidates: dict[str, list[str]] = {}
    for p in images:
        rel = p.relative_to(root).as_posix()
        if rel in known:
            continue
        try:
            candidates.setdefault(_file_sha256(p), []).append(rel)
        except OSError:
            continue

    mapping: dict[str, str] = {}
    for old_rel in missing:
        val = known.get(old_rel)
        if not isinstance(val, list) or len(val) < 2:
            continue
        old_hash = str(val[1])
        matches = candidates.get(old_hash, [])
        if len(matches) > 1:
            logger.warning(f"[whale-sticker] 改名修复有多个同内容候选: {old_rel} -> {matches}")
            continue
        if matches:
            mapping[str(old_rel).replace("\\", "/")] = matches[0]

    if not mapping:
        return {"ok": True, "changed": 0}

    if isinstance(cache, dict):
        new_cache = {}
        for k, v in cache.items():
            key = str(k).replace("\\", "/")
            new_cache[mapping.get(key, key)] = v
        cache = new_cache
    if isinstance(index, dict) and isinstance(index.get("files"), dict):
        changed = False
        for rec in index["files"].values():
            if not isinstance(rec, dict):
                continue
            key = str(rec.get("file") or "").replace("\\", "/")
            if key in mapping:
                rec["file"] = mapping[key]
                changed = True
        if changed:
            index["updatedAt"] = int(time.time() * 1000)
    if isinstance(presets, dict) and isinstance(presets.get("files"), list):
        presets["files"] = [
            mapping.get(str(x).replace("\\", "/"), x) for x in presets["files"]
        ]

    try:
        if isinstance(cache, dict):
            _atomic_write_json(cache_path, cache)
        if isinstance(index, dict):
            _atomic_write_json(index_path, index)
        if isinstance(presets, dict):
            _atomic_write_json(presets_path, presets)
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[whale-sticker] 修复写入失败: {exc}")
        return {"ok": False, "changed": 0, "error": str(exc)}
    logger.info(f"[whale-sticker] 修复改名引用 {len(mapping)} 条")
    return {"ok": True, "changed": len(mapping), "mapping": mapping}


def _catalog_text(emotion: str = "", query: str = "") -> str:
    emotion = (emotion or "").strip()
    query = (query or "").strip().lower()
    current = _current_emotion()
    lines: list[str] = []
    if current:
        lines.append(f"当前情绪底色：{current}")
    if not emotion and not query and current:
        if _category_files(current):
            emotion = current

    if emotion:
        files = _category_files(emotion)
        if files is None:
            return f"没有情绪文件夹「{emotion}」。有图情绪：" + "、".join(_available_categories())
        if not files:
            return f"情绪文件夹「{emotion}」里没有图。有图情绪：" + "、".join(_available_categories())
        picked = files
        if query:
            picked = [p for p in files if query in p.name.lower()]
        lines.append(f"「{emotion}」共有 {len(files)} 张；marker 写 [[sticker:{emotion}/文件名]]：")
        if not picked:
            lines.append(f"这个文件夹里没有文件名包含「{query}」的图。")
        for p in picked:
            lines.append(f"- {emotion}/{p.name}")
        return "\n".join(lines[-60:])

    if query:
        hits: list[str] = []
        for cat in _available_categories():
            for p in _category_files(cat) or []:
                if query in p.name.lower():
                    hits.append(f"- {cat}/{p.name}")
        lines.append(f"文件名中包含「{query}」的表情：")
        lines.extend(hits[:60] if hits else ["（没有找到；可以用 sticker_catalog(emotion=\"情绪\") 查看文件夹）"])
        return "\n".join(lines)

    cats = _available_categories()
    for cat in cats:
        files = _category_files(cat) or []
        lines.append(f"- {cat}：{len(files)} 张")
    lines.append("请先说出当前情绪，或指定一个情绪文件夹查看具体文件名。")
    return "\n".join(lines)


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        self.categories = _available_categories()
        self.chances = _chances()
        try:
            fixed = _repair_renamed_metadata()
            if fixed.get("changed"):
                logger.info(f"[whale-sticker] 启动修复改名引用 {fixed.get('changed')} 条")
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[whale-sticker] 启动修复失败: {exc}")
        logger.info(
            f"[whale-sticker] 可用分类 {len(self.categories)} 个：{ '、'.join(self.categories[:8]) }…"
        )

    @filter.llm_tool(name="sticker_catalog")
    async def sticker_catalog(self, event: AstrMessageEvent, emotion: str = "", query: str = ""):
        """查看情绪表情包目录，返回可用的 `情绪/文件名`。

        先按你此刻的情绪（或指定情绪）看对应文件夹里的图片文件名，再挑一张真正贴合画面的。
        文件名由她/主人写的画面注释构成。不要编文件名；不会随机抽。

        Args:
            emotion(string): 情绪文件夹名，例如 开心、无语；不填时默认当前情绪底色
            query(string): 可选，按文件名关键词筛选（例如 滑板）
        """
        if not _is_master(event):
            return "这个工具只对主人开放。"
        return _catalog_text(emotion, query)

    @filter.llm_tool(name="sticker_rename")
    async def sticker_rename(self, event: AstrMessageEvent, path: str, new_name: str):
        """给一张表情包改名（同目录、不覆盖），并同步三份索引/缓存。

        改名后所有引用都会跟着换；之后发图用 [[sticker:情绪/新文件名]]。
        不要再造旧的临时改名工具。

        Args:
            path(string): 原图片路径；可传完整路径，也可直接传 sticker_catalog 返回的 `情绪/文件名`（必须在表情包分类文件夹内）
            new_name(string): 新文件名；不带路径分隔符。可省略扩展名，沿用原扩展名
        """
        if not _is_master(event):
            return "这个工具只对主人开放。"
        with _META_LOCK:
            result = _rename_sticker_file(Path(path), new_name)
        if not result.get("ok"):
            return f"没改成：{result.get('error')}"
        updated = "、".join(result.get("updated") or []) or "无需引用表修改"
        return f"改好了：{result['to']}；已同步：{updated}"

    @filter.on_llm_request()
    async def inject_sticker_help(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        if not self.categories:
            return
        lines = [
            "【表情包规则（必须遵守）】先按你此刻的情绪（见上方【当前情绪】）选情绪文件夹；"
            "用 sticker_catalog(emotion=...) 查看该文件夹里每张图的文件名（文件名就是画面注释），"
            "挑一张真正贴着这个情绪的，在整段回复最末尾单独写 [[sticker:情绪/文件名]]。",
            "程序只发你指定的那一张，不再随机抽；一条回复最多一个标记。必须带 `/文件名`，不能只写分类名。"
            f"当前有图的情绪文件夹：{'、'.join(self.categories)}。例如：{SEED}",
            "如果当前情绪文件夹没有图，就从有图的情绪里选一个最接近的反应情绪，再用 sticker_catalog 查文件名。",
            "不要用 send_message_to_user 发本地表情包（那条路被 AstrBot 文件沙盒挡着）；表情包一律走 sticker 标记。",
            "改表情包文件名用内置 sticker_rename 工具（会自动同步 .auto-index/.hash-cache/.whale-presets）；不要再用旧的临时改名工具。",
        ]
        # 概率高的分类提示更容易用，但不强制
        hot = sorted(
            (c for c in self.categories if self.chances.get(c, 0) >= 0.5),
            key=lambda c: self.chances.get(c, 0),
            reverse=True,
        )
        if hot:
            lines.append("常用情绪：" + "、".join(hot[:6]))

        # 旧家 demandChance≈0.7：五到六成轮次在尾部提醒她带一张。
        # 只在"能轻松接话"的场景提醒，难过/求助不提醒（旧家 ensureSend 也排除这两类）。
        text = (req.prompt or "")[:200]
        sad = any(w in text for w in ("难过", "哭", "委屈", "崩溃", "焦虑", "害怕", "帮忙", "怎么办"))
        if not sad and random.random() < 0.7:
            lines.append(
                "这一轮：如果气氛合适，就在最末尾带一个 [[sticker:情绪/文件名]]，"
                "先用 sticker_catalog 确认该情绪文件夹里的文件名；不要随机挑图。"
            )
        req.system_prompt += "\n\n" + "\n".join(lines) + "\n"
