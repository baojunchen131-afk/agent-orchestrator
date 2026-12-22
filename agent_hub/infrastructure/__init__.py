"""公共锁和原子写入模块。"""
from .locking import exclusive_lock
from .storage import atomic_write

__all__ = ["exclusive_lock", "atomic_write"]
