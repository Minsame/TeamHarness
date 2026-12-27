"""鉴权失败限流器测试（§12.4：5 次失败锁 15 分钟）。"""

from __future__ import annotations

from server.binding.limiter import FailureLimiter


def test_not_locked_initially() -> None:
    limiter = FailureLimiter()
    assert limiter.is_locked("k1") is False


def test_locks_after_threshold() -> None:
    limiter = FailureLimiter(max_failures=5, window_seconds=900, lock_seconds=900)
    for _ in range(5):
        limiter.record_failure("k1")
    assert limiter.is_locked("k1") is True


def test_distinct_buckets_independent() -> None:
    limiter = FailureLimiter(max_failures=2, window_seconds=900, lock_seconds=900)
    limiter.record_failure("k1")
    limiter.record_failure("k1")
    assert limiter.is_locked("k1") is True
    assert limiter.is_locked("k2") is False


def test_success_resets_counter() -> None:
    limiter = FailureLimiter(max_failures=5, window_seconds=900, lock_seconds=900)
    limiter.record_failure("k1")
    limiter.record_failure("k1")
    limiter.record_success("k1")
    for _ in range(5):
        limiter.record_failure("k1")
    assert limiter.is_locked("k1") is True


def test_success_clears_lock() -> None:
    limiter = FailureLimiter(max_failures=1, window_seconds=900, lock_seconds=900)
    limiter.record_failure("k1")
    assert limiter.is_locked("k1") is True
    limiter.record_success("k1")
    assert limiter.is_locked("k1") is False


def test_window_drops_old_failures() -> None:
    limiter = FailureLimiter(max_failures=3, window_seconds=1, lock_seconds=900)
    limiter.record_failure("k1")
    limiter.record_failure("k1")
    import time

    time.sleep(1.1)
    limiter.record_failure("k1")
    assert limiter.is_locked("k1") is False
