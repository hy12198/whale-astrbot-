"""鲸鲸的搜索工具（免浏览器）。

为什么加：她没有真正的搜索工具，只能 `browser_open` 打开搜索页；
而浏览器工具是「同工具 120 秒只能调 1 次」，所以她拿到标题列表后
再想点进正文就会被拒 —— 表现出来就是「只会看标题」。

这里直接走 HTTP：
  - web_search(query)：抓 Bing 结果页，返回 标题 / URL / 摘要（前 5 条）
  - web_read(url)：抓页面 HTML，提取正文（前 2500 字）
不启浏览器、不开 CDP，一次 1-3 秒。

安全：只对主人开放；只允许 http/https，内网/回环地址直接拒绝。
"""

from __future__ import annotations

import html as _html
import ipaddress
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urljoin, urlparse

import requests
from astrbot.api import logger, star
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest

MASTER_WXID = "wxid_c5jpthmgpy6222"
UA = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
    ),
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": "https://www.bing.com/",
    "Upgrade-Insecure-Requests": "1",
}
BING = "https://www.bing.com/search?q={}&setlang=zh-CN"
TIMEOUT = 15
MAX_RESULTS = 5
MAX_BODY = 2500

_TAG = re.compile(r"<[^>]+>")
_SCRIPT = re.compile(r"<(script|style|noscript|svg|iframe)[^>]*>.*?</\1>", re.S | re.I)
_PARA = re.compile(r"<p[^>]*>(.*?)</p>", re.S | re.I)
_ALGO = re.compile(r'<li class="b_algo".*?</li>', re.S)
_H2A = re.compile(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_TILK = re.compile(r'<a[^>]*class="[^"]*tilk[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_SNIPPET = re.compile(r'<p[^>]*>(.*?)</p>', re.S)
_META_DESC = re.compile(
    r'<meta[^>]+name="description"[^>]+content="([^"]*)"', re.I
)
_TABLE = re.compile(r"<table[^>]*>.*?</table>", re.S | re.I)
_TR = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_TD = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S | re.I)
_WS = re.compile(r"[ \t\r\f\v]+")


def _is_master(event: AstrMessageEvent) -> bool:
    try:
        return str(event.get_sender_id() or "") == MASTER_WXID
    except Exception:  # noqa: BLE001
        return False


def _is_group_event(event) -> bool:
    """C-64：工具规则是给主人私聊用的，不在群里注入。"""
    try:
        return "GroupMessage" in str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return False


def _ip_public(ip: ipaddress._BaseAddress) -> bool:
    """公网单播地址才放行（扣掉内网/回环/链路本地/保留/组播等）。"""
    return bool(ip.is_global) and not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _host_public(host: str) -> bool:
    """C-51：不能只看字面量 IP —— 域名（含 `localhost.`、`nip.io` 这种解析到
    内网的）也要先解析再校验，还要把带尾点的规范化掉。"""
    host = (host or "").strip().lower().rstrip(".")
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        return False
    try:
        return _ip_public(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, 0, proto=socket.IPPROTO_TCP)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        except ValueError:
            return False
        if not _ip_public(ip):
            return False
    return True


def _safe_url(url: str) -> bool:
    p = urlparse(url or "")
    if p.scheme not in ("http", "https"):
        return False
    return _host_public(p.hostname or "")


def _get_checked(
    url: str, *, max_redirects: int = 5
) -> tuple[requests.Response | None, str]:
    """C-51：手动跟重定向，每一跳都重新校验（requests 自动跟跳会绕过检查）。"""
    cur = url
    for _ in range(max_redirects + 1):
        if not _safe_url(cur):
            return None, "这个地址不允许读（只允许公网 http/https）"
        try:
            resp = requests.get(
                cur, headers=UA, timeout=TIMEOUT, allow_redirects=False
            )
        except Exception as exc:  # noqa: BLE001
            return None, f"页面没打开：{type(exc).__name__}"
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("Location") or resp.headers.get("location")
            if not loc:
                return None, f"页面返回 {resp.status_code}"
            cur = urljoin(cur, loc)
            continue
        return resp, ""
    return None, "页面重定向次数太多"


def _clean(fragment: str) -> str:
    text = _TAG.sub(" ", fragment or "")
    text = _html.unescape(text)
    return _WS.sub(" ", text).strip()


def _parse_bing(html: str) -> list[dict]:
    out: list[dict] = []
    for block in _ALGO.findall(html or ""):
        m = _H2A.search(block) or _TILK.search(block)
        if not m:
            continue
        url, title = _html.unescape(m.group(1)), _clean(m.group(2))
        if not title or not url.startswith("http"):
            continue
        snip = ""
        for s in _SNIPPET.findall(block):
            cleaned = _clean(s)
            if len(cleaned) > len(snip):
                snip = cleaned
        out.append({"title": title[:120], "url": url[:400], "snippet": snip[:300]})
        if len(out) >= MAX_RESULTS:
            break
    return out


_CACHE: dict[str, tuple[float, dict]] = {}
CACHE_TTL = 300  # 同一关键词 5 分钟内复用，避免工具轮重复抓

# 2026-12-13（提示词·工具箱 3.4）：删掉「一分钟 2 次」，改成每个用户回合 12 次预算。
# 以前超了就回「别再换关键词搜」，她只能反复说查不到。
SEARCH_BUDGET = 12
_BUDGET: dict[str, tuple[str, int]] = {}  # umo -> (turn_id, used)


def _turn_key(event) -> str:
    key = str(getattr(event, "unified_msg_origin", "default") or "default")
    turn = ""
    try:
        turn = str(getattr(event.message_obj, "message_id", "") or "")
    except Exception:  # noqa: BLE001
        turn = ""
    return f"{key}|{turn or int(time.time() // 60)}"


def _budget_left(event) -> int:
    k = _turn_key(event)
    turn, used = _BUDGET.get(k, ("", 0))
    return max(0, SEARCH_BUDGET - used)


def _consume_budget(event, n: int = 1) -> bool:
    k = _turn_key(event)
    turn, used = _BUDGET.get(k, ("", 0))
    if used + n > SEARCH_BUDGET:
        return False
    _BUDGET[k] = (turn, used + n)
    return True


def _strip_tags(fragment: str) -> str:
    return _clean(fragment)



def _fetch_brief(url: str, max_chars: int = 700) -> str:
    """搜索结果的正文摘要：优先带「标题 + 正文开头 + 表格开头」。

    表格（技能数值/冷却）在正文末尾，简单截前 700 字会把它整段丢掉——
    以前她读 wiki 说「没有数据」就是这么来的。
    """
    d = read_url(url)
    if not d.get("ok"):
        return ""
    t = d.get("text") or ""
    head = t[:380]
    table = ""
    idx = t.find("【页面表格】")
    if idx >= 0:
        table = t[idx: idx + 380]
    out = (head + ("\n" + table if table else "")).strip()
    return out.replace("\n", " ")[:max_chars]


def search_web(query: str, with_body: int = 2) -> dict:
    """抓 Bing 结果页，并顺手读前 N 条的正文（省掉一次工具轮）。"""
    key = str(query)[:200]
    hit = _CACHE.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    try:
        resp = requests.get(
            BING.format(quote(key)), headers=UA, timeout=TIMEOUT
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"搜索没连上：{type(exc).__name__}"}
    if resp.status_code != 200:
        return {"ok": False, "error": f"搜索页返回 {resp.status_code}"}
    items = _parse_bing(resp.text)
    if not items:
        return {"ok": False, "error": "没搜到结果（或页面是验证码/空页）"}
    bodies: list[str] = []
    if with_body > 0 and items:
        with ThreadPoolExecutor(max_workers=3) as ex:
            bodies = list(ex.map(lambda it: _fetch_brief(it["url"]), items[:with_body]))
    result = {"ok": True, "items": items, "bodies": bodies}
    _CACHE[key] = (time.time(), result)
    return result


def _tables_text(html: str, limit: int = 1200) -> str:
    """把页面里的 <table> 拍平成「单元格 | 单元格」的行。

    技能数值、冷却、伤害这类数据几乎都在表格里，而 _PARA 只抓 <p>，
    以前读 wiki 只能拿到简介，正是丢在这里。
    """
    rows: list[str] = []
    for table in _TABLE.findall(html or "")[:6]:
        for tr in _TR.findall(table)[:40]:
            cells = [_clean(td) for td in _TD.findall(tr)]
            cells = [c for c in cells if c]
            if len(cells) >= 2:
                rows.append(" | ".join(cells))
        if rows:
            rows.append("")
    text = "\n".join(rows).strip()
    return text[:limit]


def _wiki_search(site: str, query: str, limit: int = 5) -> dict:
    """bwiki（MediaWiki）站内搜索：返回词条名 + 正确链接。

    Bing 对 `site:` 语法在中文搜索里基本无效，wiki 定向只能走站内 API。
    """
    site = re.sub(r"[^a-zA-Z0-9_\-]", "", str(site or ""))[:60]
    q = str(query or "").strip()[:100]
    if not site or not q:
        return {"ok": False, "error": "site 和 query 都要给"}
    try:
        r = requests.get(
            f"https://wiki.biligame.com/{site}/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": q,
                "format": "json",
                "srlimit": limit,
            },
            headers=UA,
            timeout=TIMEOUT,
        )
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"没连上：{type(exc).__name__}"}
    if r.status_code != 200:
        return {"ok": False, "error": f"接口返回 {r.status_code}"}
    try:
        data = r.json()
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "接口返回不是 JSON"}
    hits = (data.get("query") or {}).get("search") or []
    if not hits:
        return {"ok": False, "error": f"{site} 里没搜到「{q}」"}
    items = []
    for h in hits[:limit]:
        title = h.get("title") or ""
        snip = _clean(h.get("snippet") or "")[:200]
        items.append(
            {
                "title": title,
                "url": f"https://wiki.biligame.com/{site}/{title}",
                "snippet": snip,
            }
        )
    return {"ok": True, "items": items}


