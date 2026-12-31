"""上下文分层（对应 CONTEXT-ARCH）：Raw/Working/Structured/Summaries/Evidence/Decision/Execution/User/Snapshot。"""

from __future__ import annotations

from enum import Enum


class ContextLayer(str, Enum):
    RAW = "raw"              # 原始消息/文件/图片/音频，不改写
    WORKING = "working"      # 当前任务相关的最近消息
    STRUCTURED = "structured"  # 事实/偏好/目标/约束/未知/方案/任务
    SUMMARIES = "summaries"  # 会话/项目/阶段摘要
    EVIDENCE = "evidence"    # 来源/区域/提取/冲突/置信度
    DECISION = "decision"    # 决策/分支/推演/综合/确认
    EXECUTION = "execution"  # 计划/任务/权限/回执/复盘
    USER = "user"            # 明确偏好/稳定倾向/当前状态/AI推测/未知
    SNAPSHOT = "snapshot"    # 可恢复完整版本


LAYER_DESCRIPTIONS = {layer.value: layer.name for layer in ContextLayer}
