"""统一错误模型。API 层统一序列化为 {error:{code,message,retryable,details}}。"""

from __future__ import annotations

from typing import Any


class SDAError(Exception):
    """所有 SDA 错误的基类。

    国际化契约（SDA-I18N-001）：code 稳定不翻译；message 支持按 locale 渲染——
    带 message_key 的错误经目录输出 locale message（参数走 message_params），
    未带 key 的错误保留构造时传入的原文（兼容存量调用方）。
    """

    code = "sda_error"
    retryable = False

    def __init__(self, message: str, details: dict[str, Any] | None = None,
                 message_key: str = "", message_params: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}
        self.message_key = message_key
        self.message_params = message_params or {}

    def to_envelope(self, locale: str = "zh-CN") -> dict[str, Any]:
        message = self.message
        if self.message_key:
            from senta.i18n import t

            message = t(self.message_key, locale, **self.message_params)
        return {
            "error": {
                "code": self.code,
                "message": message,
                "retryable": self.retryable,
                "details": self.details,
            }
        }


class ValidationError(SDAError):
    code = "validation_error"


class NotFoundError(SDAError):
    code = "not_found"


class ConflictError(SDAError):
    code = "conflict"


class PermissionDeniedError(SDAError):
    code = "permission_denied"


class HighRiskBlockedError(SDAError):
    code = "high_risk_blocked"


class BudgetExceededError(SDAError):
    code = "budget_exceeded"
    retryable = False


class RateLimitExceededError(SDAError):
    code = "rate_limited"
    retryable = True


class ModelUnavailableError(SDAError):
    code = "model_unavailable"
    retryable = True


class DeviceUnavailableError(SDAError):
    """设备不可用（离线/故障/未连接）：硬件调用 503 语义（SDA-CON-003）。"""

    code = "device_unavailable"
    retryable = True


class AuthenticationError(SDAError):
    """认证失败（密钥/令牌无效、设备签名不符、nonce 重放）：401 语义（SDA-SEC-001）。"""

    code = "unauthorized"
    retryable = False


class InsufficientScopeError(SDAError):
    """已认证但权限范围不足（管理面与普通面分离）：403 语义（SDA-SEC-001）。"""

    code = "insufficient_scope"
    retryable = False


class EnrollmentStateError(SDAError):
    """入网状态机违规（配对码过期/已用/请求已决断/设备已撤销）：409 语义（SDA-SEC-002）。"""

    code = "enrollment_state"
    retryable = False


def error_envelope(
    code: str, message: str, retryable: bool = False, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "error": {
            "code": code, "message": message, "retryable": retryable,
            "details": details or {},
        }
    }
