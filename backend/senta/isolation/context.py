"""八维请求上下文（1.0.17，SDA-ISO-001）。

所有请求、模型调用、工具调用、文件读写、上下文读取和审计事件必须携带：

    tenant_id / user_id / project_id / task_id / session_id /
    workspace_id / capability_scope（+ identity_id 调用归因）

project/task/session/workspace 在非任务场景允许为空，但 user_id 与 tenant_id
永远非空——数据归属不允许"匿名裸奔"；capability_scope 永不为空，
最小集合为 {"local:compute"}（本地程序处理，不碰外部）。
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Iterable, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator

from senta.core.errors import PermissionDeniedError
from senta.core.hashing import stable_hash

# 身份 ID 与路径分量字符集：ID 会进工作区路径，宽字符集等于给路径穿越留门
_ID_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}"
# identity_id 不进路径，允许 ":"（主体标签形如 user:123 / service:name）
_IDENTITY_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}"


class Capability(str, Enum):
    """能力标签（细粒度追加不得复用旧义）。"""

    LOCAL_COMPUTE = "local:compute"          # 本地程序处理（最小集合）
    READ_PROFILE = "read:profile"            # 读用户画像投影
    READ_PROJECT_CONTEXT = "read:project_context"
    READ_EVIDENCE = "read:evidence"          # 读项目内被授权证据
    WRITE_TASK_STATE = "write:task_state"    # 读写当前任务私有状态
    WRITE_EVIDENCE = "write:evidence"
    NET_OUTBOUND = "net:outbound"            # 出网
    TOOL_INVOKE = "tool:invoke"              # 调用工具（受 Broker 细分）
    MODEL_STANDARD = "model:standard"        # 单模型标准调用
    MODEL_POOL = "model:pool"                # 多模型池并行审议
    DEVICE_CONTROL = "device:control"        # 设备控制（L5）
    EXTERNAL_WRITE = "external:write"        # 外部系统写入（L5）
    APPROVAL_REQUEST = "approval:request"    # 发起人工确认门


MINIMAL_SCOPE = frozenset({Capability.LOCAL_COMPUTE.value})


def validate_id_component(value: str, field: str) -> str:
    """ID 分量校验：非空、限长、限字符集（防路径穿越与注入）。"""
    import re

    text = (value or "").strip()
    if not text:
        raise ValueError(f"{field} 不能为空")
    if not re.fullmatch(_ID_PATTERN, text):
        raise ValueError(f"{field} 含非法字符: {value!r}")
    return text


class RequestContext(BaseModel):
    """一次调用的八维隔离上下文。冻结字段——认证后不得就地扩权。"""

    model_config = ConfigDict(frozen=True, use_enum_values=True)

    tenant_id: str
    user_id: str
    identity_id: str = ""            # 调用主体归因（Principal.identity_id）
    project_id: str = ""
    task_id: str = ""
    session_id: str = ""
    workspace_id: str = ""
    capability_scope: frozenset[str] = Field(default_factory=lambda: set(MINIMAL_SCOPE))

    @field_validator("tenant_id", "user_id")
    @classmethod
    def _require_owner(cls, value: str) -> str:
        return validate_id_component(value, "归属 ID")

    @field_validator("identity_id")
    @classmethod
    def _identity_id(cls, value: str) -> str:
        if not value:
            return ""
        import re

        text = value.strip()
        if not re.fullmatch(_IDENTITY_PATTERN, text):
            raise ValueError(f"identity_id 含非法字符: {value!r}")
        return text

    @field_validator("project_id", "task_id", "session_id", "workspace_id")
    @classmethod
    def _optional_id(cls, value: str) -> str:
        if not value:
            return ""
        return validate_id_component(value, "可选 ID")

    @field_validator("capability_scope", mode="before")
    @classmethod
    def _normalize_scope(cls, value: Any) -> frozenset[str]:
        if value is None:
            return frozenset(MINIMAL_SCOPE)
        if isinstance(value, (str, Capability)):
            return frozenset({str(value)})
        if isinstance(value, Iterable):
            caps = frozenset(str(v) for v in value if str(v))
            return caps or frozenset(MINIMAL_SCOPE)
        raise ValueError("capability_scope 必须是能力标签集合")

    # ---------- 派生 ----------

    def with_ids(self, **ids: str) -> "RequestContext":
        """派生上下文：只允许补入/清空 task/session/workspace/project，归属不可改。"""
        for key in ("tenant_id", "user_id", "identity_id"):
            if key in ids and ids[key]:
                raise ValueError(f"派生上下文不得改写归属字段: {key}")
        return self.model_copy(update={k: v for k, v in ids.items() if v is not None})

    def for_task(self, task_id: str, session_id: str = "", workspace_id: str = "") -> "RequestContext":
        return self.with_ids(task_id=task_id, session_id=session_id, workspace_id=workspace_id)

    def has_capability(self, capability: str) -> bool:
        return capability in self.capability_scope

    def require_capability(self, capability: str) -> None:
        """能力不足即拒（403）。不得因为模型输出里写了工具名而放行。"""
        if not self.has_capability(capability):
            raise PermissionDeniedError(
                "当前上下文不具备该能力",
                details={"required_capability": capability,
                         "granted": sorted(self.capability_scope)},
                message_key="security.capability_denied",
            )

    def require_project(self) -> str:
        if not self.project_id:
            raise PermissionDeniedError(
                "当前上下文未绑定项目", details={"reason": "project_required"},
                message_key="security.context_incomplete",
            )
        return self.project_id

    def require_task(self) -> str:
        if not self.task_id:
            raise PermissionDeniedError(
                "当前上下文未绑定任务", details={"reason": "task_required"},
                message_key="security.context_incomplete",
            )
        return self.task_id

    # ---------- 审计 ----------

    def audit_payload(self) -> dict:
        """八维摘要（用于审计事件）：不含原始 IP、请求原文与密钥。"""
        return {
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "identity_id": self.identity_id,
            "project_id": self.project_id,
            "task_id": self.task_id,
            "session_id": self.session_id,
            "workspace_id": self.workspace_id,
            "capability_scope": sorted(self.capability_scope),
        }

    def fingerprint(self) -> str:
        """上下文指纹（用于幂等与去重，不含时间戳）。"""
        return stable_hash(self.audit_payload())


def context_from_headers(
    headers: Mapping[str, str],
    identity_id: str,
    tenant_id: str,
    user_header: str = "X-User-Id",
) -> RequestContext:
    """从请求头构造八维上下文（API 层唯一入口）。

    X-User-Id 缺省时回退 identity_id——数据归属至少可归因到调用主体；
    identity 标签形如 "user:alice"（type:id），回退取 ":" 后段
    （该段进工作区路径，必须过 ID 字符集校验）；不允许构造"无归属"上下文。
    """
    user_id = (headers.get(user_header) or headers.get("x-user-id") or "").strip()
    if not user_id and identity_id:
        user_id = identity_id.rsplit(":", 1)[-1].strip()
    if not user_id:
        from senta.core.errors import ValidationError

        raise ValidationError(
            "缺少用户归属（X-User-Id）", details={"reason": "user_required"},
            message_key="security.missing_user",
        )
    return RequestContext(
        tenant_id=tenant_id, user_id=user_id, identity_id=identity_id,
    )
