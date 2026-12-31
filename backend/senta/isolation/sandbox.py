"""任务工具/文件沙箱（1.0.17，SDA-ISO-003）。

每个任务独立工作目录 workspace/{tenant_id}/{user_id}/{task_id}/，
配额创建时冻结、运行中不放宽：

    可读文件范围 / 可写文件范围 / 最大文件大小 / 最大输出大小 /
    最大执行时间 / 最大并发工具数 / 网络访问 / 允许连接器 / 允许模型区域

路径穿越防御：绝对路径、..、符号链接逃逸一律 403（不解释原因，
details 只给 reason）。高风险能力必须显式授予——模型输出里写了
工具名不会让它自动取得权限。
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from pydantic import BaseModel, ConfigDict, Field

from senta.core.errors import PermissionDeniedError, ValidationError
from senta.core.hashing import stable_hash
from senta.isolation.context import RequestContext, validate_id_component


class SandboxPolicy(BaseModel):
    """工作区配额与能力（部署级默认，可被任务级更严策略覆盖）。"""

    model_config = ConfigDict(use_enum_values=True)

    max_file_size_bytes: int = 10 * 1024 * 1024        # 单文件写入上限
    max_output_size_bytes: int = 1024 * 1024           # 单次读回/工具输出上限
    max_execution_seconds: float = 300.0               # 单次工具执行时长上限
    max_concurrent_tools: int = 4                      # 并发工具数上限
    network_access: bool = False                       # 默认不出网
    allowed_connectors: tuple[str, ...] = ()           # 空 = 都不允许
    allowed_model_regions: tuple[str, ...] = ()        # 空 = 不限制（区域策略在批次 C）
    read_allowlist: tuple[str, ...] = ()               # 工作区之外可读目录（授权证据等）


def policy_from_config(section: dict) -> SandboxPolicy:
    """从配置 dict 构造配额（缺省即保守默认）。"""
    section = section or {}
    return SandboxPolicy(
        max_file_size_bytes=int(section.get("max_file_size_bytes", 10 * 1024 * 1024)),
        max_output_size_bytes=int(section.get("max_output_size_bytes", 1024 * 1024)),
        max_execution_seconds=float(section.get("max_execution_seconds", 300.0)),
        max_concurrent_tools=int(section.get("max_concurrent_tools", 4)),
        network_access=bool(section.get("network_access", False)),
        allowed_connectors=tuple(section.get("allowed_connectors", ()) or ()),
        allowed_model_regions=tuple(section.get("allowed_model_regions", ()) or ()),
        read_allowlist=tuple(section.get("read_allowlist", ()) or ()),
    )


class WorkspaceSandbox:
    """单个任务的文件/工具沙箱。root 之下才可写；读可扩到授权目录。"""

    def __init__(
        self,
        workspace_root: str | Path,
        context: RequestContext,
        task_id: str,
        policy: SandboxPolicy | None = None,
        capabilities: frozenset[str] | None = None,
    ) -> None:
        self._root_base = Path(workspace_root).resolve()
        self._context = context
        self._task_id = validate_id_component(task_id, "task_id")
        self._policy = policy or SandboxPolicy()
        self._capabilities = capabilities if capabilities is not None else context.capability_scope
        self._lock = threading.Lock()
        self._active_tools = 0
        self._root = (
            self._root_base / context.tenant_id / context.user_id / self._task_id
        ).resolve()

    # ---------- 基础 ----------

    @property
    def root(self) -> Path:
        return self._root

    @property
    def relative_path(self) -> str:
        return f"{self._context.tenant_id}/{self._context.user_id}/{self._task_id}"

    def ensure_root(self) -> Path:
        """建目录并复核 root 仍位于 workspace_root 之下（防 ID 变形穿越）。"""
        if not str(self._root).startswith(str(self._root_base)):
            raise PermissionDeniedError(
                "工作区路径越界", details={"reason": "workspace_escape"},
                message_key="security.sandbox_escape",
            )
        self._root.mkdir(parents=True, exist_ok=True)
        return self._root

    # ---------- 路径解析 ----------

    def _reject(self, reason: str) -> None:
        raise PermissionDeniedError(
            "沙箱拒绝该文件访问",
            details={"reason": reason},
            message_key="security.sandbox_escape",
        )

    def resolve(self, relative_path: str, write: bool = False) -> Path:
        """把任务内相对路径解析为真实路径；越界/穿越/符号链接逃逸一律拒绝。"""
        if not relative_path or not relative_path.strip():
            self._reject("empty_path")
        text = relative_path.strip()
        if text.startswith("/") or text.startswith("~") or (len(text) > 1 and text[1] == ":"):
            self._reject("absolute_path")
        if ".." in text.replace("\\", "/").split("/"):
            self._reject("parent_traversal")
        if "\x00" in text:
            self._reject("null_byte")
        candidate = (self._root / text).resolve()
        # 写：只允许工作区内；读：工作区 + 显式授权目录
        allowed_bases = [self._root]
        if not write:
            allowed_bases += [Path(p).resolve() for p in self._policy.read_allowlist]
        for base in allowed_bases:
            if candidate == base or base in candidate.parents:
                return candidate
        self._reject("outside_workspace")

    # ---------- 文件读写 ----------

    def read_bytes(self, relative_path: str) -> bytes:
        path = self.resolve(relative_path, write=False)
        if not path.is_file():
            raise ValidationError(f"文件不存在: {relative_path}",
                                  message_key="error.not_found")
        data = path.read_bytes()
        if len(data) > self._policy.max_output_size_bytes:
            self._reject("output_too_large")
        return data

    def read_text(self, relative_path: str) -> str:
        # 大小闸已在 read_bytes 统一执行（max_output_size_bytes）
        return self.read_bytes(relative_path).decode("utf-8", errors="replace")

    def write_bytes(self, relative_path: str, data: bytes) -> str:
        if len(data) > self._policy.max_file_size_bytes:
            self._reject("file_too_large")
        path = self.resolve(relative_path, write=True)
        self.ensure_root()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return relative_path

    def write_text(self, relative_path: str, text: str) -> str:
        return self.write_bytes(relative_path, text.encode("utf-8"))

    def list_files(self) -> list[str]:
        """列出工作区内文件（相对路径，排序稳定，供审计与前端展示）。"""
        root = self.ensure_root()
        out: list[str] = []
        for path in sorted(root.rglob("*")):
            if path.is_file():
                out.append(str(path.relative_to(root)))
        return out

    def delete(self, relative_path: str) -> None:
        path = self.resolve(relative_path, write=True)
        if path.is_file():
            path.unlink()

    # ---------- 能力与配额 ----------

    def require_capability(self, capability: str) -> None:
        """能力闸：未授权能力一律 403（与 RequestContext.require_capability 同语义）。"""
        if capability not in self._capabilities:
            raise PermissionDeniedError(
                "沙箱未授予该能力",
                details={"required_capability": capability},
                message_key="security.capability_denied",
            )

    def check_network(self) -> None:
        if not self._policy.network_access:
            self._reject("network_denied")
        self.require_capability("net:outbound")

    def check_connector(self, connector: str) -> None:
        if connector not in self._policy.allowed_connectors:
            self._reject("connector_not_allowed")
        self.require_capability("tool:invoke")

    def check_model_region(self, region: str) -> None:
        """模型区域粗过滤（完整区域策略在批次 C RegionResolver）。"""
        allowed = self._policy.allowed_model_regions
        if allowed and region not in allowed:
            self._reject("model_region_not_allowed")

    @contextmanager
    def execution_slot(self) -> Iterator[None]:
        """执行槽：并发数 + 时长双配额；超限即拒，不排队放行。"""
        with self._lock:
            if self._active_tools >= self._policy.max_concurrent_tools:
                self._reject("too_many_concurrent_tools")
            self._active_tools += 1
        started = time.monotonic()
        try:
            yield
        finally:
            with self._lock:
                self._active_tools -= 1
            elapsed = time.monotonic() - started
            if elapsed > self._policy.max_execution_seconds:
                # 超时已发生：拒绝而非静默记录（调用方按失败处理）
                self._reject("execution_timeout")

    def policy_fingerprint(self) -> str:
        """配额指纹（审计用：记录用了哪套配额，不记录配额外内容）。"""
        return stable_hash(self._policy.model_dump(mode="json"))

    def audit_payload(self) -> dict:
        return {
            "workspace_id": f"WS-{self._task_id}",
            "task_id": self._task_id,
            "relative_path": self.relative_path,
            "policy_fingerprint": self.policy_fingerprint(),
            "capability_scope": sorted(self._capabilities),
        }
