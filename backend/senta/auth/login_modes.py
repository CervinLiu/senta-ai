"""三种登录方式（SDA 2.0.0，2026-11-08 按用户口述规格补齐）。

用户口述的三条规则
------------------
1. **本机登录**：本机唯一校验码作为登录凭证；换设备后即使还记得校验码也无法登录。
2. **邮箱登录**：未购买短信/邮件验证码服务，所以「输入邮箱 + 密码」即完成注册，
   此后用同一组邮箱密码登录。
3. **内测码登录**：随机生成、上限 20 个；这 20 个账号在数据库里**单独简单保存**，
   不与后期商业化账号（邮箱密码 / 本机账户）混淆；内测码按**游客**处理。

架构
----
* 前两种走同一套「普通账户」流程：同一张逻辑表（``acct:v1:*``）、同一套密码哈希、
  同一套租户绑定；本机登录只是把「校验码」同时当作邮箱与密码，并额外绑定设备指纹。
* 内测码走**独立命名空间** ``guest:v1:*``：与 ``acct:v1:*`` 物理分开的 key 前缀，
  单独一张「简单名单」（索引里就是那 20 条），不与商业化账号混表。
* 本模块只做凭据校验；校验通过后仍交给既有 ``TokenService`` 签发令牌，
  ``get_principal`` / ``ensure_project_tenant`` / 租户隔离一行未改。

安全
----
* 邮箱明文只用于展示与将来的找回流程；登录索引用 HMAC(pepper, mode:login) 派生，
  密码用 PBKDF2-HMAC-SHA256（每账号独立盐）哈希，比较走 ``compare_digest``。
* 本机账户额外保存 ``HMAC(pepper, device:<设备指纹>)``；设备指纹来自浏览器本地
  随机密钥，**不随校验码展示**，所以「记得校验码」不等于「能在别的设备登录」。
* 内测码阶段把明文码写进独立名单，供运营一次性分发；商业化前必须改为哈希 + 一次性
  发放（已在文档标注为已知取舍，不是遗漏）。
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from senta.auth.identities import IdentityType, Principal, SCOPE_READ, SCOPE_WRITE
from senta.core.errors import (
    AuthenticationError,
    ConflictError,
    PermissionDeniedError,
    ValidationError,
)

_ACCT_PREFIX = "acct:v1:"
_GUEST_PREFIX = "guest:v1:"
_ACCT_INDEX = _ACCT_PREFIX + "index"
_ACCT_BY_ID = _ACCT_PREFIX + "byid:"
_GUEST_INDEX = _GUEST_PREFIX + "index"
_GUEST_CODE = _GUEST_PREFIX + "code:"

MAX_GUEST_CODES = 20
_DEFAULT_GUEST_CODES = 20
_PBKDF2_ROUNDS = 120_000
_MIN_PASSWORD = 8
_MIN_DEVICE_SECRET = 16
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
_LOCAL_CODE_RE = re.compile(r"^SENTA-[A-Z0-9-]{8,40}$", re.IGNORECASE)
_GUEST_CODE_RE = re.compile(r"^SENTA-GUEST-[A-Z0-9]{4,12}$", re.IGNORECASE)
_MODES = frozenset({"local", "email"})


def _iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).isoformat(timespec="seconds")


def _mask_email(value: str) -> str:
    name, _, domain = value.partition("@")
    if not domain:
        return value[:2] + "***"
    return f"{name[:1]}***@{domain}"


def _mask_code(value: str) -> str:
    tail = value[-4:] if len(value) >= 4 else value
    return f"SENTA-****-{tail}"


class LoginService:
    """三种登录方式的唯一入口。实例无状态，全部记录落 ``kv_store``。"""

    def __init__(self, app) -> None:
        self._app = app
        self._kv = app.state.kernel.storage.kv()
        cfg = app.state.config.get("auth", {}) or {}
        self._pepper = str(cfg.get("pepper") or cfg.get("token_secret") or "senta-login-pepper-fallback")

    # ------------------------------------------------------------------ 基础

    def _index_key(self, mode: str, login: str) -> str:
        digest = hmac.new(self._pepper.encode(), f"{mode}:{login}".encode(), hashlib.sha256).hexdigest()
        return _ACCT_PREFIX + "id:" + digest

    def _device_hash(self, device_secret: str) -> str:
        return hmac.new(self._pepper.encode(), f"device:{device_secret}".encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def _scopes() -> frozenset[str]:
        # 与既有客户会话一致：只有读写，不继承管理 / 设备范围。
        return frozenset({SCOPE_READ, SCOPE_WRITE})

    @staticmethod
    def _hash_password(password: str) -> str:
        salt = secrets.token_hex(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), _PBKDF2_ROUNDS)
        return f"pbkdf2_sha256${_PBKDF2_ROUNDS}${salt}${digest.hex()}"

    @staticmethod
    def _verify_password(password: str, stored: str) -> bool:
        try:
            algo, rounds, salt, digest = str(stored).split("$", 3)
        except ValueError:
            return False
        if algo != "pbkdf2_sha256":
            return False
        try:
            candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), int(rounds))
        except (TypeError, ValueError):
            return False
        return hmac.compare_digest(candidate.hex(), digest)

    def _principal(self, account_id: str) -> Principal:
        return Principal(identity_type=IdentityType.USER, identity_id=account_id,
                         tenant_id=account_id, scopes=self._scopes())

    @staticmethod
    def _public(record: dict) -> dict:
        """对前端可见的账号摘要，不含密码哈希 / 设备哈希 / 明文登录名。"""
        return {
            "account_id": record["account_id"],
            "mode": record.get("mode", "guest"),
            "kind": "guest" if record.get("mode") == "guest" else "account",
            "login_masked": record.get("login_masked", ""),
            "created_at": record.get("created_at", ""),
            "last_login_at": record.get("last_login_at", ""),
            "login_count": int(record.get("login_count", 0)),
            "device_bound": bool(record.get("device_hash")),
        }

    # ------------------------------------------------------------------ 注册

    def register(self, mode: str, login: str, password: str, device_secret: str = "") -> tuple[Principal, dict]:
        """前两种登录的注册。本机模式要求密码等于校验码，并强制绑定设备指纹。"""
        mode = str(mode or "").strip().lower()
        if mode not in _MODES:
            raise ValidationError("注册方式只支持 local（本机）或 email（邮箱）")
        login = str(login or "").strip()
        password = str(password or "")
        if mode == "email":
            if not _EMAIL_RE.match(login):
                raise ValidationError("请输入有效邮箱地址")
            if len(password) < _MIN_PASSWORD:
                raise ValidationError(f"密码至少 {_MIN_PASSWORD} 位")
        else:
            if not _LOCAL_CODE_RE.match(login):
                raise ValidationError("本机校验码格式不正确，应以 SENTA- 开头")
            if password != login:
                # 用户规格：本机登录把「校验码」同时当作邮箱和密码使用。
                raise ValidationError("本机登录的密码必须与本机校验码一致")
            if len(device_secret) < _MIN_DEVICE_SECRET:
                raise ValidationError("缺少设备指纹，无法把账户绑定到本机")
        key = self._index_key(mode, login)
        if isinstance(self._kv.get(key), dict):
            raise ConflictError("该账号已注册，请直接登录")
        now = time.time()
        account_id = "acct-" + secrets.token_hex(16)
        record = {
            "account_id": account_id,
            "tenant_id": account_id,
            "mode": mode,
            "login": login if mode == "email" else "",
            "login_masked": _mask_email(login) if mode == "email" else _mask_code(login),
            "password_hash": self._hash_password(password),
            "device_hash": self._device_hash(device_secret) if mode == "local" else "",
            "created_at": _iso(now),
            "last_login_at": _iso(now),
            "login_count": 1,
            "status": "active",
        }
        self._kv.set(key, record)
        self._kv.set(_ACCT_BY_ID + account_id, record)
        self._append_index(account_id, mode)
        return self._principal(account_id), self._public(record)

    # ------------------------------------------------------------------ 登录

    def login(self, mode: str, login: str, password: str, device_secret: str = "") -> tuple[Principal, dict]:
        mode = str(mode or "").strip().lower()
        if mode not in _MODES:
            raise ValidationError("登录方式只支持 local（本机）或 email（邮箱）")
        login = str(login or "").strip()
        record = self._kv.get(self._index_key(mode, login))
        if not isinstance(record, dict):
            raise AuthenticationError("账号或密码不正确")
        if not self._verify_password(str(password or ""), record.get("password_hash", "")):
            raise AuthenticationError("账号或密码不正确")
        if mode == "local":
            if len(str(device_secret or "")) < _MIN_DEVICE_SECRET:
                raise PermissionDeniedError("本机账户需要设备指纹才能登录", details={"reason": "device_required"})
            if not hmac.compare_digest(self._device_hash(device_secret), str(record.get("device_hash", ""))):
                # 用户规格：换设备即使记得校验码也无法登录。
                raise PermissionDeniedError("本机账户只能在首次注册的设备上登录",
                                            details={"reason": "device_mismatch"})
        record["last_login_at"] = _iso()
        record["login_count"] = int(record.get("login_count", 0)) + 1
        self._kv.set(self._index_key(mode, login), record)
        self._kv.set(_ACCT_BY_ID + record["account_id"], record)
        return self._principal(record["account_id"]), self._public(record)

    # ------------------------------------------------------------------ 内测码（游客）

    def _guest_record(self, index: dict, code: str) -> dict | None:
        for item in index.get("items", []):
            if hmac.compare_digest(str(item.get("code", "")).upper(), code.upper()):
                return item
        return None

    def ensure_guest_codes(self, count: int | None = None, codes: list[str] | None = None) -> dict:
        """生成（或读取）那 20 个内测码账号。上限 20，独立命名空间，不与商业化账号混存。"""
        index = self._kv.get(_GUEST_INDEX)
        if isinstance(index, dict) and index.get("items"):
            return index
        env_codes = codes
        if env_codes is None:
            raw = str(self._app.state.config.get("auth", {}).get("guest_codes") or "")
            env_codes = [c.strip() for c in raw.split(",") if c.strip()]
        if env_codes:
            items_codes = [c.upper() for c in env_codes][:MAX_GUEST_CODES]
        else:
            wanted = MAX_GUEST_CODES if count is None else max(1, min(int(count), MAX_GUEST_CODES))
            items_codes = [self._random_code() for _ in range(wanted)]
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        for code in items_codes:
            if code in seen:
                continue
            seen.add(code)
            account_id = "anon-" + secrets.token_hex(16)
            item = {
                "code": code,
                "code_id": hmac.new(self._pepper.encode(), f"guest:{code}".encode(),
                                    hashlib.sha256).hexdigest()[:24],
                "account_id": account_id,
                "tenant_id": account_id,
                "created_at": _iso(),
                "first_used_at": "",
                "uses": 0,
            }
            items.append(item)
            self._kv.set(_GUEST_CODE + item["code_id"], item)
        index = {"limit": MAX_GUEST_CODES, "issued_at": _iso(), "items": items}
        self._kv.set(_GUEST_INDEX, index)
        self._export_guest_codes(items)
        return index

    @staticmethod
    def _random_code() -> str:
        # 去掉 0/O/1/I 等易混字符；6 位 = 32^6 ≈ 10 亿组合，配合 20 个上限足够。
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        body = "".join(secrets.choice(alphabet) for _ in range(6))
        return f"SENTA-GUEST-{body}"

    def _export_guest_codes(self, items: list[dict]) -> str:
        """把明文码写到数据库同目录的 guest_codes.txt（0600），供运营一次性分发。"""
        url = str(self._app.state.config.get("storage", {}).get("db_url", ""))
        if not url.startswith("sqlite:///"):
            return ""
        path = Path(url.replace("sqlite:///", "", 1)).expanduser().resolve().parent / "guest_codes.txt"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            lines = ["# Senta 内测码（游客登录，共 %d 个，上限 %d）" % (len(items), MAX_GUEST_CODES),
                     "# 生成时间：%s" % _iso(), ""]
            lines += [item["code"] for item in items]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            path.chmod(0o600)
        except OSError:
            return ""
        return str(path)

    def guest_login(self, code: str) -> tuple[Principal, dict]:
        code = str(code or "").strip().upper()
        if not _GUEST_CODE_RE.match(code):
            raise ValidationError("内测码格式不正确")
        index = self.ensure_guest_codes()
        item = self._guest_record(index, code)
        if item is None:
            raise AuthenticationError("内测码无效或不在本批 20 个名额内")
        now = _iso()
        if not item.get("first_used_at"):
            item["first_used_at"] = now
            self._kv.set(_GUEST_CODE + item["code_id"], item)
            self._kv.set(_GUEST_INDEX, index)
        record = {
            "account_id": item["account_id"],
            "tenant_id": item["tenant_id"],
            "mode": "guest",
            "login_masked": _mask_code(code),
            "created_at": item["created_at"],
            "last_login_at": now,
            "login_count": int(item.get("uses", 0)) + 1,
        }
        item["uses"] = int(item.get("uses", 0)) + 1
        self._kv.set(_GUEST_CODE + item["code_id"], item)
        self._kv.set(_GUEST_INDEX, index)
        return self._principal(item["account_id"]), self._public(record)

    # ------------------------------------------------------------------ 查询

    def profile(self, account_id: str) -> dict | None:
        record = self._kv.get(_ACCT_BY_ID + str(account_id))
        if isinstance(record, dict):
            return self._public(record)
        index = self._kv.get(_GUEST_INDEX)
        if isinstance(index, dict):
            for item in index.get("items", []):
                if item.get("account_id") == account_id:
                    return {"account_id": account_id, "mode": "guest", "kind": "guest",
                            "login_masked": _mask_code(item.get("code", "")),
                            "created_at": item.get("created_at", ""),
                            "last_login_at": item.get("first_used_at", ""),
                            "login_count": int(item.get("uses", 0)),
                            "device_bound": False}
        return None

    def roster(self) -> list[dict]:
        """运营名单：那 20 个内测码账号（独立于商业化账号）。"""
        index = self.ensure_guest_codes()
        return [{k: item.get(k) for k in ("code", "account_id", "created_at", "first_used_at", "uses")}
                for item in index.get("items", [])]

    def _append_index(self, account_id: str, mode: str) -> None:
        index = self._kv.get(_ACCT_INDEX)
        if not isinstance(index, dict):
            index = {"issued_at": _iso(), "items": []}
        index.setdefault("items", []).append({"account_id": account_id, "mode": mode, "created_at": _iso()})
        self._kv.set(_ACCT_INDEX, index)
