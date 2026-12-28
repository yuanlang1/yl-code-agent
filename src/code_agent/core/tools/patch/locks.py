import threading
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unicodedata import normalize


def path_key(path: Path) -> tuple[str, ...]:
    """在大小写不敏感的工作区也对等价路径使用相同的锁。"""
    return tuple(normalize("NFC", part).casefold() for part in path.parts)


class FileLockManager:
    """固定数量的进程内分段锁，按索引排序避免交叉等待。"""

    def __init__(self, stripes: int = 256) -> None:
        if stripes <= 0:
            raise ValueError("stripes must be positive")
        self._locks = tuple(threading.RLock() for _ in range(stripes))

    @contextmanager
    def acquire(self, paths: Iterable[Path]) -> Iterator[None]:
        indexes = {hash(path_key(path.resolve())) % len(self._locks) for path in paths}
        with ExitStack() as stack:
            for index in sorted(indexes):
                stack.enter_context(self._locks[index])
            yield


FILE_LOCKS = FileLockManager()