def read_url(url: str) -> dict:
    """抓一个网页并提取正文。返回 {ok, title, text} 或 {ok: False, error}。"""
    resp, err = _get_checked(url)
    if resp is None:
        return {"ok": False, "error": err}
    # 百度百科 PC 版会 403，wap 版能读（实测）
    if resp.status_code == 403 and "baike.baidu.com" in url:
        alt = url.replace("baike.baidu.com", "wapbaike.baidu.com")
        resp, err = _get_checked(alt)
        if resp is None:
            return {"ok": False, "error": err}
    if resp.status_code != 200:
        return {"ok": False, "error": f"页面返回 {resp.status_code}（这个站可能不让抓）"}
    # 编码兜底：部分站点 header 写 ISO-8859-1，resp.text 会直接乱码
    enc = (resp.encoding or "").lower()
    if not enc or enc in ("iso-8859-1", "ascii", "latin-1"):
        enc = resp.apparent_encoding or "utf-8"
    try:
        html = resp.content.decode(enc, errors="replace")
    except (LookupError, UnicodeDecodeError):
        html = resp.text or ""
    body = _SCRIPT.sub(" ", html)
    tm = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
    title = _clean(tm.group(1)) if tm else ""
    paras = [_clean(p) for p in _PARA.findall(body)]
    paras = [p for p in paras if len(p) >= 20]
    text = "\n".join(paras)
    if len(text) < 200:
        # 正文太少时用 meta description 兜底（比只给标题强）
        dm = _META_DESC.search(html)
        desc = _clean(dm.group(1)) if dm else ""
        if len(desc) > len(text):
            text = desc
    if not text:
        text = _clean(body)
    tables = _tables_text(html)
    if tables:
        text = text + "\n\n【页面表格】\n" + tables
    return {"ok": True, "title": title[:150], "text": text[: MAX_BODY + 1200]}


