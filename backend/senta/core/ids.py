"""统一 ID 规则（对应 docs/DATABASE-final.md 编号规则）。

项目：P-{年}-{6位}；决策：D-{项目号}-{4位}；证据：E-{项目号}-{6位}；
执行：X-{项目号}-{6位}；自动化：A-{项目号}-{4位}。
自定义前缀允许配置，但不允许破坏全局唯一性（内部另持 UUID）。
"""

from __future__ import annotations

import re
import secrets
from datetime import datetime
from enum import Enum


class IdKind(str, Enum):
    PROJECT = "project"
    DECISION = "decision"
    EVIDENCE = "evidence"
    EXECUTION = "execution"
    AUTOMATION = "automation"


_PROJECT_RE = re.compile(r"^P-\d{4}-\d{6}$")


def new_internal_id() -> str:
    """全局唯一内部 ID（UUID4 hex，不带连字符）。"""
    return secrets.token_hex(16)


def new_project_id(now: datetime | None = None) -> str:
    now = now or datetime.utcnow()
    return f"P-{now.year:04d}-{secrets.randbelow(900000) + 100000:06d}"


def new_decision_id(project_id: str, seq: int) -> str:
    return f"D-{project_id}-{seq:04d}"


def new_evidence_id(project_id: str, seq: int) -> str:
    return f"E-{project_id}-{seq:06d}"


def new_execution_id(project_id: str, seq: int) -> str:
    return f"X-{project_id}-{seq:06d}"


def new_automation_id(project_id: str, seq: int) -> str:
    return f"A-{project_id}-{seq:04d}"


def is_valid_project_id(value: str) -> bool:
    return bool(_PROJECT_RE.match(value or ""))
