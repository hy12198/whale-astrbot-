"""C-11：同一份桥接只能跑一个进程。"""

import uuid

import pytest

from bridge.single_instance import AlreadyRunning, InstanceLock


def test_second_instance_is_refused_until_release():
    name = "Local\\WhaleBridgeTest-" + uuid.uuid4().hex
    first = InstanceLock(name)
    try:
        with pytest.raises(AlreadyRunning):
            InstanceLock(name)
    finally:
        first.release()
    # 释放后可以再次获取（进程退出/句柄关闭后系统自动释放）
    again = InstanceLock(name)
    again.release()
