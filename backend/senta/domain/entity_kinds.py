"""实体 kind 的单一事实来源（single source of truth）。

背景（2026-11-07 修复）：删除名单曾分散在 ``kernel.delete_project`` 与
``io.data.DataManager`` 两处，且写的是 ``model_response`` / ``consensus`` /
``dissent`` 等**从未被写入**的幽灵 kind；而群体审议实际保存的是
``perspective_response`` / ``consensus_result`` / ``dissent_report`` /
``conflict_set`` / ``perspective_profile`` / ``deliberation``。名单漂移导致
删除项目后仍残留审议正文。

本模块集中定义三类边界，任何删除 / 导出路径都必须引用这里，不得再各写一份：

* :data:`USER_DATA_KINDS` —— 用户正文与派生数据，删除项目时**必须清除**。
  取原 ``kernel.delete_project`` 名单与 ``DataManager._EXPORTABLE_KINDS``
  的并集，去掉幽灵 kind 的语义歧义、补齐真实审议正文 kind。
* :data:`RETAINED_AUDIT_KINDS` —— 审计留痕，按合规 / 追溯策略**保留**。
  这些事件只承载元数据（事件类型、轮次、状态、模型引用、推荐 ID 等），
  不承载决策正文；如将来确需清除，应走单独的合规流程，不在项目删除里静默处理。
* :data:`RETAINED_RECOVERY_KINDS` —— 恢复载体（backup）。它是「删除项目后
  再恢复」的既有能力所依赖的记录，删除项目时级联删掉会让备份失去意义；
  因此保留，并在删除结果中显式声明，避免误称「全部派生数据已清除」。

全局凭据类（api_key / token_family / device / enrollment / finetune）不属于
单个项目的派生正文，不纳入项目删除；``project`` 本身是软删（status=DELETED），
也不作为普通数据行删除。
"""

from __future__ import annotations

# ------------------------------------------------------------- 审议正文 kind

# 与 deliberation/orchestrator.py 的 _KIND_* 常量逐一对应。
DELIBERATION_BODY_KINDS: tuple[str, ...] = (
    "deliberation",
    "perspective_profile",
    "perspective_response",       # 各视角模型输出正文（曾残留的就是它）
    "consensus_result",
    "dissent_report",
    "conflict_set",
)

# ---------------------------------------------------------------- 可删除数据

# 删除项目 / 清除用户数据时遍历。末尾保留历史幽灵 kind 仅为兼容旧库里
# 可能存在的残留行（list 返回空时删除是幂等的，无副作用）。
USER_DATA_KINDS: tuple[str, ...] = (
    # 决策链
    "decision_context", "decision_version", "decision_result", "scenario",
    "decision_branch", "retrospect",
    # 会话
    "conversation", "message",
    # 证据
    "evidence", "evidence_withdrawal",
    # 执行
    "execution_plan", "execution_receipt",
    # 画像 / 模型 / 自动化
    "user_profile_item", "model_call", "automation", "automation_run",
    # 快照 / 索引 / 缓存
    "snapshot", "vector_index", "context_snapshot",
    # 客户任务层
    "client_task", "client_analysis",
    # 审议正文（本次修复补齐）
    *DELIBERATION_BODY_KINDS,
    # 历史幽灵 kind（兼容旧数据，不再写入）
    "model_assignment", "model_response", "consensus", "dissent",
)

# ------------------------------------------------------------------ 保留边界

RETAINED_AUDIT_KINDS: tuple[str, ...] = (
    "audit_event",                 # kernel.audit 主审计轨
    "deliberation_audit_event",    # 审议双轨审计（仅元数据，无决策正文）
)

RETAINED_RECOVERY_KINDS: tuple[str, ...] = (
    "backup",                      # 删除后恢复所依赖的备份记录
)
