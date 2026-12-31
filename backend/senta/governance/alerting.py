"""错误告警（SDA-DEP-002）：窗口内错误数超阈值即告警，带冷却防轰炸。

- 滑动窗口计数：按错误类型（kind）分别统计；
- 阈值触发：窗口内错误数 >= threshold → 生成 Alert（一次性，不重复）；
- 冷却：同一 kind 在 cooldown_seconds 内不重复告警（防告警风暴）；
- 通知通道：sink 回调（审计落库/日志）+ 可选 webhook_url（HTTP POST，失败只记不抛——
  告警通道自己坏掉不能把主链路带崩）；
- 告警列表可查询（/metrics 与运维排查用）。
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class Alert:
    alert_id: str
    kind: str
    count: int
    window_seconds: float
    threshold: int
    first_seen: float
    triggered_at: float
    detail: dict = field(default_factory=dict)
    notified: bool = False

    def to_dict(self) -> dict:
        return {
            "alert_id": self.alert_id, "kind": self.kind, "count": self.count,
            "window_seconds": self.window_seconds, "threshold": self.threshold,
            "first_seen": self.first_seen, "triggered_at": self.triggered_at,
            "detail": dict(self.detail), "notified": self.notified,
        }


class AlertManager:
    def __init__(
        self,
        error_threshold: int = 10,
        window_seconds: float = 60.0,
        cooldown_seconds: float = 300.0,
        webhook_url: str = "",
        sink: Callable[[Alert], None] | None = None,
    ) -> None:
        if error_threshold <= 0:
            raise ValueError("error_threshold 必须为正整数")
        self.error_threshold = int(error_threshold)
        self.window_seconds = float(window_seconds)
        self.cooldown_seconds = float(cooldown_seconds)
        self.webhook_url = webhook_url
        self.sink = sink
        self._errors: dict[str, deque[float]] = defaultdict(deque)
        self._alerts: list[Alert] = []
        self._last_alert_at: dict[str, float] = {}
        self._lock = threading.Lock()
        self._seq = 0

    def record_error(self, kind: str, detail: dict | None = None,
                     now: float | None = None) -> Alert | None:
        """记录一次错误；超阈值（且过冷却）返回新 Alert，否则 None。"""
        moment = time.monotonic() if now is None else now
        with self._lock:
            errors = self._errors[kind]
            cutoff = moment - self.window_seconds
            while errors and errors[0] <= cutoff:
                errors.popleft()
            errors.append(moment)
            if len(errors) < self.error_threshold:
                return None
            last = self._last_alert_at.get(kind)
            if last is not None and moment - last < self.cooldown_seconds:
                return None  # 冷却中：已告警过，不重复轰炸
            self._last_alert_at[kind] = moment
            self._seq += 1
            alert = Alert(
                alert_id=f"ALERT-{self._seq:06d}", kind=kind, count=len(errors),
                window_seconds=self.window_seconds, threshold=self.error_threshold,
                first_seen=errors[0], triggered_at=moment, detail=dict(detail or {}),
            )
            self._alerts.append(alert)
        # 通知在锁外：sink/webhook 慢不阻塞错误记录主链路
        alert.notified = self._notify(alert)
        return alert

    def _notify(self, alert: Alert) -> bool:
        ok = True
        if self.sink is not None:
            try:
                self.sink(alert)
            except Exception:
                ok = False  # sink 失败不抛出（告警通道坏不拖垮主链路）
        if self.webhook_url:
            ok = self._post_webhook(alert) and ok
        return ok

    def _post_webhook(self, alert: Alert) -> bool:
        try:
            import httpx

            with httpx.Client(timeout=5.0) as client:
                resp = client.post(self.webhook_url, json=alert.to_dict())
                return resp.status_code < 400
        except Exception:
            return False

    def alerts(self) -> list[Alert]:
        with self._lock:
            return list(self._alerts)

    def error_counts(self) -> dict[str, int]:
        with self._lock:
            return {kind: len(hits) for kind, hits in self._errors.items() if hits}
