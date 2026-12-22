"""跨进程文件锁。"""
import fcntl
import os
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def exclusive_lock(path: Path, *, mode: str = "a", nofollow: bool = False):
    """在调用方指定的锁文件上独占加锁，预览锁拒绝符号链接。"""
    def open_private(name, flags):
        return os.open(name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)

    with open(path, mode, opener=open_private if nofollow else None) as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        try:
            yield stream
        finally:
            fcntl.flock(stream, fcntl.LOCK_UN)
