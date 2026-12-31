"""认证管理 API（SDA-SEC-001，1.0.16）：短期令牌签发/刷新 + API Key 管理面。

- POST /auth/token：持有效 API Key 换短期令牌（access + refresh）；
- POST /auth/token/refresh：refresh 轮换（旧票立即作废，重放检测作废家庭）；
  刷新票即凭据，端点本身不再要求 API Key（无材料场景靠令牌签名验证放行）；
- Key 管理面（创建/列表/轮换/撤销）：key:admin scope，管理员与普通面分离。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from senta.api.deps import get_principal, ok, require_scope

# 令牌签发面：需持有效 API Key（get_principal 解析）
token_router = APIRouter(prefix="/auth", dependencies=[Depends(get_principal)])

# 刷新面：refresh_token 即凭据（签名验证在 TokenService 内），不依赖 API Key
refresh_router = APIRouter(prefix="/auth")

# 密钥管理面：key:admin scope，管理/普通面分离
key_router = APIRouter(prefix="/auth", dependencies=[Depends(get_principal)])


@token_router.post("/token")
def issue_token(request: Request):
    """API Key → 短期令牌对。明文令牌只在此刻返回。"""
    principal = request.state.principal
    token_service = request.app.state.token_service
    if token_service is None:
        from senta.core.errors import ModelUnavailableError

        raise ModelUnavailableError("服务端未配置令牌签发密钥（auth.token_secret）")
    pair = token_service.issue(principal)
    return ok({
        "access_token": pair.access_token,
        "refresh_token": pair.refresh_token,
        "token_type": pair.token_type,
        "expires_in": pair.expires_in,
    }, request)


@refresh_router.post("/token/refresh")
def refresh_token(request: Request, body: dict):
    token_service = request.app.state.token_service
    if token_service is None:
        from senta.core.errors import ModelUnavailableError

        raise ModelUnavailableError("服务端未配置令牌签发密钥（auth.token_secret）")
    pair = token_service.refresh(body.get("refresh_token", ""))
    return ok({
        "access_token": pair.access_token,
        "refresh_token": pair.refresh_token,
        "token_type": pair.token_type,
        "expires_in": pair.expires_in,
    }, request)


@key_router.post("/keys", dependencies=[Depends(require_scope("key:admin"))])
def create_key(request: Request, body: dict):
    from senta.auth.identities import IdentityType

    principal = request.state.principal
    manager = request.app.state.key_manager
    key_id, plaintext = manager.create_key(
        IdentityType(body.get("identity_type", "service")),
        body.get("identity_id", ""),
        principal.tenant_id,
        scopes=body.get("scopes"),
    )
    return ok({"key_id": key_id, "api_key": plaintext}, request)


@key_router.get("/keys", dependencies=[Depends(require_scope("key:admin"))])
def list_keys(request: Request):
    manager = request.app.state.key_manager
    return ok(manager.list_keys(request.state.principal.tenant_id), request)


@key_router.post("/keys/{key_id}/rotate", dependencies=[Depends(require_scope("key:admin"))])
def rotate_key(request: Request, key_id: str):
    manager = request.app.state.key_manager
    new_id, plaintext = manager.rotate_key(key_id)
    return ok({"key_id": new_id, "api_key": plaintext}, request)


@key_router.post("/keys/{key_id}/revoke", dependencies=[Depends(require_scope("key:admin"))])
def revoke_key(request: Request, key_id: str, body: dict):
    manager = request.app.state.key_manager
    manager.revoke_key(key_id, body.get("reason", "管理员撤销"))
    return ok({"key_id": key_id, "status": "revoked"}, request)
