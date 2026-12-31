"""滑动窗口限流器（SDA-DEP-002）：按租户/IP 维度控制请求速率。

- 滑动窗口（不是固定窗口）：窗口内请求数达到上限即拒绝，避免固定窗口的"边界双倍突发"；
- 线程安全：API 多线程并发下计数不丢；
- 拒绝时给 retry_after_seconds（最早一个请求滑出窗口的等待时间），客户端可礼貌重试；
- 内存态：单实例部署够用；多实例需外置共享存储（Redis 类），接口已按 key 抽象可平移。
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass


@dataclass
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: float = 0.0

    def to_dict(self) -> dict:
        return {
            "allowed": self.allowed, "limit": self.limit,
            "remaining": self.remaining,
            "retry_after_seconds": round(self.retry_after_seconds, 3),
        }


class RateLimiter:
    """滑动窗口限流：window_seconds 内最多 limit 次（key 维度）。"""

    def __init__(self, limit: int, window_seconds: float = 60.0) -> None:
        if limit <= 0:
            raise ValueError("limit 必须为正整数")
        self.limit = int(limit)
        self.window_seconds = float(window_seconds)
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, now: float | None = None) -> RateLimitResult:
        """记录一次请求并返回是否放行。now 可注入（测试用）。"""
        moment = time.monotonic() if now is None else now
        with self._lock:
            hits = self._hits[key]
            cutoff = moment - self.window_seconds
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.limit:
                retry_after = max(0.0, hits[0] + self.window_seconds - moment)
                return RateLimitResult(allowed=False, limit=self.limit, remaining=0,
                                       retry_after_seconds=retry_after)
            hits.append(moment)
            return RateLimitResult(allowed=True, limit=self.limit,
                                   remaining=self.limit - len(hits))

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)

    def stats(self) -> dict:
        with self._lock:
            return {"limit": self.limit, "window_seconds": self.window_seconds,
                    "active_keys": len(self._hits)}
