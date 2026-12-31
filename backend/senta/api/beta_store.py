"""Account-scoped beta messages only; no project, profile, search or decision data.

The public KV interface has no CAS. This adapter uses the existing KV table and
connection/transaction primitives for SQLite/MySQL, and a shared lock for memory.
A single account record makes list/new/send/delete atomic without a second index.
Unknown KV implementations fail closed rather than silently losing tab updates.
"""
from __future__ import annotations

import copy
import hashlib
import json
import secrets
import threading
import time
import weakref

from fastapi import HTTPException

NAMESPACE = "beta:account-chat:202:"
MAX_CONVERSATIONS = 100
MAX_STORED_MESSAGES = 200
MAX_CONTEXT_MESSAGES = 40
MAX_CONTEXT_CHARS = 24000
_MEMORY_LOCKS = weakref.WeakKeyDictionary()
_LOCKS_GUARD = threading.Lock()


class _OperationRejected(ValueError):
    """The MySQL runtime rolls back/preserves ValueError but masks other errors."""
    def __init__(self, error):
        self.error = error
        super().__init__("beta operation rejected")


class BetaStore:
    def __init__(self, kv):
        self.kv = kv

    @staticmethod
    def account_key(principal):
        tenant = str(principal.tenant_id or "")
        identity = str(principal.identity_id or "")
        if not tenant or not identity:
            raise HTTPException(403, "beta需要有效账号。")
        # Tuple encoding avoids separator collisions; neither raw ID appears in keys.
        scope = json.dumps([tenant, identity], ensure_ascii=False, separators=(",", ":"))
        return NAMESPACE + hashlib.sha256(scope.encode()).hexdigest()

    def _atomic(self, principal, operation, *, write=False):
        key = self.account_key(principal)
        # Reuse the actual KV implementation, not another database or Core service.
        from senta.storage.base import InMemoryKV
        from senta.storage.sqlite import SqliteKV, _checkpoint
        from senta.storage.mysql import MysqlKV

        def apply(raw):
            state = copy.deepcopy(raw) if raw is not None else {"conversations": {}}
            result = operation(state)
            return state, copy.deepcopy(result)

        if isinstance(self.kv, InMemoryKV):
            with _LOCKS_GUARD:
                lock = _MEMORY_LOCKS.setdefault(self.kv, threading.RLock())
            with lock:
                state, result = apply(self.kv.get(key))
                if write:
                    self.kv.set(key, state)
                return result
        if isinstance(self.kv, SqliteKV):
            conn = self.kv._conn()
            try:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                row = conn.execute("SELECT value FROM kv_store WHERE key=?", (key,)).fetchone()
                state, result = apply(json.loads(row["value"]) if row else None)
                if write:
                    conn.execute(
                        "INSERT INTO kv_store(key,value,expires_at) VALUES(?,?,NULL) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, expires_at=NULL",
                        (key, json.dumps(state, ensure_ascii=False)),
                    )
                conn.commit()
                if write:
                    _checkpoint(conn)
                return result
            except BaseException:
                conn.rollback()
                raise
        if isinstance(self.kv, MysqlKV):
            try:
                with self.kv._runtime.cursor(write=write) as cur:
                    if write:
                        # Unique-key upsert + locking read serializes first creation.
                        cur.execute(
                            "INSERT INTO sda_kv(kv_key,value,expires_at) VALUES(%s,CAST(%s AS JSON),NULL) "
                            "ON DUPLICATE KEY UPDATE kv_key=VALUES(kv_key)",
                            (key, '{"conversations":{}}'),
                        )
                    cur.execute("SELECT value FROM sda_kv WHERE kv_key=%s" +
                                (" FOR UPDATE" if write else ""), (key,))
                    row = cur.fetchone()
                    try:
                        state, result = apply(self.kv._decode_json(row["value"]) if row else None)
                    except HTTPException as error:
                        raise _OperationRejected(error) from None
                    if write:
                        cur.execute(
                            "UPDATE sda_kv SET value=CAST(%s AS JSON),expires_at=NULL,"
                            "modified_at=CURRENT_TIMESTAMP(6) WHERE kv_key=%s",
                            (self.kv._encode_json(state), key),
                        )
                    return result
            except _OperationRejected as error:
                raise error.error from None
        raise HTTPException(503, "当前存储未提供beta原子写入能力；未保存或调用模型。")

    @staticmethod
    def _conversation(state, conversation_id):
        item = state["conversations"].get(conversation_id)
        if item is None:
            # Same response for unknown ID and another identity's ID.
            raise HTTPException(404, "当前账号找不到这个beta对话。")
        return item

    @staticmethod
    def _version(item, expected):
        if item["version"] != expected:
            raise HTTPException(409, "对话已在其他窗口更新，请重新打开后再发送；输入尚未提交。")

    @staticmethod
    def _view(item):
        messages = []
        for message in item["messages"]:
            value = dict(message)
            record = item["requests"].get(message.get("request_id"))
            if message["role"] == "user" and record:
                value["status"] = record["status"]
            messages.append(value)
        latest = item["requests"].get(item.get("last_request"))
        return {"id": item["id"], "title": item["title"], "version": item["version"],
                "created_at": item["created_at"], "updated_at": item["updated_at"],
                "messages": messages,
                "last_request": ({"request_id": item["last_request"],
                                  "status": latest["status"], "error": latest.get("error", "")}
                                 if latest else None)}

    def list(self, principal):
        def operation(state):
            return sorted([
                {"id": item["id"], "title": item["title"], "version": item["version"],
                 "updated_at": item["updated_at"], "message_count": len(item["messages"])}
                for item in state["conversations"].values()
            ], key=lambda item: item["updated_at"], reverse=True)
        return self._atomic(principal, operation)

    def create(self, principal):
        def operation(state):
            if len(state["conversations"]) >= MAX_CONVERSATIONS:
                raise HTTPException(409, "beta最多保留100个对话，请明确删除某个对话后再新建。")
            conversation_id = secrets.token_urlsafe(18)
            now = time.time()
            item = {"id": conversation_id, "title": "新对话", "version": 0,
                    "created_at": now, "updated_at": now, "messages": [], "requests": {}}
            state["conversations"][conversation_id] = item
            return self._view(item)
        return self._atomic(principal, operation, write=True)

    def open(self, principal, conversation_id):
        return self._atomic(principal, lambda state: self._view(
            self._conversation(state, conversation_id)))

    def delete(self, principal, conversation_id, expected_version):
        def operation(state):
            item = self._conversation(state, conversation_id)
            self._version(item, expected_version)
            del state["conversations"][conversation_id]
            return {"deleted": conversation_id}
        return self._atomic(principal, operation, write=True)

    def begin(self, principal, body):
        def operation(state):
            item = self._conversation(state, body.conversation_id)
            fingerprint = hashlib.sha256(json.dumps(
                [body.content, body.provider, body.retry_of], ensure_ascii=False
            ).encode()).hexdigest()
            previous = item["requests"].get(body.request_id)
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise HTTPException(409, "请求编号已用于不同消息。")
                if previous["status"] == "succeeded":
                    return {"replay": previous["result"], "conversation": self._view(item)}
                raise HTTPException(409, previous.get("error") or
                                    "该请求已提交，仍在等待；不会重复调用模型，请重新打开查看。")
            self._version(item, body.expected_version)
            latest = item["requests"].get(item.get("last_request"))
            if latest and latest["status"] == "pending":
                raise HTTPException(409, "上一轮仍在处理或结果未知，请重新打开查看；可新建对话。")
            if len(item["requests"]) >= MAX_STORED_MESSAGES:
                raise HTTPException(409, "对话请求数量已到上限，请新建对话。")
            retry_message = None
            if body.retry_of:
                old = item["requests"].get(body.retry_of)
                if (not old or old["status"] != "failed" or not item["messages"] or
                        item["messages"][-1]["role"] != "user" or
                        item["messages"][-1]["request_id"] != body.retry_of or
                        item["messages"][-1]["content"] != body.content):
                    raise HTTPException(409, "只能明确重试最后一条失败且未修改的用户消息。")
                retry_message = item["messages"][-1]
            candidate = item["messages"] if retry_message else item["messages"] + [
                {"role": "user", "content": body.content, "request_id": body.request_id}]
            if (len(candidate) > MAX_CONTEXT_MESSAGES or
                    sum(len(m["content"]) for m in candidate) > MAX_CONTEXT_CHARS or
                    len(candidate) >= MAX_STORED_MESSAGES):
                raise HTTPException(409, "本对话超过40条消息或24000字的支持上下文，请新建对话；不会截断或摘要。")
            if retry_message:
                retry_message["request_id"] = body.request_id
            else:
                item["messages"] = candidate
            if len(item["messages"]) == 1:
                item["title"] = body.content[:48]
            item["version"] += 1
            item["updated_at"] = time.time()
            item["last_request"] = body.request_id
            item["requests"][body.request_id] = {
                "fingerprint": fingerprint, "status": "pending", "version": item["version"]}
            return {"version": item["version"], "messages": [
                {"role": m["role"], "content": m["content"]} for m in item["messages"]]}
        return self._atomic(principal, operation, write=True)

    def finish(self, principal, conversation_id, request_id, version, *, result=None, error=""):
        def operation(state):
            item = self._conversation(state, conversation_id)
            record = item["requests"].get(request_id)
            if (not record or record["status"] != "pending" or
                    item.get("last_request") != request_id or item["version"] != version):
                raise HTTPException(409, "请求结果已过期；未覆盖当前对话。")
            if result is not None:
                text = result.get("text")
                if not isinstance(text, str) or not text.strip() or len(text) > 16000:
                    raise HTTPException(502, "模型回复为空或超过单条保存上限，未保存助手回复。")
                item["messages"].append({"role": "assistant", "content": text,
                                         "request_id": request_id})
                record.update(status="succeeded", result=result)
            else:
                record.update(status="failed", error=error)
            item["version"] += 1
            item["updated_at"] = time.time()
            return self._view(item)
        return self._atomic(principal, operation, write=True)
