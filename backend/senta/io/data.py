"""数据导出、删除、备份、恢复与租户隔离（SDA-DATA-002）。"""

from __future__ import annotations

import json
from datetime import datetime

from senta.core.errors import NotFoundError, ValidationError
from senta.domain.entity_kinds import RETAINED_AUDIT_KINDS
from senta.kernel import SdaKernel

# 导出/备份/恢复清单：仅项目自身相关的实体与审计留痕，用于可移植快照。
# 删除清单不使用本表——删除统一走 SdaKernel.purge_project_data 的
# entity_kinds.USER_DATA_KINDS（见 delete_user_data），避免两处名单漂移导致
# 审议正文残留。全局凭据（api_key/token_family/…）不进单项目导出。
_EXPORTABLE_KINDS = (
    "project", "conversation", "message", "decision_context", "decision_version",
    "decision_result", "decision_branch", "scenario", "evidence", "execution_plan",
    "execution_receipt", "automation", "automation_run", "user_profile_item",
    "model_call",
    # 群体决策审议（SDA-DEL）：正文与结果
    "perspective_profile", "deliberation", "perspective_response", "consensus_result",
    "dissent_report", "conflict_set",
    # 审计留痕（导出可追溯；删除时按策略保留，与原清单一致）
    *RETAINED_AUDIT_KINDS,
)


# 每类实体真正的业务主键。旧实现用一串 or 兜底，会把消息挂到
# conversation_id 上（同一会话的多条消息互相覆盖），恢复后只剩最后一条。
_PRIMARY_KEYS: dict[str, str] = {
    "project": "project_id",
    "conversation": "conversation_id",
    "message": "message_id",
    "decision_context": "decision_id",
    "decision_version": "version_id",
    "decision_result": "result_id",
    "decision_branch": "branch_id",
    "scenario": "scenario_id",
    "retrospect": "retrospect_id",
    "evidence": "evidence_id",
    "execution_plan": "plan_id",
    "automation": "automation_id",
    "automation_run": "run_id",
    "user_profile_item": "item_id",
    "model_call": "call_id",
    "perspective_profile": "perspective_id",
    "deliberation": "deliberation_id",
    "perspective_response": "response_id",
    "consensus_result": "consensus_id",
    "dissent_report": "dissent_id",
    "conflict_set": "conflict_id",
    "evidence_withdrawal": "evidence_id",
    "client_task": "task_id",
    # 保留方向的审计留痕（RETAINED_AUDIT_KINDS）：主键都是 event_id
    "audit_event": "event_id",
    "deliberation_audit_event": "event_id",
    # 执行回执：receipt_id 才是业务主键，execution_id 会被多条回执复用
    "execution_receipt": "receipt_id",
}


def _business_key(kind: str, row: dict) -> str:
    key = _PRIMARY_KEYS.get(kind)
    if key and row.get(key):
        return str(row[key])
    # 未知类型：只接受明确的 id 字段，绝不拿 conversation_id/project_id 顶替
    for candidate in ("internal_id",):
        if row.get(candidate):
            return str(row[candidate])
    raise ValidationError(f"恢复失败：{kind} 记录缺少业务主键", details={"kind": kind})


