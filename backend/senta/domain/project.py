"""项目实体。项目是决策、证据、执行的容器，持各类编号序列。"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field

from senta.core.ids import new_project_id
from senta.domain.base import SdaEntity


class ProjectStatus(str, Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"
    DELETED = "deleted"


class ProjectMember(BaseModel):
    """F01.1 项目成员：一起做决定的人，而不是账号。

    只记录「谁参与、以什么身份参与、在意什么」，不承担鉴权语义
    （鉴权仍由 tenant_id / Principal 负责，避免成员字段变成越权入口）。
    """

    member_id: str
    name: str
    role: str = "participant"   # owner | participant | advisor | reviewer
    concerns: list[str] = Field(default_factory=list)  # 该成员最在意的维度/约束
    note: str = ""
    # 是否把该成员作为审议视角来源（仅取处境变量，不取人口统计属性）
    as_perspective: bool = False


class Project(SdaEntity):
    project_id: str = Field(default_factory=new_project_id)
    tenant_id: str = "default"
    name: str
    description: str = ""
    status: ProjectStatus = ProjectStatus.ACTIVE
    # F01.1：项目成员（共同决策者）。空列表表示单人决策。
    members: list[ProjectMember] = Field(default_factory=list)
    # 编号序列（按 docs/DATABASE-final.md 规则生成对外 ID）
    decision_seq: int = 0
    evidence_seq: int = 0
    execution_seq: int = 0
    automation_seq: int = 0
    tags: list[str] = Field(default_factory=list)
    metadata: dict = Field(default_factory=dict)
