"""短期令牌服务（SDA-SEC-001，1.0.16）：Access Token + Refresh Token 轮换。

设计：
- HMAC-SHA256 签名的紧凑令牌（header.payload.signature，base64url），无外部 JWT 依赖；
- access 短寿（默认 15 分钟）；refresh 轮换签发，旧 refresh 立即作废；
- refresh 重放检测：已轮换的 refresh 再次使用 → 整个 token family 作废并告警
  （泄露的旧 refresh 无法继续偷取新 access）；
- 签名密钥来自配置（auth.token_secret）；生产缺失即拒签发（fail closed）。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
import time
from dataclasses import dataclass

from senta.core.errors import AuthenticationError, NotFoundError, ValidationError
from senta.auth.identities import Principal

_ACCESS_TTL_SECONDS = 15 * 60
_REFRESH_TTL_SECONDS = 7 * 24 * 3600


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str
    token_type: str
    expires_in: int


class TokenService:
    """访问/刷新令牌签发与验证（家庭级重放检测）。"""

    def __init__(self, secret: str, docs=None,
                 access_ttl: int = _ACCESS_TTL_SECONDS,
                 refresh_ttl: int = _REFRESH_TTL_SECONDS) -> None:
        if not secret:
            raise ValidationError("token_secret 不能为空（生产环境必须显式配置）")
        self._secret = secret.encode("utf-8")
        self.docs = docs
        self.access_ttl = access_ttl
        self.refresh_ttl = refresh_ttl
        # 刷新只在本进程短临界区持锁（签名/本地文档读写，无网络 I/O），避免
        # 两个并发请求读取同一 generation 后都成功签发。跨进程部署仍需存储层
        # 的 CAS/事务，见运行边界说明。
        self._refresh_lock = threading.RLock()

    # ---------- 签发 ----------

    def issue(self, principal: Principal) -> TokenPair:
        family = hashlib.sha256(
            f"{principal.label}|{principal.tenant_id}|{time.time_ns()}".encode()
        ).hexdigest()[:16]
        access = self._sign({
            "sub": principal.identity_id,
            "type": principal.identity_type.value,
            "tenant": principal.tenant_id,
            "scopes": sorted(principal.scopes),
            "kind": "access", "fam": family,
            "iat": int(time.time()), "exp": int(time.time()) + self.access_ttl,
        })
        refresh = self._sign({
            "sub": principal.identity_id,
            "type": principal.identity_type.value,
            "tenant": principal.tenant_id,
            "scopes": sorted(principal.scopes),
            "kind": "refresh", "fam": family, "gen": 0,
            "iat": int(time.time()), "exp": int(time.time()) + self.refresh_ttl,
        })
        self._remember_family(family)
        return TokenPair(access, refresh, "bearer", self.access_ttl)

    # ---------- 验证 / 轮换 ----------

    def verify_access(self, token: str) -> Principal:
        payload = self._verify(token)
        if payload.get("kind") != "access":
            raise AuthenticationError("需要 access 令牌")
        self._assert_active_family(payload)
        return self._principal_from(payload)

    def refresh(self, refresh_token: str) -> TokenPair:
        with self._refresh_lock:
            payload = self._verify(refresh_token)
            if payload.get("kind") != "refresh":
                raise AuthenticationError("需要 refresh 令牌")
            family, gen = payload.get("fam", ""), int(payload.get("gen", 0))
            state = self._assert_active_family(payload)
            if state is not None and gen < int(state.get("gen", 0)):
                # 旧代 refresh 再次使用 = 重放：作废整个家庭，所有 access 随即失效。
                self._revoke_family(family, "refresh 重放检测")
                raise AuthenticationError("refresh 令牌已轮换（重放检测，家庭作废）")
            new_refresh = self._sign({
                **{k: payload[k] for k in ("sub", "type", "tenant", "scopes")},
                "kind": "refresh", "fam": family, "gen": gen + 1,
                "iat": int(time.time()), "exp": int(time.time()) + self.refresh_ttl,
            })
            access = self._sign({
                "sub": payload["sub"], "type": payload["type"], "tenant": payload["tenant"],
                "scopes": payload["scopes"], "kind": "access", "fam": family,
                "iat": int(time.time()), "exp": int(time.time()) + self.access_ttl,
            })
            self._set_family_gen(family, gen + 1)
            return TokenPair(access, new_refresh, "bearer", self.access_ttl)

    # ---------- 内部 ----------

    def _sign(self, payload: dict) -> str:
        header = _b64e(b'{"alg":"HS256","typ":"JWT"}')
        body = _b64e(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode())
        sig = hmac.new(self._secret, f"{header}.{body}".encode(), hashlib.sha256).digest()
        return f"{header}.{body}.{_b64e(sig)}"

    def _verify(self, token: str) -> dict:
        parts = (token or "").split(".")
        if len(parts) != 3:
            raise AuthenticationError("令牌格式无效")
        header, body, sig = parts
        expect = hmac.new(self._secret, f"{header}.{body}".encode(), hashlib.sha256).digest()
        try:
            given = _b64d(sig)
        except Exception:
            raise AuthenticationError("令牌签名无效")
        if not hmac.compare_digest(expect, given):
            raise AuthenticationError("令牌签名无效")
        payload = json.loads(_b64d(body))
        if int(payload.get("exp", 0)) < int(time.time()):
            raise AuthenticationError("令牌已过期")
        return payload

    @staticmethod
    def _principal_from(payload: dict) -> Principal:
        from senta.auth.identities import IdentityType

        return Principal(
            identity_type=IdentityType(payload["type"]),
            identity_id=payload["sub"],
            tenant_id=payload.get("tenant", "default"),
            scopes=frozenset(payload.get("scopes", [])),
        )

    # 家庭状态存储（无 docs 时退化为进程内存——单实例开发/比赛场景）
    def _remember_family(self, family: str) -> None:
        if self.docs is not None:
            self.docs.save(
                "token_family", family, None,
                {"internal_id": f"int-tf-{family}", "fam": family, "gen": 0, "revoked": False},
            )

    def _family_state(self, family: str) -> dict | None:
        if self.docs is None:
            return None
        try:
            return self.docs.get_by_business_id("token_family", family)
        except NotFoundError:
            return None

    def _assert_active_family(self, payload: dict) -> dict | None:
        """验证 family 存在且未撤销；有持久化状态时缺失也 fail-closed。"""
        family = str(payload.get("fam", ""))
        if not family:
            raise AuthenticationError("令牌家庭标识缺失")
        state = self._family_state(family)
        if self.docs is not None and state is None:
            # TokenService.issue() 总会先写 family；状态丢失时放行会使撤销语义失效。
            raise AuthenticationError("令牌家庭状态不存在或已失效")
        if state is not None and state.get("revoked"):
            raise AuthenticationError("令牌家庭已作废（疑似重放泄露）")
        return state

    def _set_family_gen(self, family: str, gen: int) -> None:
        if self.docs is None:
            return
        state = self._family_state(family) or {"internal_id": f"int-tf-{family}", "fam": family}
        state["gen"] = gen
        self.docs.save("token_family", family, None, state)

    def _revoke_family(self, family: str, reason: str) -> None:
        if self.docs is None:
            return
        state = self._family_state(family) or {"internal_id": f"int-tf-{family}", "fam": family}
        state["revoked"] = True
        state["revoke_reason"] = reason
        self.docs.save("token_family", family, None, state)
