"""单实例保护：同一份桥接只允许跑一个进程。

2026-12-18 C-11：桌面启动器与 watchdog 曾分别拉起旧/新两套桥接，
同一条微信消息被转发两遍。除了统一起动脚本，桥接自己也必须拒绝第二份。

Windows 用命名互斥体（Local\\ 作用域，每个登录会话一个）；进程退出或
句柄关闭时由系统自动释放，不会留下锁文件。
"""

from __future__ import annotations

import sys

ERROR_ALREADY_EXISTS = 183


class AlreadyRunning(RuntimeError):
    """已经有同一名字的桥接在跑。"""


class InstanceLock:
    def __init__(self, name: str) -> None:
        self.name = name
        self._handle = None
        if sys.platform != "win32":
            return
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = wintypes.HANDLE
        k32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        handle = k32.CreateMutexW(None, False, name)
        if not handle:
            raise OSError(ctypes.get_last_error(), f"CreateMutexW({name}) failed")
        err = ctypes.get_last_error()
        if err == ERROR_ALREADY_EXISTS:
            k32.CloseHandle(handle)
            raise AlreadyRunning(name)
        self._handle = handle

    def release(self) -> None:
        if self._handle is None:
            return
        if sys.platform == "win32":
            import ctypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CloseHandle(self._handle)
        self._handle = None

    def __enter__(self) -> "InstanceLock":
        return self

    def __exit__(self, *_a) -> None:
        self.release()
