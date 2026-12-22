"""care 策略调整的校验测试（她自省时改主动搭话时段）。

覆盖：
  - 合法调整能写入
  - 时段格式错误被拒
  - 时段早于 07:00 被拒
  - maxPerDay 超 3 被拒
  - JSON 非法被拒

跑法：
  D:\\whale-astrbot\\venv\\Scripts\\python.exe -m unittest tests.test_care_policy -v
"""

import importlib.util
import json
import sys
import tempfile
import unittest
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(r"D:\whale-astrbot")


def _install_astrbot_mock() -> None:
    if "astrbot" in sys.modules:
        return
    astrbot = types.ModuleType("astrbot")
    api = types.ModuleType("astrbot.api")
    api.logger = MagicMock()

    # star.Star 必须是真实类：插件里 `class Main(star.Star)` 要能继承
    class _Star:
        def __init__(self, *a, **kw):
            pass

    api.star = types.SimpleNamespace(Star=_Star, Context=object)
    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = MagicMock()
    event.filter = MagicMock()
    provider = types.ModuleType("astrbot.api.provider")
    provider.ProviderRequest = MagicMock()
    command = types.ModuleType("astrbot.core.star.filter.command")
    command.GreedyStr = str
    sys.modules.update(
        {
            "astrbot": astrbot,
            "astrbot.api": api,
            "astrbot.api.event": event,
            "astrbot.api.provider": provider,
            "astrbot.core": types.ModuleType("astrbot.core"),
            "astrbot.core.star": types.ModuleType("astrbot.core.star"),
            "astrbot.core.star.filter": types.ModuleType("astrbot.core.star.filter"),
            "astrbot.core.star.filter.command": command,
        }
    )


_install_astrbot_mock()
spec = importlib.util.spec_from_file_location(
    "whale_self_test",
    ROOT / "AstrBot/data/plugins/astrbot_plugin_whale_self/main.py",
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class CarePolicyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()) / "care_policy.json"
        self.patch_file = patch.object(mod, "CARE_POLICY_FILE", self.tmp)
        self.patch_file.start()
        # Main 继承的 star.Star 被 mock 了，不能实例化；
        # 用 SimpleNamespace 当 self，直接调未绑定方法。
        self.obj = types.SimpleNamespace()
        self.obj.self_data = {}
        self.obj._save = MagicMock()

    def tearDown(self):
        self.patch_file.stop()

    def _apply(self, change):
        return mod.Main._apply_change(self.obj, change)

    def test_valid_update_writes_file(self):
        ok, note = self._apply(
            {
                "action": "update",
                "key": "care",
                "text": json.dumps(
                    {
                        "windows": ["09:00-12:00", "20:00-22:30"],
                        "maxPerDay": 2,
                        "reason": "早上和晚上回得快",
                    }
                ),
            }
        )
        self.assertTrue(ok, note)
        data = json.loads(self.tmp.read_text(encoding="utf-8"))
        self.assertEqual(data["maxPerDay"], 2)
        self.assertEqual(data["windows"], ["09:00-12:00", "20:00-22:30"])

    def test_update_preserves_other_fields_and_ignores_unknown(self):
        self.tmp.write_text(
            json.dumps(
                {
                    "updatedAt": 1,
                    "windows": ["09:00-12:00"],
                    "maxPerDay": 1,
                    "everyMinutes": 180,
                    "enabled": True,
                    "onlyMaster": True,
                    "adjustReason": "旧理由",
                    "history": [{"at": 1, "reason": "旧"}],
                    "lastAdjustAt": 1,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        ok, note = self._apply(
            {
                "action": "update",
                "key": "care",
                "text": json.dumps(
                    {
                        "windows": ["10:00-11:00"],
                        "maxPerDay": 2,
                        "reason": "新理由",
                        # LLM 不该能动这些：应被忽略且保留原值
                        "everyMinutes": 5,
                        "enabled": False,
                        "onlyMaster": False,
                        "extra": "x",
                    },
                    ensure_ascii=False,
                ),
            }
        )
        self.assertTrue(ok, note)
        data = json.loads(self.tmp.read_text(encoding="utf-8"))
        self.assertEqual(data["windows"], ["10:00-11:00"])
        self.assertEqual(data["maxPerDay"], 2)
        self.assertEqual(data["adjustReason"], "新理由")
        self.assertEqual(data["everyMinutes"], 180)
        self.assertIs(data["enabled"], True)
        self.assertIs(data["onlyMaster"], True)
        self.assertEqual(data["history"], [{"at": 1, "reason": "旧"}])
        self.assertNotIn("extra", data)
        self.assertGreater(data["updatedAt"], 1)
        self.assertFalse(self.tmp.with_suffix(".tmp").exists())

    def test_partial_update_keeps_existing_windows(self):
        self.tmp.write_text(
            json.dumps({"windows": ["20:00-22:30"], "maxPerDay": 1, "everyMinutes": 180}),
            encoding="utf-8",
        )
        ok, note = self._apply(
            {"action": "update", "key": "care", "text": json.dumps({"maxPerDay": 3})}
        )
        self.assertTrue(ok, note)
        data = json.loads(self.tmp.read_text(encoding="utf-8"))
        self.assertEqual(data["windows"], ["20:00-22:30"])
        self.assertEqual(data["maxPerDay"], 3)
        self.assertEqual(data["everyMinutes"], 180)

    def test_reject_bad_window_format(self):
        ok, _ = self._apply(
            {"action": "update", "key": "care", "text": json.dumps({"windows": ["abc"]})}
        )
        self.assertFalse(ok)

    def test_reject_window_before_7am(self):
        ok, _ = self._apply(
            {
                "action": "update",
                "key": "care",
                "text": json.dumps({"windows": ["05:00-08:00"]}),
            }
        )
        self.assertFalse(ok)

    def test_reject_max_per_day_over_3(self):
        ok, _ = self._apply(
            {
                "action": "update",
                "key": "care",
                "text": json.dumps({"maxPerDay": 5}),
            }
        )
        self.assertFalse(ok)

    def test_reject_invalid_json(self):
        ok, _ = self._apply(
            {"action": "update", "key": "care", "text": "not json"}
        )
        self.assertFalse(ok)

    def test_parse_window_helper(self):
        self.assertEqual(mod._parse_window("09:00-12:00"), (540, 720))
        self.assertIsNone(mod._parse_window("25:00-26:00"))
        self.assertIsNone(mod._parse_window("abc"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
