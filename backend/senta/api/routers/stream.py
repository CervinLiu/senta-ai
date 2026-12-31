"""流式事件 API（1.0.17，SDA-STREAM-001）：SSE 推送 + Last-Event-ID 续传。

端点：
- GET  /v1/isolation/tasks/{task_id}/events   SSE 流（text/event-stream）；
  支持 Last-Event-ID 头或 ?since_sequence= 断线续传，只补发不重执行；
- POST /v1/isolation/tasks/{task_id}/events   事件上报（编排器/测试用，
  需任务归属；event_type 必须在 16 类白名单内）。

信封（2.0.0，D-117）：错误出口收口到 app.py 框架异常处理器（本文件 1.0.17 时期的
局部 fail 导入耦合已解除）；EventStore 重放逻辑（store.since / generate）
为结构性保证，任何改造不得触碰（F-77）。
"""

from __future__ import annotations

import json
from collections.abc import Iterator

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, StreamingResponse

from senta.api.deps import (
    api_version_of,
    get_request_context,
    get_task_runtime,
    trace_id_of,
)
from senta.core.errors import ValidationError
from senta.streaming.events import ALL_EVENT_TYPES, EventStore, StreamEvent

router = APIRouter(prefix="/isolation", dependencies=[Depends(get_request_context)])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _ctx(request: Request):
    return request.state.context


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "") or ""


def _get_store(request: Request) -> EventStore:
    return request.app.state.event_store


def _sse_frame(event: StreamEvent) -> str:
    """SSE 帧：id + event + data 三段（data 为完整事件 JSON）。"""
    data = json.dumps(event.model_dump(mode="json"), ensure_ascii=False)
    return f"id: {event.event_id}\nevent: {event.type}\ndata: {data}\n\n"


@router.get("/tasks/{task_id}/events")
def stream_events(request: Request, task_id: str,
                  last_event_id: str = "", since_sequence: int = 0):
    runtime = get_task_runtime(request)
    store = _get_store(request)
    context = _ctx(request)
    # 归属闸：只能看自己任务的事件流（SDAError 直接抛出由框架收口，2.0.0 D-117）
    runtime.get(context, task_id)
    # Last-Event-ID 头优先，查询参数兜底
    resume_id = last_event_id or request.headers.get("Last-Event-ID", "")

    def generate() -> Iterator[str]:
        for event in store.since(task_id, last_event_id=resume_id,
                                 since_sequence=since_sequence):
            yield _sse_frame(event)

    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers=SSE_HEADERS)


@router.post("/tasks/{task_id}/events")
def emit_event(request: Request, task_id: str, body: dict):
    runtime = get_task_runtime(request)
    store = _get_store(request)
    context = _ctx(request)
    event_type = str(body.get("type", ""))
    if event_type not in ALL_EVENT_TYPES:
        raise ValidationError(
            f"未知事件类型: {event_type}（白名单 {len(ALL_EVENT_TYPES)} 类）",
            details={"allowed": list(ALL_EVENT_TYPES)},
            message_key="error.validation",
        )
    runtime.get(context, task_id)  # 归属闸
    event = store.append(event_type, task_id, body.get("payload", {}),
                         session_id=str(body.get("session_id", "")),
                         trace_id=trace_id_of(request))
    return JSONResponse(status_code=201, content={
        "ok": True, "data": event.model_dump(mode="json"), "error": None,
        "trace_id": trace_id_of(request), "request_id": _request_id(request),
        "api_version": api_version_of(request),
    })
