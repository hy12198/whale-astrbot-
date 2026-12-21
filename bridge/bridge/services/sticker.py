"""表情包服务：附件发送统一走 C-22 的短时前台借用。

流程：
  1. 路径白名单 / 文件存在 / transport 闸
  2. driver.send_attachment(path, STICKER)
     - 0 号门已确认 vendor 的 UIA SendKeys 也会激活微信，附件没有纯后台路线；
     - C-22 会话负责 raise-only → 发图 → 最小化微信、恢复焦点；
     - 绝不最小化其他窗口。
  3. 返回给服务端 ack（由调用方处理）
"""

from __future__ import annotations

from pathlib import Path

from bridge.drivers.base import AttachmentKind, WeChatDriver
from bridge.models import SendResult


class StickerService:
    def __init__(self, driver: WeChatDriver, permission=None, allowed_root: Path | None = None) -> None:
        self._driver = driver
        self._permission = permission
        self._allowed_root = Path(allowed_root).resolve() if allowed_root else None

    def send(self, chat_id: str, path: Path) -> SendResult:
        path = Path(path)
        if self._allowed_root is not None:
            try:
                path.resolve().relative_to(self._allowed_root)
            except ValueError:
                return SendResult(ok=False, state="failed", reason="path_outside_sticker_root")
        if not path.is_file():
            return SendResult(ok=False, state="failed", reason="file_missing")
        if self._permission is not None and not self._permission(chat_id):
            return SendResult(ok=False, state="failed", reason="permission_denied")
        return self._driver.send_attachment(chat_id, path, AttachmentKind.STICKER)
