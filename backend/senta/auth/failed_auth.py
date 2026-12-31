"""失败认证限速（SDA-SEC-001，1.0.16）：按主体（IP/密钥指纹/设备）滑动窗口计数，
超阈值锁定并告警——防在线爆破 API Key 与设备签名。

与请求级限流（governance/ratelimit.py）分离：那个按租户配额限流，
这个只管"认证失败"这一安全事件；锁定只挡认证，不挡观测端点。
"""

from __future__ import annotations

import time
from collections import defaultdict, deque
from dataclasses import dataclass


@dataclass(frozen=True)
class LockoutVerdict:
    locked: bool
    failures: int
    retry_after_seconds: int


class FailedAuthLimiter:
    """认证失败滑动窗口：窗口内失败 ≥ threshold → 锁定 lock_seconds。"""

    def __init__(self, threshold: int = 5, window_seconds: float = 300.0,
                 lock_seconds: float = 900.0, clock=time.monotonic) -> None:
        self.threshold = threshold
        self.window_seconds = window_seconds
        self.lock_seconds = lock_seconds
        self._clock = clock
        self._failures: dict[str, deque] = defaultdict(deque)
        self._locked_until: dict[str, float] = {}

    def check(self, subject: str) -> LockoutVerdict:
        now = self._clock()
        until = self._locked_until.get(subject, 0.0)
        if until > now:
            return LockoutVerdict(True, self.threshold, int(until - now) + 1)
        return LockoutVerdict(False, len(self._prune(subject, now)), 0)

    def record_failure(self, subject: str) -> LockoutVerdict:
        now = self._clock()
        bucket = self._prune(subject, now)
        bucket.append(now)
        if len(bucket) >= self.threshold:
            self._locked_until[subject] = now + self.lock_seconds
            return LockoutVerdict(True, len(bucket), int(self.lock_seconds) + 1)
        return LockoutVerdict(False, len(bucket), 0)

    def record_success(self, subject: str) -> None:
        self._failures.pop(subject, None)
        self._locked_until.pop(subject, None)

    def _prune(self, subject: str, now: float):
        bucket = self._failures[subject]
        cutoff = now - self.window_seconds
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        return bucket