class DataManager:
    def __init__(self, kernel: SdaKernel) -> None:
        self.kernel = kernel

    # ---------- 导出 ----------

    def export_project(self, project_id: str) -> dict:
        self.kernel.get_project(project_id)  # 存在性校验
        data: dict = {"schema_version": "1.0", "kind": "project_export", "project_id": project_id,
                      "exported_at": datetime.utcnow().isoformat(), "entities": {}}
        for kind in _EXPORTABLE_KINDS:
            rows = self.kernel.docs.list(kind, project_id=project_id, limit=10**6)
            # message/conversation 等 project_id 可能未直接标注，用实体内 project_id 过滤
            filtered = [r for r in rows if r.get("project_id") in (project_id, None) or kind in ("project",)]
            if kind == "project":
                filtered = [r for r in rows if r.get("project_id") == project_id]
            if filtered:
                data["entities"][kind] = filtered
        return data

    def export_project_json(self, project_id: str) -> str:
        return json.dumps(self.export_project(project_id), ensure_ascii=False, indent=2, default=str)

    # ---------- 删除 ----------

    def delete_user_data(self, project_id: str, include_raw: bool = True) -> dict:
        """用户数据删除：全部用户正文/派生数据；审计留痕按策略保留，项目名脱敏。

        与 ``SdaKernel.purge_project_data`` 共用单一清单与实现，保证
        ``DELETE /projects/{id}`` 与 ``DELETE /projects/{id}/data`` 两条路径
        对审议正文等派生数据的清除结果一致。
        """
        project = self.kernel.get_project(project_id)
        purge = self.kernel.purge_project_data(project_id, include_raw=include_raw)
        project.name = "[已删除]"
        project.description = ""
        project.status = "deleted"
        self.kernel._save_project(project)
        self.kernel.audit.record("data.deletion_executed", project_id=project_id,
                                 payload={"entities_deleted": purge["total"], "include_raw": include_raw})
        return {
            "project_id": project_id,
            "entities_deleted": purge["total"],
            "retained_audit_kinds": purge["retained_audit_kinds"],
            "retained_recovery_kinds": purge["retained_recovery_kinds"],
        }

    # ---------- 备份与恢复 ----------

    def backup(self, project_id: str, label: str = "") -> dict:
        """全量备份：数据快照 + 原件**内容副本**。

        只记 object_keys 是假备份：项目删除会删掉原对象，恢复时键还在、
        内容已空。这里在删除前把字节复制到备份命名空间，恢复时再写回。
        """
        export = self.export_project(project_id)
        backup_id = f"BKP-{project_id}-{datetime.utcnow().strftime('%Y%m%d%H%M%S%f')}"
        objects: list[dict] = []
        object_store = self.kernel.storage.objects()
        for evidence in export["entities"].get("evidence", []):
            key = evidence.get("raw_ref")
            if not key or not object_store.exists(key):
                continue
            archive_key = f"backup-objects/{backup_id}/{key}"
            object_store.put(archive_key, object_store.get(key))
            objects.append({"original": key, "archive": archive_key})
        backup = {
            "backup_id": backup_id,
            "project_id": project_id,
            "label": label,
            "created_at": datetime.utcnow().isoformat(),
            "data": export,
            "objects": objects,
            # 兼容旧字段：仅键清单，不代表内容已复制
            "object_keys": [item["original"] for item in objects],
        }
        self.kernel.docs.save("backup", backup_id, project_id, backup)
        self.kernel.audit.record("backup.created", project_id=project_id, entity_id=backup_id,
                                 payload={"objects": len(objects)})
        return {"backup_id": backup_id, "objects": len(objects)}

    def restore(self, backup_id: str) -> dict:
        backup = self.kernel.docs.get_by_business_id("backup", backup_id)
        project_id = backup["project_id"]
        data = backup["data"]

        # 项目可能已被软删除：恢复要能把状态改回来，而不是先 get_project 撞 404
        project_doc = self.kernel.docs.get_by_business_id("project", project_id)
        if str(project_doc.get("status")) == "deleted":
            from senta.domain.project import Project, ProjectStatus

            project = Project.model_validate(project_doc)
            project.status = ProjectStatus.ACTIVE
            project.touch()
            self.kernel._save_project(project)

        restored = 0
        for kind, rows in data.get("entities", {}).items():
            if kind == "project":
                continue
            for row in rows:
                self.kernel.docs.save(kind, _business_key(kind, row), project_id, row)
                restored += 1

        # 原件写回：备份里的字节副本复制回原键
        object_store = self.kernel.storage.objects()
        restored_objects = 0
        for item in backup.get("objects", []):
            archive, original = item.get("archive"), item.get("original")
            if not archive or not original or not object_store.exists(archive):
                continue
            object_store.put(original, object_store.get(archive))
            restored_objects += 1

        self.kernel.audit.record("backup.restored", project_id=project_id, entity_id=backup_id,
                                 payload={"entities": restored, "objects": restored_objects})
        return {"backup_id": backup_id, "entities_restored": restored,
                "objects_restored": restored_objects,
                "note": "原件内容按备份副本写回；历史结果版本保持只读"}

    def list_backups(self, project_id: str) -> list[dict]:
        rows = self.kernel.docs.list("backup", project_id=project_id, limit=10**6)
        return [{"backup_id": r["backup_id"], "label": r.get("label", ""),
                 "created_at": r.get("created_at", "")} for r in rows]

    # ---------- 租户隔离 ----------

    def check_tenant_isolation(self, project_id: str, tenant_id: str) -> None:
        project = self.kernel.get_project(project_id)
        if project.tenant_id != tenant_id:
            raise ValidationError(
                "租户隔离冲突", details={"project_tenant": project.tenant_id, "requested": tenant_id}
            )
