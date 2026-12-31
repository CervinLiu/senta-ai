"""运维操作包（SDA-DEP-004）：实例级备份/恢复、上线检查。"""

from senta.ops.backup import (
    BackupError,
    backup_instance,
    restore_instance,
    verify_backup,
)

__all__ = [
    "BackupError",
    "backup_instance",
    "restore_instance",
    "verify_backup",
]
