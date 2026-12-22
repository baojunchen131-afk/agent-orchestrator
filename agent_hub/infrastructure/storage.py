"""同目录原子发布，目录和序列化由调用方负责。"""
import os
import secrets
from pathlib import Path


def atomic_write(path: Path, data: str | bytes, *, private: bool = False, sync: bool = False) -> None:
    """完整写入后替换目标。普通文件遵循 umask，私有文件固定为 0600。"""
    raw = data.encode("utf-8") if isinstance(data, str) else data
    tmp = path.with_name(f".hub-{secrets.token_hex(16)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    # 创建失败时没有临时文件的所有权，不能进入清理分支。
    fd = os.open(tmp, flags, 0o600 if private else 0o666)
    try:
        try:
            if private:
                os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb", closefd=False) as stream:
                stream.write(raw)
                if sync:
                    stream.flush()
                    os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
