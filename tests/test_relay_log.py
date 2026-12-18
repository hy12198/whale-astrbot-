"""C-16：relay 日志里的 emoji 不能把 webhook 线程打死。"""

import importlib.util
from pathlib import Path

ROOT = Path(r"D:\whale-astrbot")


def _relay():
    spec = importlib.util.spec_from_file_location("relay_log_under_test", ROOT / "whale-relay.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_log_survives_print_encoding_error(tmp_path, monkeypatch):
    relay = _relay()
    logfile = tmp_path / "relay.log"
    monkeypatch.setattr(relay, "LOG_FILE", str(logfile))

    def boom(*_a, **_k):
        raise UnicodeEncodeError("gbk", "🐟", 0, 1, "illegal multibyte sequence")

    monkeypatch.setattr("builtins.print", boom)
    relay.log("收到 [private] → 你最好真的能来找我哦大肥鱼🐟🐟🐟🐟")
    text = logfile.read_text(encoding="utf-8")
    assert "🐟" in text
    assert "收到 [private]" in text
