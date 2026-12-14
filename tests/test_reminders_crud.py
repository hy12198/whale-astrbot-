"""R-1 提醒增删改查 + 跨进程锁（2026-12-14 新逻辑）。

这份测试针对的是**本轮新加的逻辑**，不是复跑旧套件：
  - `_match_reminder`：id 精确 / 内容唯一 / 多条歧义
  - `_add_reminder` / `_update_reminder` / `_cancel_reminder` / `_due_reminders` / `_ack_reminder`
  - `_RemindersTxn`：线程锁 + 跨进程文件锁，异常路径不能把锁带走
  - 状态机：pending → sending → done / retrying → failed / expired
  - 边界：同毫秒两次新增（id 冲突）、取消已完成、改时间后 ackedAt 残留

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m pytest tests/test_reminders_crud.py -q
"""

import importlib.util
import json
import threading
import time
from pathlib import Path

import pytest

RELAY = Path(r"D:\whale-astrbot\whale-relay.py")


def load_relay():
    spec = importlib.util.spec_from_file_location("whale_relay_crud", RELAY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


relay = load_relay()


@pytest.fixture
def store(tmp_path, monkeypatch):
    """把 relay 的提醒文件指到临时目录，绝不碰真实 reminders.json。"""
    f = tmp_path / "reminders.json"
    monkeypatch.setattr(relay, "REMINDERS_FILE", f)
    f.write_text("[]", encoding="utf-8")
    return f


def read(f):
    return json.loads(f.read_text(encoding="utf-8"))


def seed(f, items):
    f.write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")


def item(rid="r_1", text="晾衣服", at=None, status="pending", **extra):
    base = {
        "id": rid,
        "text": text,
        "at": at if at is not None else int(time.time() * 1000) + 3600_000,
        "status": status,
        "createdAt": int(time.time() * 1000),
    }
    base.update(extra)
    return base


# ---------------- _match_reminder：找不找得到 ----------------

class TestMatch:
    def test_by_id_exact(self, store):
        seed(store, [item("r_1", "晾衣服"), item("r_2", "拿快递")])
        assert relay._match_reminder(relay._load_reminders(), "r_1")["text"] == "晾衣服"

    def test_by_content_unique(self, store):
        seed(store, [item("r_1", "晾衣服"), item("r_2", "拿快递")])
        assert relay._match_reminder(relay._load_reminders(), "快递")["id"] == "r_2"

    def test_ambiguous_returns_none(self, store):
        seed(store, [item("r_1", "给老板发消息"), item("r_2", "给老板打电话")])
        assert relay._match_reminder(relay._load_reminders(), "老板") is None

    def test_empty_key(self, store):
        seed(store, [item()])
        assert relay._match_reminder(relay._load_reminders(), "") is None
        assert relay._match_reminder(relay._load_reminders(), None) is None

    def test_no_hit(self, store):
        seed(store, [item("r_1", "晾衣服")])
        assert relay._match_reminder(relay._load_reminders(), "做饭") is None


# ---------------- 新增 ----------------

class TestAdd:
    def test_fields_complete(self, store):
        it = relay._add_reminder("吃药", int(time.time() * 1000) + 60_000)
        for k in ("id", "text", "at", "status", "wxid", "name", "kind", "createdAt"):
            assert k in it, k
        assert it["status"] == "pending"
        assert read(store)[0]["text"] == "吃药"

    def test_text_truncated_to_200(self, store):
        it = relay._add_reminder("x" * 500, int(time.time() * 1000) + 1000)
        assert len(it["text"]) == 200

    def test_same_millisecond_ids_differ(self, store, monkeypatch):
        """Q-3 修完：同一毫秒连加两条，id 必须不同，且都能被独立找到。"""
        monkeypatch.setattr(relay.time, "time", lambda: 1800000000.0)
        a = relay._add_reminder("A", 1800000060000)
        b = relay._add_reminder("B", 1800000090000)
        assert a["id"] != b["id"]
        assert a["id"].startswith("r_") and b["id"].startswith("r_")
        assert relay._match_reminder(relay._load_reminders(), a["id"])["text"] == "A"
        assert relay._match_reminder(relay._load_reminders(), b["id"])["text"] == "B"

    def test_legacy_duplicate_ids_match_first(self, store):
        """老数据里若已有撞 id 的两条，_match_reminder 仍然只认第一条（行为不变）。"""
        seed(store, [item("r_same", "A"), item("r_same", "B")])
        assert relay._match_reminder(relay._load_reminders(), "r_same")["text"] == "A"


# ---------------- 修改 ----------------

class TestUpdate:
    def test_change_text(self, store):
        seed(store, [item("r_1", "晾衣服")])
        r = relay._update_reminder("r_1", {"text": "收衣服"})
        assert r["ok"] is True
        assert r["item"]["text"] == "收衣服"
        assert "updatedAt" in r["item"]

    def test_change_at_on_pending_resets_ackedAt(self, store):
        seed(store, [item("r_1", "晾衣服", status="pending", ackedAt=123)])
        new_at = int(time.time() * 1000) + 7200_000
        r = relay._update_reminder("r_1", {"at": new_at})
        assert r["ok"] is True
        assert r["item"]["at"] == new_at
        assert r["item"]["status"] == "pending"
        assert "ackedAt" not in r["item"]

    def test_change_at_on_retrying_is_allowed(self, store):
        """Q-2 修完：`retrying` 也是「还没发出去」，改期必须放行（并回到 pending）。"""
        seed(store, [item("r_1", "晾衣服", status="retrying")])
        new_at = int(time.time() * 1000) + 7200_000
        r = relay._update_reminder("r_1", {"at": new_at})
        assert r["ok"] is True
        assert r["item"]["at"] == new_at
        assert r["item"]["status"] == "pending"

    def test_refuse_when_not_pending(self, store):
        seed(store, [item("r_1", "晾衣服", status="done")])
        r = relay._update_reminder("r_1", {"text": "收衣服"})
        assert r["ok"] is False
        assert "done" in r["error"]

    def test_refuse_when_missing(self, store):
        seed(store, [item("r_1", "晾衣服")])
        assert relay._update_reminder("不存在", {"text": "x"})["ok"] is False

    def test_empty_body_still_touches_updatedAt(self, store):
        """relay 层不校验空 body（capability 层拦）——记录这个双重职责。"""
        seed(store, [item("r_1", "晾衣服")])
        r = relay._update_reminder("r_1", {})
        assert r["ok"] is True
        assert "updatedAt" in r["item"]

    def test_at_zero_is_falsy_not_applied(self, store):
        seed(store, [item("r_1", "晾衣服")])
        before = relay._load_reminders()[0]["at"]
        relay._update_reminder("r_1", {"at": 0})
        assert relay._load_reminders()[0]["at"] == before


# ---------------- 取消 ----------------

class TestCancel:
    def test_cancel_pending(self, store):
        seed(store, [item("r_1", "晾衣服")])
        r = relay._cancel_reminder("r_1")
        assert r["ok"] is True
        assert r["item"]["status"] == "cancelled"
        assert "cancelledAt" in r["item"]

    def test_cancel_twice_is_idempotent(self, store):
        seed(store, [item("r_1", "晾衣服")])
        relay._cancel_reminder("r_1")
        r = relay._cancel_reminder("r_1")
        assert r["ok"] is True
        assert r.get("already") is True

    def test_cancel_done_reminder_is_refused(self, store):
        """Q-2 修完：done/failed 是已经发生过的事，取消不许改写历史。"""
        seed(store, [item("r_1", "晾衣服", status="done")])
        r = relay._cancel_reminder("r_1")
        assert r["ok"] is False
        assert "done" in r["error"]
        assert relay._load_reminders()[0]["status"] == "done"

    def test_cancel_missing(self, store):
        seed(store, [item("r_1", "晾衣服")])
        assert relay._cancel_reminder("没有这条")["ok"] is False


class TestStatusMatrix:
    """Q-2：改期/取消的口径矩阵（只有 pending/retrying 能改能撤）。"""

    def test_update_allowed_for_unfinished(self, store):
        for st in ("pending", "retrying"):
            seed(store, [item("r_1", "晾衣服", status=st)])
            assert relay._update_reminder("r_1", {"text": "收衣服"})["ok"] is True, st

    def test_update_refused_for_finished(self, store):
        for st in ("sending", "done", "failed", "expired", "cancelled"):
            seed(store, [item("r_1", "晾衣服", status=st)])
            r = relay._update_reminder("r_1", {"text": "收衣服"})
            assert r["ok"] is False, st
            assert st in r["error"]

    def test_cancel_allowed_for_unfinished(self, store):
        for st in ("pending", "retrying"):
            seed(store, [item("r_1", "晾衣服", status=st)])
            r = relay._cancel_reminder("r_1")
            assert r["ok"] is True, st
            assert r["item"]["status"] == "cancelled"

    def test_cancel_refused_for_finished(self, store):
        for st in ("sending", "done", "failed", "expired"):
            seed(store, [item("r_1", "晾衣服", status=st)])
            r = relay._cancel_reminder("r_1")
            assert r["ok"] is False, st
            assert relay._load_reminders()[0]["status"] == st


# ---------------- 到期 / 回执 状态机 ----------------

class TestDue:
    def test_due_marks_sending(self, store):
        now = int(time.time() * 1000)
        seed(store, [item("r_1", "吃药", at=now - 60_000)])
        out = relay._due_reminders()
        assert [i["id"] for i in out["items"]] == ["r_1"]
        assert relay._load_reminders()[0]["status"] == "sending"

    def test_future_not_due_and_next_at(self, store):
        now = int(time.time() * 1000)
        seed(store, [item("r_1", "吃药", at=now + 600_000), item("r_2", "开会", at=now + 300_000)])
        out = relay._due_reminders()
        assert out["items"] == []
        assert out["nextDueAt"] == now + 300_000

    def test_overdue_beyond_5min_expires(self, store):
        now = int(time.time() * 1000)
        seed(store, [item("r_1", "吃药", at=now - 6 * 60 * 1000)])
        out = relay._due_reminders()
        assert out["items"] == []
        assert relay._load_reminders()[0]["status"] == "expired"

    def test_sending_stuck_over_3min_fails(self, store):
        now = int(time.time() * 1000)
        seed(store, [item("r_1", "吃药", at=now - 10 * 60 * 1000, status="sending", createdAt=now - 4 * 60 * 1000)])
        out = relay._due_reminders()
        assert out["items"] == []
        it = relay._load_reminders()[0]
        assert it["status"] == "failed"
        assert "超时" in it["error"]

    def test_empty_store(self, store):
        out = relay._due_reminders()
        assert out["items"] == []
        assert out["nextDueAt"] == 0


class TestAck:
    def test_ok_marks_done(self, store):
        seed(store, [item("r_1", "吃药", status="sending")])
        relay._ack_reminder("r_1", True)
        it = relay._load_reminders()[0]
        assert it["status"] == "done"
        assert it["attempts"] == 1

    def test_fail_retries_with_plus_5min(self, store):
        now = int(time.time() * 1000)
        seed(store, [item("r_1", "吃药", at=now, status="sending")])
        relay._ack_reminder("r_1", False, "发送失败")
        it = relay._load_reminders()[0]
        assert it["status"] == "retrying"
        assert it["attempts"] == 1
        assert it["at"] > now + 4 * 60 * 1000

    def test_three_fails_give_up(self, store):
        seed(store, [item("r_1", "吃药", status="sending", attempts=2)])
        relay._ack_reminder("r_1", False, "还是失败")
        it = relay._load_reminders()[0]
        assert it["status"] == "failed"
        assert "放弃" in it["error"]

    def test_ack_unknown_id_noop(self, store):
        seed(store, [item("r_1", "吃药", status="sending")])
        relay._ack_reminder("r_999", True)
        assert relay._load_reminders()[0]["status"] == "sending"


# ---------------- 并发与锁 ----------------

class TestTxnLock:
    def test_concurrent_adds_not_lost(self, store):
        """两个线程各加 50 条，一条都不能丢（读-改-写必须串行）。"""
        def worker(tag):
            for i in range(50):
                relay._add_reminder(f"{tag}-{i}", int(time.time() * 1000) + i * 1000)

        ts = [threading.Thread(target=worker, args=(t,)) for t in ("A", "B")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        items = read(store)
        assert len(items) == 100, "并发写丢条数：" + str(len(items))

    def test_lock_released_after_enter_failure(self, store, monkeypatch):
        """enter 阶段拿不到文件锁 → 抛 TimeoutError，且线程锁必须放掉。"""
        import msvcrt

        real = msvcrt.locking
        monkeypatch.setattr(msvcrt, "locking", lambda *a: (_ for _ in ()).throw(OSError("busy")))
        with pytest.raises(TimeoutError):
            with relay.reminders_txn():
                pass

        # 恢复后必须还能写（线程锁没被带走；若卡死 join 会超时）
        monkeypatch.setattr(msvcrt, "locking", real)
        done = []
        th = threading.Thread(target=lambda: (relay._add_reminder("x", 1), done.append(1)))
        th.start()
        th.join(timeout=5)
        assert done == [1], "线程锁没释放，后续写被卡死"

    def test_enter_timeout_closes_handle(self, store, monkeypatch):
        """Q-4：拿锁超时，文件句柄也要关（以前只释放线程锁，句柄泄漏）。"""
        import msvcrt

        monkeypatch.setattr(
            msvcrt, "locking", lambda *a: (_ for _ in ()).throw(OSError("busy"))
        )
        monkeypatch.setattr(relay.time, "sleep", lambda *_a: None)
        txn = relay.reminders_txn()
        with pytest.raises(TimeoutError):
            txn.__enter__()
        assert txn._fh.closed is True
        # 线程锁也没被带走
        assert relay._reminders_lock.acquire(blocking=False) is True
        relay._reminders_lock.release()

    def test_lock_file_created(self, store):
        relay._add_reminder("x", int(time.time() * 1000) + 1000)
        assert store.with_suffix(".lock").exists()
