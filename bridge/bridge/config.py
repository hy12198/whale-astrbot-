"""配置：TOML 读取 + 环境变量覆盖，全部不可变 dataclass。"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True, slots=True)
class Paths:
    wechat_data: Path
    sticker_root: Path | None = None
    state_dir: Path = Path("state")
    log_dir: Path = Path("logs")


@dataclass(frozen=True, slots=True)
class RelayConfig:
    base_url: str = "http://127.0.0.1:8787"
    timeout_s: float = 180.0


@dataclass(frozen=True, slots=True)
class SendConfig:
    char_gap_ms: int = 30
    verify_timeout_s: float = 1.0
    max_retries: int = 2


@dataclass(frozen=True, slots=True)
class InboxConfig:
    poll_interval_s: float = 0.5
    merge_window_ms: int = 1500
    stale_after_s: int = 120
    # C-28：同会话连发时先等一小段安静期再调 relay，连发合成一轮。
    # 0 = 关闭（旧行为）；生产 config.toml 已设为 15000（R4 的连发口径）。
    debounce_ms: int = 0


@dataclass(frozen=True, slots=True)
class SupervisorConfig:
    heartbeat_s: float = 20.0
    stall_check_s: float = 60.0
    stall_threshold_s: float = 180.0


@dataclass(frozen=True, slots=True)
class RolloutConfig:
    """灰度：shadow（只读比对）/ partial（按 chat 哈希）/ full（全量）。"""

    mode: str = "shadow"
    partial_ratio: float = 0.1


@dataclass(frozen=True, slots=True)
class Settings:
    account_id: str
    paths: Paths
    relay: RelayConfig = field(default_factory=RelayConfig)
    send: SendConfig = field(default_factory=SendConfig)
    inbox: InboxConfig = field(default_factory=InboxConfig)
    supervisor: SupervisorConfig = field(default_factory=SupervisorConfig)
    rollout: RolloutConfig = field(default_factory=RolloutConfig)

    @classmethod
    def load(cls, path: Path, env: dict[str, str] | None = None) -> "Settings":
        raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        env = env if env is not None else dict(os.environ)

        account = raw.get("account") or {}
        paths = raw.get("paths") or {}
        relay = raw.get("relay") or {}
        send = raw.get("send") or {}
        inbox = raw.get("inbox") or {}
        sup = raw.get("supervisor") or {}
        ro = raw.get("rollout") or {}

        return cls(
            account_id=str(account.get("id") or ""),
            paths=Paths(
                wechat_data=Path(paths.get("wechat_data") or ""),
                sticker_root=Path(paths["sticker_root"]) if paths.get("sticker_root") else None,
                state_dir=Path(paths.get("state_dir") or "state"),
                log_dir=Path(paths.get("log_dir") or "logs"),
            ),
            relay=RelayConfig(
                base_url=str(env.get("WB_RELAY_URL", relay.get("base_url", "http://127.0.0.1:8787"))),
                timeout_s=float(relay.get("timeout_s", 180.0)),
            ),
            send=SendConfig(
                char_gap_ms=int(send.get("char_gap_ms", 30)),
                verify_timeout_s=float(send.get("verify_timeout_s", 1.0)),
                max_retries=int(send.get("max_retries", 2)),
            ),
            inbox=InboxConfig(
                poll_interval_s=float(inbox.get("poll_interval_s", 0.5)),
                merge_window_ms=int(inbox.get("merge_window_ms", 1500)),
                stale_after_s=int(inbox.get("stale_after_s", 120)),
                debounce_ms=int(inbox.get("debounce_ms", 0)),
            ),
            supervisor=SupervisorConfig(
                heartbeat_s=float(sup.get("heartbeat_s", 20.0)),
                stall_check_s=float(sup.get("stall_check_s", 60.0)),
                stall_threshold_s=float(sup.get("stall_threshold_s", 180.0)),
            ),
            rollout=RolloutConfig(
                mode=str(ro.get("mode", "shadow")),
                partial_ratio=float(ro.get("partial_ratio", 0.1)),
            ),
        )
