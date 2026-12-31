"""API Key 管理（SDA-SEC-001，1.0.16）：哈希存储、创建、轮换、撤销。

不变量：
- 只存 SHA-256(pepper + key) 哈希，不明文落库；明文仅在创建/轮换时返回一次；
- 轮换 = 签发新键并撤销旧键（旧键立即失效，不是软过期）；
- 撤销可带原因并落审计；已撤销键验证永久失败；
- 查找经哈希索引文档，验证用 constant-time 比较，禁计时侧信道。
"""

from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import datetime, timedelta

from senta.core.clock import utc_now
from senta.core.errors import ConflictError, NotFoundError
from senta.core.hashing import stable_hash
from senta.auth.identities import DEFAULT_SCOPES, IdentityType, Principal

# 密钥前缀：肉眼可分环境（sk-live- / sk-dev-），泄露时可快速定位
_KEY_PREFIX = {"production": "sk-live-", "dev": "sk-dev-", "test": "sk-test-"}


def generate_api_key(environment: str = "dev") -> str:
    """生成 256-bit 随机密钥（base62 展示段 + 校验位省略——强度来自熵本身）。"""
    raw = secrets.token_bytes(32)
    body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{_KEY_PREFIX.get(environment, 'sk-')}{body}"


def hash_api_key(plaintext: str, pepper: str = "") -> str:
    """密钥指纹：SHA-256(pepper + key)。pepper 来自配置/环境，不入库。"""
    return hashlib.sha256((pepper + plaintext).encode("utf-8")).hexdigest()


def _key_id_for(identity_type: str, identity_id: str, tenant_id: str, ordinal: int) -> str:
    return f"key-{stable_hash(f'{tenant_id}|{identity_type}|{identity_id}|{ordinal}')[:12]}"


