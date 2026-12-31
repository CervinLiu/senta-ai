"""N09.1 / N09.4 来源签名持久化：跨重启仍能验证，改动可检出。

问题
----
原有 ``provenance.attestation.AttestationSigner`` 每次构造都会生成新私钥，
于是**重启之后，之前签发的证明就验不出来了**——"可验证来源"变成"只在当次
进程里可验证"。

做法
----
把签名种子交给持久化 KV（``storage.kv()``，SQLite/MySQL 都支持），
用 HMAC-SHA256 对内容签名：

* 种子第一次生成后写入 KV，之后每次启动读回同一个种子 → 跨重启可验；
* 签名覆盖内容 SHA-256，内容改一个字符就验不过；
* ``key_id`` 由种子派生并随信封走，换种子能被识别为"签发方不匹配"。

边界：这是**完整性证明**（内容没被改动、签发方是同一个种子），
不是身份认证，也不证明内容为真。别把它当数字签名证书用。
"""

from __future__ import annotations

import hashlib
import hmac

SEED_KEY = "senta:provenance-signing-seed:v3"
ENVELOPE_PREFIX = "senta:provenance-envelope:v3:"


class PersistentSigner:
    """带持久种子的内容签名器（HMAC-SHA256）。"""

    def __init__(self, kv, key: str = SEED_KEY) -> None:
        import secrets

        self._kv = kv
        self._key = key
        seed = kv.get(key) if hasattr(kv, "get") else None
        if not seed:
            seed = secrets.token_hex(32)
            if hasattr(kv, "set"):
                kv.set(key, seed)
        self._seed = str(seed)
        self.key_id = hashlib.sha256(self._seed.encode()).hexdigest()[:16]

    def sign(self, content: str) -> dict:
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        mac = hmac.new(self._seed.encode(), content.encode("utf-8"), hashlib.sha256).hexdigest()
        return {
            "key_id": self.key_id,
            "content_sha256": digest,
            "signature": mac,
            "algorithm": "hmac-sha256",
            "scope": "integrity_only_not_truth",
        }

    def verify(self, content: str, envelope: dict) -> dict:
        expected = self.sign(content)
        if str(envelope.get("key_id") or "") != expected["key_id"]:
            return {"verified": False, "reason": "签发方密钥不匹配（种子已换或信封来自其他部署）"}
        if not hmac.compare_digest(str(envelope.get("signature") or ""), expected["signature"]):
            return {"verified": False, "reason": "内容哈希不匹配：内容被修改过"}
        return {"verified": True, "reason": "签名有效，内容自签发以来未被改动"}

    # ---- 档案级签名：把信封存在 KV 里，重启后按 decision_id 取回 ----

    def sign_and_store(self, decision_id: str, content: str) -> dict:
        envelope = self.sign(content)
        record = {**envelope, "decision_id": decision_id, "content_length": len(content)}
        if hasattr(self._kv, "set"):
            self._kv.set(f"{ENVELOPE_PREFIX}{decision_id}", record)
        return record

    def stored(self, decision_id: str) -> dict | None:
        value = self._kv.get(f"{ENVELOPE_PREFIX}{decision_id}")
        return value if isinstance(value, dict) else None

    def verify_stored(self, decision_id: str, content: str) -> dict:
        envelope = self.stored(decision_id)
        if envelope is None:
            return {"verified": False, "reason": "没有找到该决策的签名信封（未签发或存储不可用）",
                    "available": False}
        outcome = self.verify(content, envelope)
        return {**outcome, "available": True, "key_id": envelope.get("key_id"),
                "signed_sha256": envelope.get("content_sha256"),
                "matches_signed_content": outcome["verified"]}
