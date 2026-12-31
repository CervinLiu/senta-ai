"""2.0.0 框架能力层：功能全集核对登记册 + 补齐 / 预留接口。

本包是「文档一 F/N 编号」与「现有代码」之间的单一事实来源：
* ``coverage.py``：F01–F35 / N01–N12 每个小条目的逐条状态与代码证据；
* ``extensions.py``：把扫描出的真实缺口补成可调用实现或明确命名接口。

设计约束（文档一第十一节）：不推翻已有接口与记录、不拿测试数当完成数、
不把 Mock/接口冒充完成、不因缺凭据删除长期需求、不重做产品战略。
"""
from __future__ import annotations

from senta.framework.coverage import (
    STATUS_MISSING,
    STATUS_PARTIAL,
    STATUS_RESERVED,
    STATUS_IMPLEMENTED,
    STATUS_EXTERNAL,
    FEATURE_MATRIX,
    coverage_summary,
    features_by_status,
    feature,
)

__all__ = [
    "STATUS_IMPLEMENTED", "STATUS_PARTIAL", "STATUS_RESERVED",
    "STATUS_MISSING", "STATUS_EXTERNAL", "FEATURE_MATRIX",
    "coverage_summary", "features_by_status", "feature",
]