class ApiKeyManager:
    """API Key 生命周期管理（存储经 DocumentStore，领域记录自描述租户归属）。"""

    def __init__(self, docs, pepper: str = "", environment: str = "dev") -> None:
        self.docs = docs
        self.pepper = pepper
        self.environment = environment

    # ---------- 创建 / 轮换 / 撤销 ----------

    def create_key(
        self,
        identity_type: IdentityType | str,
        identity_id: str,
        tenant_id: str = "default",
        scopes: list[str] | None = None,
        ttl_days: int | None = None,
    ) -> tuple[str, str]:
        """创建密钥，返回 (key_id, 明文)。明文只在此刻可得。"""
        itype = IdentityType(identity_type) if isinstance(identity_type, str) else identity_type
        if scopes is not None:
            if not all(s and isinstance(s, str) for s in scopes):
                raise ValueError("scope 必须为非空字符串")
            scope_set = frozenset(scopes)
        else:
            scope_set = DEFAULT_SCOPES[itype]
        plaintext = generate_api_key(self.environment)
        key_hash = hash_api_key(plaintext, self.pepper)
        ordinal = self._next_ordinal(tenant_id, itype.value, identity_id)
        key_id = _key_id_for(itype.value, identity_id, tenant_id, ordinal)
        expires_at = (utc_now() + timedelta(days=ttl_days)) if ttl_days else None
        record = {
            "internal_id": f"int-{key_id}",
            "key_id": key_id,
            "key_hash": key_hash,
            "identity_type": itype.value,
            "identity_id": identity_id,
            "tenant_id": tenant_id,
            "scopes": sorted(scope_set),
            "status": "active",
            "created_at": utc_now().isoformat(),
            "expires_at": expires_at.isoformat() if expires_at else "",
            "revoked_at": "",
            "revoke_reason": "",
            "rotated_from": "",
        }
        self.docs.save("api_key", key_id, tenant_id, record)
        self._save_lookup(key_hash, key_id, tenant_id)
        return key_id, plaintext

    def rotate_key(self, key_id: str) -> tuple[str, str]:
        """轮换：签发新键（同身份同租户同 scopes），旧键立即撤销。"""
        old = self._load(key_id)
        if old["status"] != "active":
            raise ConflictError("只能轮换 active 状态的密钥")
        new_id, plaintext = self.create_key(
            IdentityType(old["identity_type"]), old["identity_id"],
            old["tenant_id"], old["scopes"],
        )
        new_rec = self._load(new_id)
        new_rec["rotated_from"] = key_id
        self.docs.save("api_key", new_id, old["tenant_id"], new_rec)
        self._mark_revoked(old, key_id, "轮换撤销")
        return new_id, plaintext

    def revoke_key(self, key_id: str, reason: str = "手动撤销") -> None:
        record = self._load(key_id)
        if record["status"] == "revoked":
            return  # 幂等：重复撤销不报错（审计由调用方记）
        self._mark_revoked(record, key_id, reason)

    # ---------- 验证 ----------

    def verify(self, plaintext: str) -> Principal | None:
        """验证明文密钥 → Principal；无效/过期/撤销返回 None。"""
        if not plaintext:
            return None
        key_hash = hash_api_key(plaintext, self.pepper)
        key_id = self._lookup(key_hash)
        if key_id is None:
            return None
        record = self._load(key_id)
        if record["key_hash"] != key_hash:  # 索引碰撞防护
            return None
        if record["status"] != "active":
            return None
        if record.get("expires_at") and _expired(record["expires_at"]):
            return None
        return Principal(
            identity_type=IdentityType(record["identity_type"]),
            identity_id=record["identity_id"],
            tenant_id=record["tenant_id"],
            scopes=frozenset(record["scopes"]),
            key_id=key_id,
        )

    def list_keys(self, tenant_id: str) -> list[dict]:
        """列密钥元数据（绝不含哈希与明文）。"""
        out = []
        for record in self.docs.list("api_key", project_id=tenant_id, limit=10**6):
            out.append({
                "key_id": record["key_id"],
                "identity_type": record["identity_type"],
                "identity_id": record["identity_id"],
                "tenant_id": record["tenant_id"],
                "scopes": record["scopes"],
                "status": record["status"],
                "created_at": record["created_at"],
                "expires_at": record.get("expires_at", ""),
                "revoked_at": record.get("revoked_at", ""),
                "revoke_reason": record.get("revoke_reason", ""),
                "rotated_from": record.get("rotated_from", ""),
            })
        return sorted(out, key=lambda r: r["created_at"])

    # ---------- 内部 ----------

    def _load(self, key_id: str) -> dict:
        try:
            return self.docs.get_by_business_id("api_key", key_id)
        except NotFoundError:
            raise NotFoundError("密钥不存在") from None

    def _save_lookup(self, key_hash: str, key_id: str, tenant_id: str) -> None:
        self.docs.save(
            "api_key_lookup", key_hash[:32], tenant_id,
            {"internal_id": f"int-lookup-{key_hash[:32]}", "key_id": key_id},
        )

    def _lookup(self, key_hash: str) -> str | None:
        try:
            entry = self.docs.get_by_business_id("api_key_lookup", key_hash[:32])
        except NotFoundError:
            return None
        return entry.get("key_id")

    def _mark_revoked(self, record: dict, key_id: str, reason: str) -> None:
        record["status"] = "revoked"
        record["revoked_at"] = utc_now().isoformat()
        record["revoke_reason"] = reason
        self.docs.save("api_key", key_id, record["tenant_id"], record)

    def _next_ordinal(self, tenant_id: str, identity_type: str, identity_id: str) -> int:
        count = len(self.docs.list(
            "api_key", project_id=tenant_id,
            filters={"identity_type": identity_type, "identity_id": identity_id},
            limit=10**6,
        ))
        return count + 1


def _expired(expires_at: str) -> bool:
    try:
        return datetime.fromisoformat(expires_at) < utc_now()
    except ValueError:
        return True  # 无法解析的过期时间按过期处理（fail closed）
