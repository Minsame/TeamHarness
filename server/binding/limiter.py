"""鉴权失败限流：按 IP + key 前缀做进程内滑动窗口计数。

§12.4 基线：登录 / 鉴权失败 5 次锁 15 分钟。这里只维护进程内状态——
个人单机部署单进程够用；将来多副本部署要换成共享存储（Redis 等）。
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

# 窗口内允许的失败次数
MAX_FAILURES = 5
# 统计窗口（秒）
WINDOW_SECONDS = 15 * 60
# 触发后锁定时长（秒）
LOCK_SECONDS = 15 * 60


class FailureLimiter:
    """滑动窗口失败计数器。"""

    def __init__(
        self,
        max_failures: int = MAX_FAILURES,
        window_seconds: int = WINDOW_SECONDS,
        lock_seconds: int = LOCK_SECONDS,
    ) -> None:
        self._max = max_failures
        self._window = window_seconds
        self._lock = lock_seconds
        self._fails: dict[str, deque[float]] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}
        self._guard = threading.Lock()

    def _prune(self, bucket: deque[float], now: float) -> None:
        while bucket and now - bucket[0] > self._window:
            bucket.popleft()

    def is_locked(self, key: str) -> bool:
        """该键当前是否处于锁定期。"""
        now = time.time()
        with self._guard:
            until = self._locked_until.get(key)
            if until is None:
                return False
            if until > now:
                return True
            self._locked_until.pop(key, None)
            return False

    def record_failure(self, key: str) -> None:
        """记一次失败；达到阈值后锁定并清空窗口。"""
        now = time.time()
        with self._guard:
            bucket = self._fails[key]
            self._prune(bucket, now)
            bucket.append(now)
            if len(bucket) >= self._max:
                self._locked_until[key] = now + self._lock
                bucket.clear()

    def record_success(self, key: str) -> None:
        """鉴权通过：清空计数与锁定。"""
        with self._guard:
            self._fails.pop(key, None)
            self._locked_until.pop(key, None)

    def reset(self) -> None:
        """清空全部计数与锁定（测试隔离用）。"""
        with self._guard:
            self._fails.clear()
            self._locked_until.clear()


_global = FailureLimiter()


def global_limiter() -> FailureLimiter:
    """进程内全局限流器。"""
    return _global


__all__ = ["FailureLimiter", "global_limiter", "LOCK_SECONDS", "MAX_FAILURES", "WINDOW_SECONDS"]
