"""客户账号持久映射（SDA 2.0.0，2026-11-08 按用户澄清补齐）。

边界
----
用户所说「不要改动后端账号体系」，指的是**不要把认证体系写死为本机登录**——
将来商业化要接真正的邮箱密码登录。它**不**意味着「不介入后端、不存数据」。
相反，用户明确要求：项目上下文必须持久化，可反复查看 / 修改 / 分享；
即使应用被删除，只要账号没有注销，凭稳定身份仍能看到完整记录。

因此本模块只加一层**可替换的身份解析层**：
  * 内测码 ``invite``  → 匿名账户（沿用现有匿名凭据语义），但落库可恢复；
  * 本机账户 ``local`` → 一个持久的「真实账户」标识，落库，数据不随前端清除而删。

所有项目 / 决策 / 消息 / 证据 / 复盘本就按 ``tenant_id`` 持久化在 SQLite / MySQL，
只要稳定标识能解析回同一 ``tenant_id``，完整记录即可恢复并继续查改分享。
所以这里补的是**恢复能力**，不是重新发明存储。

严格不改动
----------
``TokenService`` / ``get_principal`` / ``ensure_project_tenant`` / ``customer_guard``
及任何租户隔离、令牌签发与刷新逻辑一律不动；``bootstrap`` 仅在显式携带
``account_key`` 时走本层，未携带时保持原有随机匿名行为（向后兼容，现有测试不受影响）。

将来接邮箱密码登录
------------------
只需替换本解析层：用「邮箱 + 密码哈希」换同一个 ``tenant_id``，
数据归属与存储层完全不动，因此不会产生商业化适配问题。

安全
----
稳定标识明文**不落库**：只用服务端持久化 pepper 做 HMAC-SHA256 派生索引。
pepper 源于 ``customer_config()`` 中由 storage 持久化 seed 派生的 ``auth.pepper``，
服务重启后不变，映射跨重启可恢复。内测阶段的稳定标识等价于「账号名 + 口令」
合一，请勿使用可猜测的公开值；商业化必须换成邮箱密码 + 哈希 + 找回流程。
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from datetime import datetime, timezone
from typing import Any

from senta.auth.identities import IdentityType, Principal, SCOPE_READ, SCOPE_WRITE
from senta.core.errors import ValidationError

_PREFIX = "account:v2:"
_MODES = frozenset({"invite", "local"})
_MAX_KEY_LEN = 128
_MIN_KEY_LEN = 4


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


class AccountRegistry:
    """稳定标识 ↔ 持久租户 的解析与登记。落在既有 ``kv_store``，无需新表或迁移。"""

    def __init__(self, app) -> None:
        self._kv = app.state.kernel.storage.kv()
        cfg = app.state.config.get("auth", {}) or {}
        # 生产由持久化 seed 派生，重启不变；框架直连测试用 token_secret 兜底。
        self._pepper = str(cfg.get("pepper") or cfg.get("token_secret") or "senta-account-pepper-fallback")

    def _index(self, mode: str, key: str) -> str:
        digest = hmac.new(self._pepper.encode(), f"{mode}:{key}".encode(), hashlib.sha256).hexdigest()
        return _PREFIX + digest

    @staticmethod
    def _scopes():
        # 与既有 bootstrap 完全一致：客户会话只有读写范围，绝不继承管理/设备范围。
        return frozenset({SCOPE_READ, SCOPE_WRITE})

    def resolve(self, mode: str, key: str) -> tuple[Principal, dict[str, Any]]:
        """解析（命中即恢复）或创建（未命中即登记）一个持久账户。

        Returns ``(Principal, public_info)``；``public_info`` 不含稳定标识明文，
        可安全返回给前端展示。
        """
        if mode not in _MODES:
            raise ValidationError("account_mode 仅支持 invite / local")
        norm = str(key or "").strip()[:_MAX_KEY_LEN]
        if len(norm) < _MIN_KEY_LEN:
            raise ValidationError("稳定标识至少 4 个字符")
        idx = self._index(mode, norm)
        now = time.time()
        record = self._kv.get(idx)
        if isinstance(record, dict) and record.get("tenant_id"):
            # 恢复：复用既有 tenant_id，原项目 / 决策 / 消息 / 证据 / 复盘全部仍在。
            record["last_seen"] = _iso(now)
            self._kv.set(idx, record)
            recovered = True
        else:
            is_anonymous = mode == "invite"
            identity = ("anon-" if is_anonymous else "acct-") + secrets.token_hex(16)
            record = {
                "account_id": identity,
                "tenant_id": identity,
                "credential_type": "anonymous" if is_anonymous else "local_account",
                "binding": mode,
                "created_at": _iso(now),
                "last_seen": _iso(now),
            }
            self._kv.set(idx, record)
            recovered = False
        principal = Principal(
            identity_type=IdentityType.USER,
            identity_id=record["account_id"],
            tenant_id=record["tenant_id"],
            scopes=self._scopes(),
        )
        public = {k: record[k] for k in ("account_id", "credential_type", "binding", "created_at")}
        public["recovered"] = recovered
        return principal, public
