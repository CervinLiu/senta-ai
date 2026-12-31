"""设备签名认证（SDA-SEC-001，1.0.16）：Ed25519 公钥验证 + 时间戳窗口 + nonce 防重放。

签名内容（canonical，设备端必须逐字节一致）：
    f"{device_id}|{timestamp}|{nonce}"
- timestamp：Unix 秒；与服务器时间差超出窗口（默认 ±300s）即拒——旧签名不得重放；
- nonce：设备生成的随机串；同一设备窗口内重复 nonce 即拒（重放检测）；
- 公钥来自入网审批时登记的 DeviceCredential；轮换后旧公钥立即失效。
"""

from __future__ import annotations

import base64
import time

from senta.core.errors import AuthenticationError

DEFAULT_WINDOW_SECONDS = 300


def canonical_signing_input(device_id: str, timestamp: int, nonce: str) -> bytes:
    return f"{device_id}|{timestamp}|{nonce}".encode("utf-8")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def verify_ed25519(public_key_b64: str, signature_b64: str, message: bytes) -> bool:
    """Ed25519 验签。密钥/签名格式非法返回 False（不抛——认证失败是正常分支）。"""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        from cryptography.hazmat.primitives.serialization import load_pem_public_key

        key = load_pem_public_key(public_key_b64.encode("utf-8") if _looks_pem(public_key_b64)
                                  else _raw_to_pem(public_key_b64))
        if not isinstance(key, Ed25519PublicKey):
            return False
        key.verify(_b64d(signature_b64), message)
        return True
    except InvalidSignature:
        return False
    except Exception:
        return False


def _looks_pem(value: str) -> bool:
    return value.strip().startswith("-----BEGIN")


def _raw_to_pem(public_key_b64: str) -> bytes:
    """base64 裸 32 字节公钥 → PEM（设备端可任选一种登记格式）。"""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    key = Ed25519PublicKey.from_public_bytes(_b64d(public_key_b64))
    return key.public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)


class DeviceSignatureVerifier:
    """设备心跳/指令的签名 + 时间戳 + nonce 三因子验证。"""

    def __init__(self, window_seconds: int = DEFAULT_WINDOW_SECONDS, clock=time.time) -> None:
        self.window_seconds = window_seconds
        self._clock = clock
        self._seen_nonces: dict[str, set[str]] = {}

    def check_timestamp(self, timestamp: int, now: int | None = None) -> None:
        now = now if now is not None else int(self._clock())
        if abs(now - int(timestamp)) > self.window_seconds:
            raise AuthenticationError(
                "设备时间戳超出容忍窗口",
                details={"window_seconds": self.window_seconds},
            )

    def check_and_record_nonce(self, device_id: str, nonce: str) -> None:
        if not nonce:
            raise AuthenticationError("nonce 不能为空")
        seen = self._seen_nonces.setdefault(device_id, set())
        if nonce in seen:
            raise AuthenticationError("nonce 重放", details={"device_id": device_id})
        seen.add(nonce)
        # 窗口外 nonce 无重放价值，顺手清理防内存膨胀
        if len(seen) > 10_000:
            self._seen_nonces[device_id] = set()

    def verify_heartbeat(
        self,
        public_key_b64: str,
        device_id: str,
        timestamp: int,
        nonce: str,
        signature_b64: str,
    ) -> None:
        self.check_timestamp(timestamp)
        self.check_and_record_nonce(device_id, nonce)
        ok = verify_ed25519(
            public_key_b64, signature_b64,
            canonical_signing_input(device_id, timestamp, nonce),
        )
        if not ok:
            raise AuthenticationError("设备签名验证失败")
