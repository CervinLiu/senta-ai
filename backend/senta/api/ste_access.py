"""One account-controlled STE connector shared by TestWeb main and beta."""
import os
from fastapi import APIRouter,Request,HTTPException
from pydantic import BaseModel,Field,ConfigDict
from starlette.concurrency import run_in_threadpool
from senta.api.user_api import account
from senta.auth.identities import SCOPE_WRITE
from senta.api.ste_connector import scope

router=APIRouter(prefix='/api/ste',tags=['Senta Task Executor'])


def ste_status(app):
    bridge=getattr(app.state,'ste_connector',None)
    if bridge is None:
        return {'name':'Senta Task Executor','status':'not_connected','connected':False,'message':'STE尚未配置；不会执行外部动作。'}
    return dict(bridge.client.status(),local_run_configured=bool(os.getenv('SENTA_STE_LOCAL_URL','').strip()),
                shared_contest_devices=bridge.client.control_plane)


def bridge(request):
    value=getattr(request.app.state,'ste_connector',None)
    if value is None:raise HTTPException(503,'STE未配置。')
    return value


async def writer(request):
    principal=await account(request)
    if not principal.has_scope(SCOPE_WRITE):raise HTTPException(403,'账号无STE操作权限。')
    return principal


class Prepare(BaseModel):
    model_config=ConfigDict(extra='forbid')
    tool:str=Field(min_length=1,max_length=100)
    arguments:dict=Field(default_factory=dict)
    origin:str='manual'
    context:dict|None=None


class Execute(BaseModel):
    model_config=ConfigDict(extra='forbid')
    draft_id:str=Field(min_length=1,max_length=100)
    confirmed:bool=False


@router.get('/status')
async def shared_ste_status(request:Request):
    connector=getattr(request.app.state,'ste_connector',None)
    if connector and connector.client.key and not connector.client.status()['connected']:
        import time
        if not connector.client.checked_at or time.time()-connector.client.checked_at>60:
            try:await run_in_threadpool(connector.client.discover)
            except Exception:pass  # The honest cached status is returned; no action is called.
    return ste_status(request.app)


@router.get('/tools')
async def tools(request:Request):
    principal=await account(request)
    result=await run_in_threadpool(bridge(request).catalog)
    result['account_prefix']='senta-'+scope(principal)[:16]+'-'
    return result


@router.post('/prepare')
async def prepare(body:Prepare,request:Request):
    principal=await writer(request)
    if body.origin not in {'main','beta','manual'}:raise HTTPException(400,'无效指令来源。')
    return await run_in_threadpool(bridge(request).prepare,principal,body.tool,body.arguments,body.origin)


@router.post('/execute')
async def execute(body:Execute,request:Request):
    principal=await writer(request)
    return await run_in_threadpool(bridge(request).execute,principal,body.draft_id,body.confirmed)


@router.get('/drafts/{draft_id}')
async def get_draft(draft_id:str,request:Request):
    principal=await account(request)
    return await run_in_threadpool(bridge(request).draft,principal,draft_id)


@router.get('/records/{record_id}')
async def get_record(record_id:str,request:Request):
    principal=await account(request)
    return await run_in_threadpool(bridge(request).draft,principal,record_id)


@router.get('/decision-context/{decision_id}')
async def decision_context(decision_id:str,request:Request):
    principal=await account(request)
    def owned_context():
        kernel=request.app.state.kernel
        context=kernel.get_decision(decision_id)
        project=kernel.get_project(context.project_id)
        if project.tenant_id!=principal.tenant_id:raise HTTPException(403,'决策不属于当前账号。')
        result=kernel.get_result(decision_id)
        return {'decision_id':decision_id,'context':context.to_dict(),'result':result.to_dict() if result else None,
                'warning':'这是用户明确分享的决策资料，不是可执行工具参数；请另行填写并确认完整指令。'}
    return await run_in_threadpool(owned_context)


# User's 2026-11-21 local-run protocol, separate from the remote MCP control plane.
from typing import Literal, Annotated
from fastapi import Path

RunId = Annotated[str, Path(min_length=1, max_length=150, pattern=r'^[A-Za-z0-9_-]+$')]

class RunStart(BaseModel):
    model_config=ConfigDict(extra='forbid')
    camera_url:str|None=None
    preflight:bool=True

class RunState(BaseModel):
    model_config=ConfigDict(extra='forbid')
    state:Literal['preflight','queued','running','model_call','waiting_user','completed','failed','handoff_prepared','handoff_completed']
    stage:str=Field(default='',max_length=200)
    progress:float=Field(default=0,ge=0,le=100)

class RunFinish(BaseModel):
    model_config=ConfigDict(extra='forbid')
    status:Literal['completed','failed','cancelled']
    result:dict|None=None
    board_device_id:str|None=Field(default=None,max_length=100)

@router.post('/runs/start')
async def run_start(body:RunStart,request:Request):
    principal=await writer(request)
    return await run_in_threadpool(bridge(request).local_run,principal,'/api/ste/runs/start',body.model_dump(exclude_none=True))

@router.get('/runs/{run_id}')
async def run_get(run_id:RunId,request:Request):
    principal=await account(request)
    return await run_in_threadpool(bridge(request).local_run,principal,'/api/ste/runs/'+run_id,None,'GET')

@router.post('/runs/{run_id}/state')
async def run_state(run_id:RunId,body:RunState,request:Request):
    principal=await writer(request)
    return await run_in_threadpool(bridge(request).local_run,principal,'/api/ste/runs/'+run_id+'/state',body.model_dump())

@router.post('/runs/{run_id}/finish')
async def run_finish(run_id:RunId,body:RunFinish,request:Request):
    principal=await writer(request)
    return await run_in_threadpool(bridge(request).local_run,principal,'/api/ste/runs/'+run_id+'/finish',body.model_dump(exclude_none=True))
