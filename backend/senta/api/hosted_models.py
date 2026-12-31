"""Hosted model boundary: reserve before calling, settle known usage afterwards.

2.0.1 keeps uncertain charges reserved; known provider rejection costs zero.
Legacy permanent reservation counters are retained as history, not reused as bills.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import math
import secrets
import threading
from datetime import datetime, timezone

from senta.core.errors import BudgetExceededError, ModelUnavailableError, ValidationError

request_owner = contextvars.ContextVar("senta_request_owner", default={})


class HostedModelBoundary:
    def __init__(self, app):
        self.app = app
        self.storage = app.state.kernel.storage
        self.lock = threading.RLock()

    @staticmethod
    def fingerprint(adapter):
        return hashlib.sha256(adapter.api_key.encode()).hexdigest()[:16]

    def status(self, name):
        adapter = self.app.state.gateway.adapters.get(name)
        if adapter is None:
            return {"verification_status": "not_configured"}
        inner = getattr(adapter, "inner", adapter)
        status = self.storage.kv().get("provider-health:" + name) or {}
        if status.get("key_fingerprint") != self.fingerprint(inner):
            return {"verification_status": "configured_not_yet_verified", "model": inner.chat_model}
        result = {key: value for key, value in status.items() if key != "key_fingerprint"}
        result["current_key_checked"] = True
        if result.get("verification_status") == "verified":
            try:
                checked = datetime.fromisoformat(result.get("last_checked", ""))
                age = (datetime.now(timezone.utc) - checked).total_seconds()
                fresh = 0 <= age <= 600
            except (TypeError, ValueError):
                fresh = False
            if not fresh:
                result.update(verification_status="configured_not_yet_verified", verification_expired=True)
        return result

    def mark(self, adapter, status, http_status=None):
        self.storage.kv().set("provider-health:" + adapter.name, {
            "verification_status": status, "model": adapter.chat_model,
            "key_fingerprint": self.fingerprint(adapter), "http_status": http_status,
            "last_checked": datetime.now(timezone.utc).isoformat(),
        })

    def unavailable(self, name):
        """Short circuit known bad endpoints for ten minutes; a new key bypasses it."""
        status = self.status(name)
        if status.get("verification_status") not in {"authentication_failed", "unavailable"}:
            return False
        try:
            checked = datetime.fromisoformat(status.get("last_checked", ""))
            return (datetime.now(timezone.utc) - checked).total_seconds() < 600
        except (TypeError, ValueError):
            return False

    def _seed_month(self, key, month, limit):
        """One-time additive migration from audit, never erase old counters or data."""
        marker = key + ":seeded"
        if self.storage.kv().get(marker):
            return
        owner = secrets.token_hex(12)
        acquire = getattr(self.storage, "acquire_lock", None)
        if acquire and not acquire(marker, owner, 30):
            raise ValidationError("费用统计正在初始化，请稍后再试；尚未请求模型")
        try:
            with self.lock:
                if self.storage.kv().get(marker):
                    return
                total = 0
                calls = self.app.state.kernel.docs.list("model_call", limit=10**6)
                for row in calls:
                    if not str(row.get("created_at", "")).startswith(month) or row.get("cache_hit"):
                        continue
                    error = str(row.get("error") or "")
                    if row.get("status") == "failed" and any("HTTP " + str(c) in error for c in (400,401,402,403,404,405,422,429)):
                        continue
                    cost = row.get("cost_cny")
                    if isinstance(cost, (int, float)) and math.isfinite(cost) and cost > 0:
                        total += math.ceil(cost * 1_000_000)
                    elif row.get("status") in {"succeeded", "invalid_response"}:
                        tokens = int(row.get("input_tokens", 0)) + int(row.get("output_tokens", 0))
                        total += max(1, math.ceil(tokens * (68 if row.get("adapter") == "kimi" else 9.6)))
                    elif row.get("status") == "failed":
                        # Old audit cannot prove a timeout was free; retain a conservative amount.
                        total += 1_000_000
                if total:
                    if hasattr(self.storage, "consume_quota"):
                        self.storage.consume_quota(key, total, max(limit, total), 40 * 86400)
                    else:
                        self.storage.kv().set(key, total, 40 * 86400)
                self.storage.kv().set(marker, {"seed_micro_cny": total, "source": "old_model_audit"}, 40 * 86400)
        finally:
            if acquire:
                self.storage.release_lock(marker, owner)

    def reserve(self, name, request, images=None):
        data = json.dumps(request.messages, ensure_ascii=False)
        byte_count = len(data.encode("utf-8"))
        if byte_count > 120000 or request.max_tokens > 8192:
            raise ValidationError("本次模型输入或输出上限过大，请精简当前背景后重试；原资料仍保留")
        image_tokens = 0
        for image in images or []:
            if not isinstance(image, str) or not image.startswith("data:image/") or len(image) > 6 * 1024 * 1024:
                raise ValidationError("图片理解仅支持不超过约4MiB的本地图片，请先压缩原件；原件仍可保存")
            image_tokens += 65536
        tokens = byte_count + request.max_tokens + image_tokens
        amount = max(1, math.ceil(tokens * (68.0 if name == "kimi" else 9.6)))
        cfg = self.app.state.config.get("client", {})
        limit = int(float(cfg.get("monthly_allowance_cny", 100)) * 1_000_000)
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        key = "vendor-settled-microcny-v201:" + month
        self._seed_month(key, month, limit)
        if hasattr(self.storage, "consume_quota"):
            admitted = self.storage.consume_quota(key, amount, limit, 40 * 86400)
        else:
            with self.lock:
                value = self.storage.kv().get(key) or 0
                admitted = value + amount <= limit
                if admitted:
                    self.storage.kv().set(key, value + amount, 40 * 86400)
        if not admitted:
            raise BudgetExceededError("本月已结算费用及未确认调用预留达到上限；没有发起新的模型请求")
        request.metadata = {**request_owner.get(), **request.metadata}
        request.metadata["allowance_reserved_micro_cny"] = amount
        return {"key": key, "ticket": secrets.token_hex(16), "reserved": amount}

    def settle(self, reservation, cost):
        if cost is None or not isinstance(cost, (int, float)) or not math.isfinite(cost) or cost < 0:
            return  # Unknown supplier usage stays reserved, not falsely refunded.
        charged = math.ceil(cost * 1_000_000)
        if hasattr(self.storage, "settle_quota"):
            self.storage.settle_quota(reservation["key"], reservation["ticket"], reservation["reserved"], charged)
        else:
            with self.lock:
                marker = "quota-settled:" + reservation["ticket"]
                if self.storage.kv().get(marker):
                    return
                value = int(self.storage.kv().get(reservation["key"]) or 0)
                self.storage.kv().set(reservation["key"], max(0, value - reservation["reserved"] + charged), 40 * 86400)
                self.storage.kv().set(marker, True, 45 * 86400)


class BoundedAdapter:
    """Actual provider calls only; gateway owns bounded cross-provider text failover."""
    def __init__(self, inner, boundary):
        self.inner = inner
        self.boundary = boundary

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def _call(self, method, request, images=None):
        if self.boundary.unavailable(self.inner.name):
            status = self.boundary.status(self.inner.name)
            code = status.get("http_status") or 503
            raise ModelUnavailableError("该供应商近期不可用，已跳过重复请求并检查备用模型", details={
                "provider": self.inner.name, "status_code": code, "ambiguous": False, "recorded": False})
        reservation = self.boundary.reserve(self.inner.name, request, images)
        try:
            response = method(request)
        except ModelUnavailableError as exc:
            code = (exc.details or {}).get("status_code")
            self.boundary.mark(self.inner, "authentication_failed" if code in (401, 403) else "unavailable", code)
            if not (exc.details or {}).get("ambiguous") and (code is not None or (exc.details or {}).get("recorded") is False):
                self.boundary.settle(reservation, 0)
            raise
        self.boundary.settle(reservation, response.cost_cny)
        self.boundary.mark(self.inner, "verified", 200)
        return response

    def chat(self, request):
        return self._call(self.inner.chat, request)

    def vision(self, request):
        return self._call(self.inner.vision, request, request.images)

    def speech_to_text(self, request):
        raise ModelUnavailableError("未配置可用的真实语音通道，请使用文字输入")

    def embed(self, texts):
        raise ModelUnavailableError("尚未配置真实嵌入端点；检索使用明确标注的本地文本方法")

    def rerank(self, query, documents):
        raise ModelUnavailableError("尚未配置真实重排端点")
