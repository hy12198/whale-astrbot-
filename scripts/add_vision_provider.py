"""把一个多模态 provider 接进 AstrBot（先验证、后落盘）。

2026-12-13 的教训：`cmd_config.json` 里 `deepseek-flash` 声明了 `image` 模态，
实际不会看图，图片请求返回 HTTP 200 + 空串，主人的图白白送进去。
所以这个脚本**必须先拿真图测通，才写配置**——不许再放一个假声明进去。

用法：
    python scripts/add_vision_provider.py --base https://open.bigmodel.cn/api/paas/v4 \
        --model glm-4.6-flash --key-file .glm-key --name glm

    # 只测试不写配置
    python scripts/add_vision_provider.py --base ... --model ... --key-file ... --dry-run

成功后会：
  1. 在 `provider_sources` 里加/更新一条（id=<name>, api_base, key）
  2. 在 `provider` 里加/更新一条（modalities 含 image, provider_source_id=<name>）
  3. 备份原配置到 `backup/pre-vision-provider-<时间>/`
relay 的 `_vision_resolve()` 每次读配置，**不用重启 relay**，下一张图就能用。
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import shutil
import sys
import time
from pathlib import Path

import requests
from PIL import Image

ROOT = Path(r"D:\whale-astrbot")
CFG = ROOT / "AstrBot" / "data" / "cmd_config.json"
SHOTS = ROOT / "data" / "desktop-control" / "shots"


def test_small_image() -> bytes:
    shots = sorted(SHOTS.glob("*.png"))
    if shots:
        img = Image.open(shots[-1]).convert("RGB")
    else:
        img = Image.new("RGB", (320, 200), (40, 90, 160))
    img.thumbnail((800, 800))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return buf.getvalue()


def probe(base: str, model: str, key: str) -> tuple[bool, str]:
    url = base.rstrip("/") + "/chat/completions"
    b64 = base64.b64encode(test_small_image()).decode()
    body = {
        "model": model,
        "max_tokens": 200,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "用一句中文描述这张图"},
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/jpeg;base64,{b64}"},
                    },
                ],
            }
        ],
    }
    try:
        r = requests.post(
            url,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            json=body,
            timeout=90,
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"连不上：{exc}"
    if r.status_code != 200:
        return False, f"HTTP {r.status_code}：{r.text[:180]}"
    try:
        data = r.json()
    except ValueError:
        return False, f"不是 JSON：{r.text[:180]}"
    choices = data.get("choices") if isinstance(data, dict) else None
    if not choices:
        return False, f"响应没有 choices：{str(data)[:180]}"
    text = str((choices[0].get("message") or {}).get("content") or "").strip()
    if not text:
        return False, "模型返回空内容（多半不支持图片）"
    return True, text[:120]


def write_cfg(name: str, base: str, model: str, key: str) -> Path:
    data = json.loads(CFG.read_text(encoding="utf-8-sig"))
    bak = ROOT / "backup" / f"pre-vision-provider-{time.strftime('%Y%m%d-%H%M%S')}"
    bak.mkdir(parents=True, exist_ok=True)
    shutil.copy2(CFG, bak / "cmd_config.json")

    sources = data.setdefault("provider_sources", [])
    src = next((s for s in sources if s.get("id") == name), None)
    if src is None:
        src = {"id": name, "type": "openai_chat_completion", "provider_type": "chat_completion"}
        sources.append(src)
    src.update(
        {
            "provider": name,
            "type": "openai_chat_completion",
            "provider_type": "chat_completion",
            "key": [key],
            "api_base": base.rstrip("/"),
            "timeout": 90,
            "enable": True,
        }
    )

    providers = data.setdefault("provider", [])
    pid = f"{name}/{model}"
    p = next((x for x in providers if x.get("id") == pid), None)
    if p is None:
        p = {"id": pid}
        providers.append(p)
    p.update(
        {
            "enable": True,
            "provider_source_id": name,
            "model": model,
            "modalities": ["text", "image"],
        }
    )
    CFG.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return bak


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True, help="例如 https://open.bigmodel.cn/api/paas/v4")
    ap.add_argument("--model", required=True, help="例如 glm-4.6-flash")
    ap.add_argument("--key-file", required=True, help="存放 key 的文件（别直接传 key）")
    ap.add_argument("--name", default="", help="provider_source id，默认用模型前缀")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    key = Path(args.key_file).read_text(encoding="ascii").strip()
    if not key:
        print("key 文件是空的")
        return 2
    name = args.name or re.sub(r"[^a-z0-9]+", "-", args.model.lower())[:20]

    print(f"测试 {args.base} / {args.model} ...")
    ok, detail = probe(args.base, args.model, key)
    if not ok:
        print(f"[FAIL] {detail}")
        print("配置没有改动。换个 key 或确认模型名/地址。")
        return 1
    print(f"[OK] 模型能看图：{detail}")

    if args.dry_run:
        print("dry-run：不写配置")
        return 0
    bak = write_cfg(name, args.base, args.model, key)
    print(f"已写入 cmd_config（备份：{bak.name}）")
    print("relay 不用重启（每次读配置）。让她再看下一张图就行。")
    return 0


if __name__ == "__main__":
    import re

    sys.exit(main())
