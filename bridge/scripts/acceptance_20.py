"""真机验收：连发 20 条到文件传输助手，统计成功率。"""

from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, r"D:\whale-astrbot\python\Lib\site-packages")

TARGET = "文件传输助手"
COUNT = 20


def main() -> int:
    from bridge.drivers.base import Account
    from bridge.drivers.uia.driver import UiaDriver

    driver = UiaDriver(Account(wxid="wxid_acceptance", name="02"))
    ok = 0
    failed = []
    for i in range(1, COUNT + 1):
        text = f"验收-{i:02d}"
        started = time.time()
        result = driver.send_text(TARGET, text)
        cost = time.time() - started
        status = "OK" if result.ok else f"FAIL({result.state}:{result.reason})"
        print(f"[{i:02d}/{COUNT}] {status} {cost:.1f}s")
        if result.ok:
            ok += 1
        else:
            failed.append((i, result.state, result.reason))
        time.sleep(0.2)

    print(f"\n成功 {ok}/{COUNT} | 失败 {len(failed)}")
    for item in failed:
        print("  失败:", item)
    return 0 if ok == COUNT else 2


if __name__ == "__main__":
    sys.exit(main())
