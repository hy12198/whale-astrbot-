"""灰度门：shadow 不接管、full 全接管、partial 比例与边界。"""

from __future__ import annotations

from bridge.config import RolloutConfig
from bridge.rollout import should_handle


class TestModes:
    def test_shadow_never(self):
        cfg = RolloutConfig(mode="shadow")
        assert all(not should_handle(cfg, f"c{i}") for i in range(50))

    def test_full_always(self):
        cfg = RolloutConfig(mode="full")
        assert all(should_handle(cfg, f"c{i}") for i in range(50))

    def test_partial_is_deterministic(self):
        cfg = RolloutConfig(mode="partial", partial_ratio=0.5)
        a = [should_handle(cfg, f"chat{i}") for i in range(100)]
        b = [should_handle(cfg, f"chat{i}") for i in range(100)]
        assert a == b

    def test_partial_ratio_bounds(self):
        cfg = RolloutConfig(mode="partial", partial_ratio=0.0)
        assert not any(should_handle(cfg, f"c{i}") for i in range(50))
        cfg = RolloutConfig(mode="partial", partial_ratio=1.0)
        assert all(should_handle(cfg, f"c{i}") for i in range(50))

    def test_partial_roughly_matches_ratio(self):
        cfg = RolloutConfig(mode="partial", partial_ratio=0.3)
        hits = sum(1 for i in range(400) if should_handle(cfg, f"c{i}"))
        assert 80 <= hits <= 200  # 0.3 * 400 = 120，允许波动

    def test_unknown_mode_rejected(self):
        cfg = RolloutConfig(mode="nonsense")
        assert not any(should_handle(cfg, f"c{i}") for i in range(20))