def format_search(items: list[dict], bodies: list[str] | None = None) -> str:
    lines = []
    for i, it in enumerate(items, 1):
        lines.append(f"{i}. {it['title']}\n   {it['url']}\n   {it['snippet']}")
        if bodies and i <= len(bodies) and bodies[i - 1]:
            lines.append("   正文：" + bodies[i - 1][:500])
    return "\n".join(lines)


# ---------- 多源检索（2026-12-13 提示词 §3.1） ----------
_DDG = "https://html.duckduckgo.com/html/?q={}"
BAIDU = "https://www.baidu.com/s?wd={}"
WIKI_API = "https://zh.wikipedia.org/w/api.php"

_DDG_A = re.compile(r'<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_DDG_S = re.compile(r'<a[^>]*class="[^"]*result__snippet[^"]*"[^>]*>(.*?)</a>', re.S)
_BAIDU_H3 = re.compile(r'<h3[^>]*class="[^"]*t[^"]*"[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S)


def _domain(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:  # noqa: BLE001
        return ""


def _src_ddg(query: str) -> dict:
    r = requests.get(_DDG.format(quote(query)), headers=UA, timeout=TIMEOUT)
    if r.status_code != 200:
        return {"ok": False, "error": f"HTTP {r.status_code}"}
    html = r.text or ""
    if "anomaly" in html.lower() or len(html) < 800:
        return {"ok": False, "error": "疑似验证码/空页"}
    items: list[dict] = []
    snippets = [_clean(s) for s in _DDG_S.findall(html)]
    for i, (url, title) in enumerate(_DDG_A.findall(html)):
        url = _html.unescape(url)
        if "duckduckgo.com/l/" in url:  # 跳转链接，尝试取 uddg 参数
            m = re.search(r"uddg=([^&]+)", url)
            if m:
                from urllib.parse import unquote

                url = unquote(m.group(1))
        if not url.startswith("http"):
            continue
        items.append(
            {
                "title": _clean(title)[:120],
                "url": url[:400],
                "snippet": (snippets[i] if i < len(snippets) else "")[:300],
            }
        )
        if len(items) >= MAX_RESULTS:
            break
    return {"ok": bool(items), "items": items, "error": "" if items else "没解析到结果"}


def _src_bing(query: str) -> dict:
    r = requests.get(BING.format(quote(query)), headers=UA, timeout=TIMEOUT)
    if r.status_code != 200:
        return {"ok": False, "error": f"HTTP {r.status_code}"}
    items = _parse_bing(r.text or "")
    return {"ok": bool(items), "items": items, "error": "" if items else "没解析到结果"}


def _src_baidu(query: str) -> dict:
    r = requests.get(BAIDU.format(quote(query)), headers=UA, timeout=TIMEOUT)
    if r.status_code != 200:
        return {"ok": False, "error": f"HTTP {r.status_code}"}
    items: list[dict] = []
    for url, title in _BAIDU_H3.findall(r.text or ""):
        t = _clean(title)
        if t:
            items.append({"title": t[:120], "url": _html.unescape(url)[:400], "snippet": ""})
        if len(items) >= MAX_RESULTS:
            break
    return {"ok": bool(items), "items": items, "error": "" if items else "疑似反爬（没解析到结果）"}


def _src_wikipedia(query: str) -> dict:
    r = requests.get(
        WIKI_API,
        params={
            "action": "query",
            "list": "search",
            "srsearch": query,
            "format": "json",
            "srlimit": MAX_RESULTS,
        },
        headers=UA,
        timeout=TIMEOUT,
    )
    if r.status_code != 200:
        return {"ok": False, "error": f"HTTP {r.status_code}"}
    try:
        data = r.json()
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "返回不是 JSON"}
    hits = (data.get("query") or {}).get("search") or []
    items = [
        {
            "title": str(h.get("title") or "")[:120],
            "url": "https://zh.wikipedia.org/wiki/"
            + quote(str(h.get("title") or "").replace(" ", "_")),
            "snippet": _clean(str(h.get("snippet") or ""))[:300],
        }
        for h in hits
        if h.get("title")
    ]
    return {"ok": bool(items), "items": items, "error": "" if items else "词条里没有"}


SOURCES = (
    ("ddg", _src_ddg),
    ("bing", _src_bing),
    ("baidu", _src_baidu),
    ("wikipedia", _src_wikipedia),
)


def _variants(query: str) -> list[str]:
    """查询变形：原句 → 去疑问词 → 英文/加年份这类扩写交给她自己决定。"""
    out = [query.strip()]
    base = re.sub(r"[？?。!！]+$", "", out[0])
    # 去掉常见疑问尾巴，只留实体
    short = re.sub(r"(是什么|怎么|为什么|多少|多久|是谁|在哪|吗|呢|啊)$", "", base).strip()
    if short and short != out[0]:
        out.append(short)
    # 去引号（引号在部分引擎里被当语法）
    plain = base.replace("“", "").replace("”", "").replace('"', "").strip()
    if plain and plain not in out:
        out.append(plain)
    return out[:3]


def search_multi(
    query: str, *, sources: tuple[str, ...] | None = None, budget: int = 6
) -> dict:
    """多源检索：每条路都留痕，返回统一结构（提示词 §3.1）。"""
    attempts: list[dict] = []
    items: list[dict] = []
    seen: set[str] = set()
    left = max(1, budget)
    for name, fn in SOURCES:
        if sources and name not in sources:
            continue
        if left <= 0:
            break
        t0 = time.time()
        try:
            res = fn(query)
        except Exception as exc:  # noqa: BLE001
            res = {"ok": False, "error": f"{type(exc).__name__}"}
        ms = int((time.time() - t0) * 1000)
        left -= 1
        got = res.get("items") or []
        attempts.append(
            {
                "source": name,
                "ok": bool(res.get("ok")) and bool(got),
                "n": len(got),
                "ms": ms,
                "error": str(res.get("error") or ""),
            }
        )
        for it in got:
            url = it.get("url") or ""
            if not url or url in seen:
                continue
            seen.add(url)
            it["source"] = name
            items.append(it)
        if len(items) >= 8:
            break
    return {
        "ok": bool(items),
        "query": query,
        "attempts": attempts,
        "items": items,
        "notes": "",
    }


def _cross_validate(items: list[dict], limit: int = 6) -> tuple[list[dict], list[dict]]:
    """交叉验证：同一个数字/关键词出现在 ≥2 个不同域名里才算「确认」。"""
    by_value: dict[str, set[str]] = {}
    for it in items:
        text = f"{it.get('title') or ''} {it.get('snippet') or ''}"
        dom = _domain(it.get("url") or "")
        if not dom:
            continue
        for m in re.finditer(r"\d+(?:\.\d+)?", text):
            by_value.setdefault(m.group(), set()).add(dom)
    confirmed = [
        {"fact": f"数值 {value}", "support": sorted(doms)}
        for value, doms in by_value.items()
        if len(doms) >= 2
    ][:limit]
    support = {d for c in confirmed for d in c["support"]}
    unverified = [
        {"title": it.get("title"), "url": it.get("url")}
        for it in items
        if _domain(it.get("url") or "") not in support
    ][:limit]
    return confirmed, unverified


def format_report(result: dict, *, bodies: list[str] | None = None) -> str:
    """诚实报告：先说走了哪几条路，再说拿到什么（提示词 §3.5）。"""
    lines = [f"【检索：{result.get('query')}】", "我走了这些路："]
    for a in result.get("attempts") or []:
        if a.get("ok"):
            lines.append(f"- {a['source']}：{a['n']} 条（{a['ms']}ms）")
        else:
            lines.append(f"- {a['source']}：失败（{a.get('error') or '无结果'}，{a['ms']}ms）")
    items = result.get("items") or []
    if not items:
        lines.append("→ 这几条路都没拿到结果。可以换一个说法、或者告诉我你已知的部分。")
        return "\n".join(lines)

    confirmed, unverified = _cross_validate(items)
    lines.append("")
    lines.append(format_search(items[:5], bodies))
    if confirmed:
        lines.append("")
        lines.append("多源一致（≥2 个站点都对上）：")
        for c in confirmed:
            lines.append(f"- {c['fact']}（{', '.join(c['support'])}）")
    else:
        lines.append("")
        lines.append("注意：没有两个独立站点互相印证，以下只能算「未证实」，引用时说明来源。")
    if bodies:
        lines.append("")
        lines.append("正文节选都在上面每条的「正文：」后面。")
    return "\n".join(lines)


def search_with_recovery(query: str, budget: int = 8) -> dict:
    """带变形的检索：原句不行就换说法，每轮把上次失败带进下一轮。"""
    all_attempts: list[dict] = []
    items: list[dict] = []
    seen: set[str] = set()
    used = 0
    for variant in _variants(query):
        if used >= budget:
            break
        res = search_multi(variant, budget=min(4, budget - used))
        used += len(res["attempts"])
        all_attempts.extend(res["attempts"])
        for it in res["items"]:
            url = it.get("url") or ""
            if url and url not in seen:
                seen.add(url)
                items.append(it)
        if len(items) >= 5:
            break
    return {
        "ok": bool(items),
        "query": query,
        "attempts": all_attempts,
        "items": items[:8],
        "notes": f"共 {len(_variants(query))} 种说法、{used} 次调用",
    }


class Main(star.Star):
    def __init__(self, context: star.Context) -> None:
        self.context = context
        logger.info("[whale-search] 搜索工具已注册（免浏览器）")

    @filter.llm_tool(name="web_search")
    async def web_search(self, event: AstrMessageEvent, query: str):
        """上网搜索（多源 + 自动换说法）。遇到不知道的词、新闻、攻略、游戏机制时先搜。

        Args:
            query(string): 搜索关键词
        """
        if not _is_master(event):
            return "这个工具只对主人开放。"
        left = _budget_left(event)
        if left <= 0:
            return (
                f"这个回合的检索预算（{SEARCH_BUDGET} 次）用完了。"
                "用已经拿到的结果回答，明确说哪些是没证实的；不要编。"
            )
        import asyncio

        budget = min(left, 8)
        _consume_budget(event, budget)
        data = await asyncio.to_thread(search_with_recovery, query, budget)
        if data.get("ok"):
            items = data.get("items") or []
            bodies: list[str] = []
            try:
                with ThreadPoolExecutor(max_workers=3) as ex:
                    bodies = list(
                        ex.map(lambda it: _fetch_brief(it["url"]), items[:2])
                    )
            except Exception:  # noqa: BLE001
                bodies = []
            return format_report(data, bodies=bodies)
        if left - budget <= 0:
            return format_report(data) + "\n（预算用完了，这是最后一批结果。）"
        return format_report(data)

    @filter.llm_tool(name="wiki_search")
    async def wiki_search(self, event: AstrMessageEvent, site: str, query: str):
        """在 bwiki 站内搜词条，返回词条名和正确链接（Bing 的 site: 在中文里没用）。

        Args:
            site(string): wiki 站点 slug，例如三角洲行动是 deltaoperation2024
            query(string): 要搜的词，例如无名
        """
        if not _is_master(event):
            return "这个工具只对主人开放。"
        import asyncio

        data = await asyncio.to_thread(_wiki_search, site, query)
        if not data.get("ok"):
            return f"wiki 搜索失败：{data.get('error')}。"
        return format_search(data["items"])

    @filter.llm_tool(name="web_read")
    async def web_read(self, event: AstrMessageEvent, url: str):
        """读一个网页的正文（不是只读标题）。想真正弄懂内容时用它。

        Args:
            url(string): 要读的完整网址
        """
        if not _is_master(event):
            return "这个工具只对主人开放。"
        import asyncio

        data = await asyncio.to_thread(read_url, url)
        if not data.get("ok"):
            return f"读不了：{data.get('error')}。"
        return f"标题：{data.get('title') or '（无）'}\n\n{data.get('text') or ''}"

    @filter.on_llm_request()
    async def inject_rule(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        """给她一条工具使用规则：遇到不懂先搜、搜完读正文，不许只看标题就下结论。"""
        if not _is_master(event) or _is_group_event(event):
            return
        req.system_prompt += (
            "\n\n【查资料的顺序】\n"
            "遇到你不懂的人、事、游戏、梗、新闻，先 web_search。它会同时试多个搜索源，"
            "换说法、换语言、换站点都算在同一个预算里（每回合 12 次），别一个说法死磕。\n"
            "结果里会写「我走了这些路」：有失败的路不用藏，答的时候可以顺口说一句你试过哪几条。\n"
            "同一件事「多源一致」才算确认；只有一条命中就说明「未证实」并给出处。\n"
            "正文明显不对题（乱码、只有导航、跟问题无关）就当没拿到，换源再试。\n"
            "找 wiki 用 wiki_search(site=slug, query=词)：三角洲行动的 slug 是 "
            "deltaoperation2024（不是 deltaforce），原神是 yuanshen，明日方舟是 arknights；"
            "搜到词条后用 web_read 读它的链接。Bing 的 site: 语法在中文里基本没用，别用。\n"
            "wiki 的技能数值/冷却在表格里，web_read 会把表格拍平给你，读到『【页面表格】』就是有数据。\n"
            "真的查不到就说「我试了哪几条路、目前不能确认」，不要编，也不要一句「查不到」了事。\n"
        )
