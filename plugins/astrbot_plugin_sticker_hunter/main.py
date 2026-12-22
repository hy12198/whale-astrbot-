"""表情包猎人（移植自 sticker-hunter，简化版）。

流程：Bing 图片搜索 → 下载 → 校验（格式/尺寸/大小）→ 存进旧家图库。
图库在新家：桥接的 sticker.dir 已指到新家，这里必须写同一目录。

用法：在微信/WebChat 发 /hunt 无语  （分类名 + 可选关键词）
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import re
import threading
import time
from pathlib import Path

import requests
from PIL import Image

from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.core.star.filter.command import GreedyStr

STICKER_DIR = Path(r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_sticker\data\stickers")
CATEGORY_FILE = Path(r"D:\whale-astrbot\AstrBot\data\plugins\astrbot_plugin_whale_sticker\data\sticker-categories.json")
DATA_DIR = Path(__file__).parent / "data"
STATE_FILE = DATA_DIR / "state.json"
LOG_FILE = DATA_DIR / "hunt.log"
MASTER_WXID = "wxid_c5jpthmgpy6222"


def _is_master(event: AstrMessageEvent) -> bool:
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _known_categories() -> set[str]:
    """只允许图库里已有的分类——分类名会被拼进路径，不能由外部输入决定。"""
    try:
        return {p.name for p in STICKER_DIR.iterdir() if p.is_dir()}
    except OSError:
        return set()

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124 Safari/537.36"
)
BING = "https://www.bing.com/images/async"
MIN_BYTES = 4096
MAX_BYTES = 3_900_000
MIN_SIDE = 100
MAX_SIDE = 2000
BLOCKED = {
    "699pic.com", "58pic.com", "588ku.com", "pngtree.com", "zcool.com.cn",
    "tukuppt.com", "vecteezy.com", "shutterstock.com", "dreamstime.com",
    "istockphoto.com", "veer.com", "photophoto.cn", "tuchong.com",
    "pexels.com", "unsplash.com", "pixabay.com",
}


def _log(line: str) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {line}\n")


def _search(query: str, count: int = 20) -> list[str]:
    try:
        r = requests.get(
            BING,
            params={"q": query, "first": 1, "count": count, "mmasync": 1},
            headers={"User-Agent": UA},
            timeout=20,
        )
        text = r.text
    except Exception as exc:  # noqa: BLE001
        _log(f"搜索失败 {query}: {exc}")
        return []
    urls = re.findall(r'murl&quot;:&quot;(.*?)&quot;', text)
    if not urls:
        urls = re.findall(r'"murl":"(.*?)"', text)
    out = []
    for u in urls:
        u = u.replace("\\/", "/").replace("&amp;", "&")
        if not u.startswith("http"):
            continue
        if any(d in u for d in BLOCKED):
            continue
        out.append(u)
    return out[:count]


def _fetch(url: str) -> bytes | None:
    """流式下载并设硬上限——不能先整包读进内存再检查大小。"""
    try:
        with requests.get(
            url, headers={"User-Agent": UA}, timeout=(5, 20), stream=True
        ) as r:
            if r.status_code != 200:
                return None
            ctype = (r.headers.get("Content-Type") or "").lower()
            if ctype and not ctype.startswith("image/"):
                return None
            try:
                length = int(r.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length and length > MAX_BYTES:
                return None
            buf = bytearray()
            for chunk in r.iter_content(65536):
                buf += chunk
                if len(buf) > MAX_BYTES:
                    return None
            return bytes(buf)
    except Exception:  # noqa: BLE001
        return None


def _check(data: bytes) -> tuple[bool, str]:
    if not (MIN_BYTES <= len(data) <= MAX_BYTES):
        return False, f"大小 {len(data)}"
    try:
        img = Image.open(io.BytesIO(data))
        w, h = img.size
        fmt = (img.format or "").lower()
    except Exception:  # noqa: BLE001
        return False, "打不开"
    if fmt not in ("jpeg", "png", "gif"):
        return False, f"格式 {fmt}"
    if not (MIN_SIDE <= w <= MAX_SIDE and MIN_SIDE <= h <= MAX_SIDE):
        return False, f"尺寸 {w}x{h}"
    if w * h > 4_000_000:
        return False, f"像素 {w}x{h}"
    return True, f"{w}x{h} {fmt}"


def _save(data: bytes, category: str) -> str:
    # 路径穿越防线：分类必须在白名单里，且解析后必须仍在图库目录内
    if category not in _known_categories():
        return ""
    target_dir = STICKER_DIR / category
    try:
        if not str(target_dir.resolve()).startswith(str(STICKER_DIR.resolve())):
            return ""
    except OSError:
        return ""
    target_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()[:12]
    # C-52：文件叫 hunt-<digest>.<ext>，以前拿不带前缀的 digest 去比 p.stem，
    # 永远匹配不上 → 同一张图重复保存/重复计数。
    prefix = f"hunt-{digest}"
    if any(
        p.stem == prefix or p.stem.startswith(prefix + ".")
        for p in target_dir.glob(f"{prefix}*")
    ):
        return ""
    try:
        img = Image.open(io.BytesIO(data))
        ext = {"jpeg": ".jpg", "png": ".png", "gif": ".gif"}.get(
            (img.format or "").lower(), ".jpg"
        )
    except Exception:  # noqa: BLE001
        ext = ".jpg"
    path = target_dir / f"hunt-{digest}{ext}"
    path.write_bytes(data)
    return path.name


_HUNT_LOCK = threading.Lock()


def _hunt(category: str, keywords: str, limit: int = 4) -> dict:
    # 一次只跑一个 hunt：串行 24 个 URL × 20s 会占满共享线程池，拖垮别的插件
    if not _HUNT_LOCK.acquire(blocking=False):
        return {"query": keywords, "saved": [], "rejected": ["忙（已有 hunt 在跑）"]}
    try:
        return _hunt_inner(category, keywords, limit)
    finally:
        _HUNT_LOCK.release()


def _hunt_inner(category: str, keywords: str, limit: int = 4) -> dict:
    query = f"{keywords or category} 表情包".strip()
    urls = _search(query, 24)
    saved: list[str] = []
    rejected: list[str] = []
    for url in urls:
        if len(saved) >= limit:
            break
        data = _fetch(url)
        if not data:
            continue
        ok, why = _check(data)
        if not ok:
            rejected.append(why)
            continue
        name = _save(data, category)
        if name:
            saved.append(f"{category}/{name}")
    _log(f"hunt {query} saved={saved} rejected={rejected[:5]}")
    return {"query": query, "saved": saved, "rejected": rejected}


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        logger.info(f"[sticker-hunter] 图库 {STICKER_DIR}，存在={STICKER_DIR.exists()}")

    @filter.llm_tool(name="search_sticker")
    async def search_sticker_tool(
        self, event: AstrMessageEvent, keywords: str, category: str = ""
    ):
        """搜新的表情包存进图库（一次最多存 4 张）。

        什么时候用：你确实想找一张「对应的」表情包，或者主人让你找。
        不知道该不该搜就别搜——搜一次要花几十秒，而且会占用后台线程。

        Args:
            keywords(string): 搜什么，比如「猫 无语」「熊猫头 笑」
            category(string): 存到哪个分类，留空自动用关键词
        """
        text = str(keywords or "").strip()
        if not text:
            return "要搜什么呢？给个关键词"
        cat = str(category or "").strip() or text.split()[0][:8]
        known = _known_categories()
        if cat not in known:
            return f"没有「{cat}」这个分类。现有：" + "、".join(sorted(known)[:10])
        import asyncio

        result = await asyncio.to_thread(_hunt, cat, text, 4)
        saved = result.get("saved") or []
        if not saved:
            return f"没搜到能用的（{'; '.join((result.get('rejected') or ['无结果'])[:2])}）"
        logger.info(f"[sticker-hunter] 她主动搜表情包：{text} → {len(saved)} 张")
        return f"存了 {len(saved)} 张到「{cat}」：" + "、".join(saved[:4])

    @filter.command("hunt")
    async def hunt(self, event: AstrMessageEvent, args: GreedyStr = ""):
        if not _is_master(event):
            yield event.plain_result("这个只对主人开放。")
            return
        text = str(args or "").strip()
        # AstrBot 对普通 str 参数只给第一个词；原始消息可能已剥掉命令名，
        # 两种形态都试一下，以更长的那个为准
        raw = (getattr(event, "message_str", "") or "").strip()
        if raw:
            stripped = re.sub(r"^/?hunt\b", "", raw, flags=re.I).strip()
            if stripped and len(stripped) > len(text):
                text = stripped
        if not text:
            yield event.plain_result("用法：/hunt 分类名 [关键词]，例如 /hunt 无语")
            return
        parts = text.split(maxsplit=1)
        category = parts[0]
        # 先校验分类（不合法直接拒，不用先搜图再被 _save 拒）
        known = _known_categories()
        if category not in known:
            sample = "、".join(sorted(known)[:12])
            yield event.plain_result(f"没有「{category}」这个分类。可用：{sample}…")
            return
        keywords = parts[1] if len(parts) > 1 else category
        result = await asyncio.to_thread(_hunt, category, keywords)
        if not result["saved"]:
            yield event.plain_result(
                f"没找到合适的（试了 {len(result['rejected'])} 张都被尺寸/格式挡了）。"
            )
            return
        lines = [f"找到 {len(result['saved'])} 张，已入库："] + [f"- {s}" for s in result["saved"]]
        yield event.plain_result("\n".join(lines))
