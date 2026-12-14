"""Q-7：跨进程锁的真实并发（两个子进程抢 reminders.json 的锁）。

现有 `test_reminders_crud.py` 只测了同进程线程（`threading.Lock`）；
relay(8787) 和 capability(6185) 是两个进程，跨进程靠 msvcrt 文件锁——
这里起两个真子进程各写 100 条，一条都不能丢、不能撕裂。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

RELAY = Path(r"D:\whale-astrbot\whale-relay.py")

WORKER = r'''
import importlib.util, sys, time
from pathlib import Path

relay_path, store, tag = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
spec = importlib.util.spec_from_file_location("whale_relay_sub", relay_path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
mod.REMINDERS_FILE = store
for i in range(100):
    mod._add_reminder(f"{tag}-{i}", int(time.time() * 1000) + 60_000)
'''


def test_two_processes_200_adds_no_loss(tmp_path):
    store = tmp_path / "reminders.json"
    store.write_text("[]", encoding="utf-8")

    procs = [
        subprocess.Popen([sys.executable, "-c", WORKER, str(RELAY), str(store), tag])
        for tag in ("A", "B")
    ]
    for p in procs:
        assert p.wait(timeout=180) == 0

    items = json.loads(store.read_text(encoding="utf-8"))
    assert len(items) == 200, f"丢了：{len(items)}/200"
    assert len({it["text"] for it in items}) == 200
    assert len({it["id"] for it in items}) == 200
