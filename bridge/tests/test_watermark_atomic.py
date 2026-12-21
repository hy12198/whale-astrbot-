"""水位：并发推进不倒退、损坏文件不崩、原子写可恢复。"""

from __future__ import annotations

import json
import threading
from pathlib import Path

from bridge.database.watermark import Watermark


class TestMonotonic:
    def test_never_goes_back(self):
        wm = Watermark(Path("x.json"))
        wm.set("c1", 10)
        wm.set("c1", 5)  # 倒退被拒
        assert wm.get("c1") == 10

    def test_concurrent_sets_stay_monotonic(self):
        import tempfile

        path = Path(tempfile.mkdtemp()) / "wm.json"
        wm = Watermark(path)
        errors = []

        def worker(seq: int):
            try:
                for _ in range(200):
                    wm.set("c1", seq)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(1, 9)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors
        assert wm.get("c1") == 8  # 最大那个


class TestPersistence:
    def test_roundtrip(self, tmp_path):
        p = tmp_path / "wm.json"
        wm = Watermark(p)
        wm.set("a", 1)
        wm.set("b", 2)
        wm.save(force=True)
        reloaded = Watermark(p)
        assert reloaded.get("a") == 1
        assert reloaded.get("b") == 2

    def test_corrupt_file_does_not_crash(self, tmp_path):
        p = tmp_path / "wm.json"
        p.write_text("not json{{{", encoding="utf-8")
        wm = Watermark(p)
        assert wm.get("any") == 0

    def test_non_int_values_ignored(self, tmp_path):
        p = tmp_path / "wm.json"
        p.write_text(json.dumps({"a": "abc", "b": 2.9, "c": 5}), encoding="utf-8")
        wm = Watermark(p)
        assert wm.get("a") == 0
        assert wm.get("b") == 2
        assert wm.get("c") == 5

    def test_reset_then_save(self, tmp_path):
        p = tmp_path / "wm.json"
        wm = Watermark(p)
        wm.set("a", 9)
        wm.reset("a")
        wm.save(force=True)
        assert Watermark(p).get("a") == 0

    def test_empty_snapshot(self):
        wm = Watermark(Path("never.json"))
        assert wm.snapshot() == {}
