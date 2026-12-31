"""设备入网服务（SDA-SEC-002，1.0.16）：申请/配对码/审批/心跳/轮换/撤销/恢复。

不变量：
- 配对码一次性（成功消费即废，pairing_consumed）+ TTL 过期 + 失败尝试锁定
  （≥ PAIRING_MAX_ATTEMPTS 后申请锁定，防在线爆破）；
- 授权先于副作用：approve 校验配对码不过期未用才落设备与凭据；
- 心跳三因子：Ed25519 签名 + 时间戳窗口 + nonce 防重放（DeviceSignatureVerifier）；
- rotate-key 递增 key_version，旧公钥立即失效；revoke 可带原因，restore 显式恢复；
- 全程审计（enrollment.* 事件类型），跨租户访问由 API 层 deps 收口。
"""

from __future__ import annotations

from datetime import datetime, timedelta

from senta.core.clock import utc_now
from senta.core.errors import (
    ConflictError,
    EnrollmentStateError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from senta.core.hashing import content_hash, stable_hash
from senta.domain.device import Device, DeviceKind, DeviceStatus, DeviceTransport
from senta.domain.enrollment import (
    CredentialStatus,
    DeviceCredential,
    EnrollmentRequest,
    EnrollmentStatus,
    PAIRING_MAX_ATTEMPTS,
    PAIRING_TTL_SECONDS,
    generate_pairing_code,
)
from senta.auth.device_auth import DeviceSignatureVerifier

_KIND_BY_VALUE = {k.value: k for k in DeviceKind}


def _status_str(value) -> str:
    """状态取值字符串：实体经 use_enum_values 校验后为 str，直接赋值瞬间可能仍是枚举。"""
    return value.value if hasattr(value, "value") else str(value)


class EnrollmentService:
    """入网全生命周期（存储经 DocumentStore；设备登记经 HardwareBridge）。"""

    def __init__(self, kernel, bridge=None, verifier: DeviceSignatureVerifier | None = None) -> None:
        self.kernel = kernel
        self.docs = kernel.docs
        self.bridge = bridge
        self.verifier = verifier or DeviceSignatureVerifier()

    # ---------- 申请 ----------

    def create_request(
        self,
        device_name: str,
        public_key: str,
        tenant_id: str = "default",
        device_kind: str = "sensor",
        capabilities: list[str] | None = None,
        ttl_seconds: int = PAIRING_TTL_SECONDS,
        note: str = "",
    ) -> tuple[EnrollmentRequest, str]:
        """创建入网申请，返回 (申请, 配对码明文——只此一刻可得)。"""
        if not device_name or not device_name.strip():
            raise ValidationError("设备名称不能为空")
        if not public_key or not public_key.strip():
            raise ValidationError("设备公钥不能为空（入网即绑定身份）")
        if device_kind not in _KIND_BY_VALUE:
            raise ValidationError(
                "设备类型无效",
                details={"available": sorted(_KIND_BY_VALUE)},
            )
        code = generate_pairing_code()
        request = EnrollmentRequest(
            request_id=f"enr-{stable_hash(f'{tenant_id}|{device_name}|{code}')[:12]}",
            device_name=device_name.strip(),
            device_kind=device_kind,
            capabilities=list(capabilities or []),
            public_key=public_key.strip(),
            tenant_id=tenant_id,
            pairing_code_hash=content_hash(code),
            pairing_expires_at=(utc_now() + timedelta(seconds=ttl_seconds)).isoformat(),
            note=note,
        )
        self.docs.save("enrollment_request", request.request_id, tenant_id, request.to_dict())
        self.kernel.audit.record(
            "enrollment.requested", actor=f"tenant:{tenant_id}",
            payload={"request_id": request.request_id, "device_name": request.device_name,
                     "device_kind": device_kind, "tenant_id": tenant_id},
        )
        return request, code

    def get_request(self, request_id: str) -> EnrollmentRequest:
        try:
            record = self.docs.get_by_business_id("enrollment_request", request_id)
        except NotFoundError:
            raise NotFoundError("入网申请不存在") from None
        return EnrollmentRequest.from_dict(record)

    def list_requests(self, tenant_id: str, status: str = "") -> list[EnrollmentRequest]:
        filters = {"status": status} if status else None
        return [
            EnrollmentRequest.from_dict(record)
            for record in self.docs.list(
                "enrollment_request", project_id=tenant_id, filters=filters, limit=10**6,
            )
        ]

    # ---------- 审批 / 拒绝 ----------

    def approve(self, request_id: str, pairing_code: str, approver: str) -> EnrollmentRequest:
        """批准入网：配对码三关（存在/未过期/未消费且尝试未锁）过后登记设备与凭据。"""
        request = self.get_request(request_id)
        self._guard_decidable(request)
        if request.pairing_consumed:
            raise EnrollmentStateError("配对码已使用（一次性）",
                                  message_key="security.pairing_consumed")
        if _expired(request.pairing_expires_at):
            self._mark_status(request, EnrollmentStatus.EXPIRED, "配对码过期")
            raise EnrollmentStateError("配对码已过期",
                                  message_key="security.pairing_expired")
        if request.pairing_attempts >= PAIRING_MAX_ATTEMPTS:
            raise EnrollmentStateError("配对码失败尝试过多，申请已锁定",
                                  message_key="security.pairing_locked")
        if content_hash(pairing_code or "") != request.pairing_code_hash:
            request.pairing_attempts += 1
            self.docs.save("enrollment_request", request.request_id, request.tenant_id,
                           request.to_dict())
            self.kernel.audit.record(
                "enrollment.pairing_failed", actor=approver,
                payload={"request_id": request_id, "attempts": request.pairing_attempts},
            )
            raise EnrollmentStateError("配对码不正确",
                                  message_key="security.pairing_incorrect")
        # 三关通过：登记设备 + 凭据（授权先于副作用，此处才落业务状态）
        device = self._register_device(request)
        credential = DeviceCredential(
            credential_id=f"cred-{stable_hash(request.public_key)[:12]}",
            device_id=device.device_id,
            tenant_id=request.tenant_id,
            public_key=request.public_key,
            request_id=request.request_id,
        )
        self.docs.save("device_credential", credential.credential_id, request.tenant_id,
                       credential.to_dict())
        request.status = EnrollmentStatus.APPROVED
        request.pairing_consumed = True
        request.decided_by = approver
        request.decided_at = utc_now().isoformat()
        request.device_id = device.device_id
        request.touch()
        self.docs.save("enrollment_request", request.request_id, request.tenant_id,
                       request.to_dict())
        self.kernel.audit.record(
            "enrollment.approved", actor=approver,
            payload={"request_id": request.request_id, "device_id": device.device_id,
                     "tenant_id": request.tenant_id},
        )
        return request

    def reject(self, request_id: str, approver: str, reason: str = "") -> EnrollmentRequest:
        request = self.get_request(request_id)
        self._guard_decidable(request)
        self._mark_status(request, EnrollmentStatus.REJECTED, reason, actor=approver,
                          event="enrollment.rejected")
        return request

    # ---------- 设备凭据 ----------

    def get_credential(self, device_id: str) -> DeviceCredential:
        records = [
            r for r in self.docs.list("device_credential", limit=10**6)
            if r.get("device_id") == device_id
        ]
        if not records:
            raise NotFoundError("设备凭据不存在")
        # 多版本并存时取最高 key_version（旧版本轮换后即废）
        return DeviceCredential.from_dict(max(records, key=lambda r: r.get("key_version", 0)))

    def heartbeat(
        self,
        device_id: str,
        timestamp: int,
        nonce: str,
        signature_b64: str,
    ) -> DeviceCredential:
        """设备心跳：签名 + 时间戳窗口 + nonce 防重放；凭据 active 才放行。"""
        credential = self.get_credential(device_id)
        if credential.status != CredentialStatus.ACTIVE:
            raise EnrollmentStateError("设备凭据已撤销", details={"device_id": device_id},
                                  message_key="security.device_revoked")
        self.verifier.verify_heartbeat(
            credential.public_key, device_id, timestamp, nonce, signature_b64,
        )
        credential.last_heartbeat_at = utc_now().isoformat()
        credential.heartbeat_count += 1
        credential.touch()
        self.docs.save("device_credential", credential.credential_id, credential.tenant_id,
                       credential.to_dict())
        self.kernel.audit.record(
            "device.heartbeat", actor=f"device:{device_id}",
            payload={"device_id": device_id, "heartbeat_count": credential.heartbeat_count},
        )
        return credential

    def device_status(self, device_id: str) -> dict:
        """设备状态总览：凭据状态 + 心跳账本 + 硬件桥状态（如已登记）。"""
        credential = self.get_credential(device_id)
        bridge_state = None
        if self.bridge is not None:
            try:
                bridge_state = self.bridge.get_device(device_id).status.value
            except Exception:
                bridge_state = None
        return {
            "device_id": device_id,
            "credential_status": _status_str(credential.status),
            "key_version": credential.key_version,
            "tenant_id": credential.tenant_id,
            "heartbeat_count": credential.heartbeat_count,
            "last_heartbeat_at": credential.last_heartbeat_at,
            "bridge_status": bridge_state,
        }

    def rotate_key(self, device_id: str, new_public_key: str, actor: str) -> DeviceCredential:
        """轮换设备公钥：新版本 active，旧版本立即作废（版本号递增）。"""
        if not new_public_key or not new_public_key.strip():
            raise ValidationError("新公钥不能为空")
        current = self.get_credential(device_id)
        if current.status != CredentialStatus.ACTIVE:
            raise EnrollmentStateError("只能轮换 active 状态的设备凭据")
        old = current.model_copy(deep=True)
        old.status = CredentialStatus.REVOKED
        old.revoked_at = utc_now().isoformat()
        old.revoke_reason = "轮换作废"
        self.docs.save("device_credential", old.credential_id, old.tenant_id, old.to_dict())
        rotated = DeviceCredential(
            credential_id=f"cred-{stable_hash(new_public_key)[:12]}",
            device_id=device_id,
            tenant_id=current.tenant_id,
            public_key=new_public_key.strip(),
            key_version=current.key_version + 1,
            rotated_from_version=current.key_version,
            request_id=current.request_id,
            heartbeat_count=current.heartbeat_count,
        )
        self.docs.save("device_credential", rotated.credential_id, rotated.tenant_id,
                       rotated.to_dict())
        self.kernel.audit.record(
            "device.key_rotated", actor=actor,
            payload={"device_id": device_id, "from_version": current.key_version,
                     "to_version": rotated.key_version, "tenant_id": current.tenant_id},
        )
        return rotated

    def revoke(self, device_id: str, actor: str, reason: str = "管理员撤销") -> DeviceCredential:
        credential = self.get_credential(device_id)
        if credential.status == CredentialStatus.REVOKED:
            raise ConflictError("设备已撤销")
        credential.status = CredentialStatus.REVOKED
        credential.revoked_at = utc_now().isoformat()
        credential.revoke_reason = reason
        credential.touch()
        self.docs.save("device_credential", credential.credential_id, credential.tenant_id,
                       credential.to_dict())
        self.kernel.audit.record(
            "device.revoked", actor=actor,
            payload={"device_id": device_id, "reason": reason,
                     "tenant_id": credential.tenant_id},
        )
        return credential

    def restore(self, device_id: str, actor: str) -> DeviceCredential:
        """恢复已撤销设备：显式操作、留痕；恢复后旧公钥继续有效（未轮换）。"""
        credential = self.get_credential(device_id)
        if credential.status == CredentialStatus.ACTIVE:
            raise ConflictError("设备凭据为 active，无需恢复")
        credential.status = CredentialStatus.ACTIVE
        credential.restored_at = utc_now().isoformat()
        credential.revoke_reason = ""
        credential.touch()
        self.docs.save("device_credential", credential.credential_id, credential.tenant_id,
                       credential.to_dict())
        self.kernel.audit.record(
            "device.restored", actor=actor,
            payload={"device_id": device_id, "tenant_id": credential.tenant_id},
        )
        return credential

    # ---------- 内部 ----------

    def _guard_decidable(self, request: EnrollmentRequest) -> None:
        if request.status != EnrollmentStatus.PENDING:
            raise EnrollmentStateError(
                "申请已决断，不能重复操作",
                details={"status": _status_str(request.status)},
                message_key="security.request_decided",
            )

    def _mark_status(self, request: EnrollmentRequest, status: EnrollmentStatus,
                     reason: str, actor: str = "", event: str = "") -> None:
        request.status = status
        request.decided_by = actor
        request.decided_at = utc_now().isoformat()
        request.reject_reason = reason
        request.touch()
        self.docs.save("enrollment_request", request.request_id, request.tenant_id,
                       request.to_dict())
        if event:
            self.kernel.audit.record(
                event, actor=actor or "system",
                payload={"request_id": request.request_id, "reason": reason,
                         "tenant_id": request.tenant_id},
            )

    def _register_device(self, request: EnrollmentRequest) -> Device:
        """审批落地：在硬件桥登记设备（设备即连接器，D-066 治理链不变）。"""
        kind = _KIND_BY_VALUE[request.device_kind]
        device_id = f"dev-{stable_hash(request.public_key)[:12]}"
        device = Device(
            device_id=device_id,
            name=request.device_name,
            kind=kind,
            transport=DeviceTransport.HTTP,
            status=DeviceStatus.OFFLINE,
            capabilities=list(request.capabilities),
            permission_scopes=["device:read", "device:write"],
            risk_level="low",
            description=f"入网设备（申请 {request.request_id}）",
            connection={"enrollment": request.request_id, "tenant": request.tenant_id},
        )
        if self.bridge is not None:
            return self.bridge.register_device(device)
        self.kernel.docs.save("device", device_id, request.tenant_id, device.to_dict())
        return device


def _expired(expires_at: str) -> bool:
    try:
        return datetime.fromisoformat(expires_at) < utc_now()
    except ValueError:
        return True
