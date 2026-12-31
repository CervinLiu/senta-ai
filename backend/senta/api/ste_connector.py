"""Shared remote STE. Discovery is read-only; actions require an account draft + confirmation."""
from __future__ import annotations
import hashlib,json,os,secrets,threading,time
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime,timezone
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException
from jsonschema import Draft7Validator

URL=os.getenv('SENTA_STE_PUBLIC_URL','https://stecontrol-oe9hha4f.manus.space/mcp').rstrip('/')
if not URL.endswith('/mcp'):URL+='/mcp'
DISABLED={'submit_task':'通用任务input未公布完整子协议，暂不接收不透明批任务。',
          'file_read':'远程云端不接入用户本机文件。','file_write':'远程云端不接入用户本机文件。',
          'file_list':'远程云端不接入用户本机文件。','file_stat':'远程云端不接入用户本机文件。',
          'doc_create':'远程路径不等于用户本机，待本机执行桥接后启用。',
          'image_generate':'远程路径不等于用户本机，待本机执行桥接后启用。',
          'browser_sessions':'共享STE的全局会话列表不向其他账号公开。'}
SESSION_TOOLS={'browser_act','browser_inspect','browser_screenshot','browser_find_color','browser_close'}
TASK_TOOLS={'get_task_status','cancel_task'}
DEVICE_TOOLS={'run_hardware_action','board_action'}
ALLOWED={'browser_open','board_register','run_survey_batch','board_list','board_firmware','local_env','list_devices','camera_control'}|SESSION_TOOLS|TASK_TOOLS|DEVICE_TOOLS

class MCPFailure(Exception):
    def __init__(self,message,uncertain=False):super().__init__(message);self.uncertain=uncertain

class STEMCP:
    def __init__(self,key,transport=None):
        self.key=key;self.transport=transport;self.session='';self.version='2025-03-26'
        self.endpoint=URL
        self.control_plane=urlparse(self.endpoint).hostname=='stecontrol-oe9hha4f.manus.space'
        self.tools=[];self.checked_at=0.;self.connected=False;self.message='STE尚未做本进程只读握手。'
        self.lock=threading.RLock()

    def rpc(self,method,params,notification=False):
        if not self.key:raise MCPFailure('STE服务端密钥尚未配置。')
        callid=secrets.token_hex(8)
        payload={'jsonrpc':'2.0','method':method,'params':params}
        if not notification:payload['id']=callid
        headers={'Authorization':'Bearer '+self.key,'Accept':'application/json, text/event-stream',
                 'Content-Type':'application/json','MCP-Protocol-Version':self.version}
        if self.session:headers['Mcp-Session-Id']=self.session
        try:
            action=method=='tools/call'
            with httpx.Client(timeout=httpx.Timeout(65 if action else 5,connect=10 if action else 2),trust_env=False,follow_redirects=False,transport=self.transport) as client:
                with client.stream('POST',self.endpoint,headers=headers,json=payload) as response:
                    if not 200<=response.status_code<300:
                        raise MCPFailure('STE请求未成功（HTTP '+str(response.status_code)+'）。',method=='tools/call')
                    if response.headers.get('mcp-session-id'):self.session=response.headers['mcp-session-id']
                    if notification:return {}
                    if 'text/event-stream' in response.headers.get('content-type',''):
                        envelope=None;size=0
                        for line in response.iter_lines():
                            size+=len(line)
                            if size>1_000_000:raise MCPFailure('STE返回超过限制。',method=='tools/call')
                            if line.startswith('data:'):
                                try:candidate=json.loads(line[5:].strip())
                                except ValueError:continue
                                if candidate.get('id')==callid:envelope=candidate;break
                    else:
                        chunks=[];size=0
                        for chunk in response.iter_bytes():
                            size+=len(chunk)
                            if size>1_000_000:raise MCPFailure('STE返回超过限制。',method=='tools/call')
                            chunks.append(chunk)
                        envelope=json.loads(b''.join(chunks))
                    if not isinstance(envelope,dict) or envelope.get('id')!=callid:raise ValueError()
                    if envelope.get('error'):raise MCPFailure('STE拒绝此MCP请求；未自动重试。',method=='tools/call')
                    result=envelope.get('result')
                    if not isinstance(result,dict):raise ValueError()
                    return result
        except MCPFailure:raise
        except (httpx.HTTPError,ValueError):raise MCPFailure('STE连接中断或返回协议不匹配；未自动重试。',method=='tools/call') from None

    def discover(self,force=False):
        with self.lock:
            if self.connected and time.time()-self.checked_at<300 and not force:return deepcopy(self.tools)
            try:
                if not self.connected:
                    init=self.rpc('initialize',{'protocolVersion':self.version,'capabilities':{},'clientInfo':{'name':'Senta-AI','version':'2.0.2'}})
                    self.version=init.get('protocolVersion',self.version)
                    self.rpc('notifications/initialized',{},notification=True)
                result=self.rpc('tools/list',{})
                # Fail rather than silently hiding tools on a paginated server.
                if result.get('nextCursor'):raise MCPFailure('STE工具分页需进一步适配，暂不执行。')
                tools=result.get('tools')
                if not isinstance(tools,list) or not all(isinstance(t,dict) and isinstance(t.get('name'),str) and isinstance(t.get('inputSchema'),dict) for t in tools):raise MCPFailure('STE工具目录格式不兼容。')
                for tool in tools:Draft7Validator.check_schema(tool['inputSchema'])
                self.tools=tools;self.connected=True;self.checked_at=time.time();self.message='只读MCP握手和工具目录已确认；实际操作未经本轮验证。'
                return deepcopy(tools)
            except Exception as error:
                self.connected=False;self.checked_at=time.time();self.message=str(error) if isinstance(error,MCPFailure) else 'STE工具目录校验失败。'
                raise MCPFailure(self.message) from None

    def call(self,name,args):
        # No retry: an HTTP error after send may still have caused an external action.
        with self.lock:return self.rpc('tools/call',{'name':name,'arguments':args})

    def status(self):
        current=self.connected and time.time()-self.checked_at<300
        return {'name':'Senta Task Executor','status':'connected' if current else ('needs_check' if self.key else 'not_configured'),
                'connected':current,'message':self.message if current else '打开共享STE窗口进行只读连接检查；未执行动作。',
                'tool_count':len(self.tools) if current else 0,'checked_at':datetime.fromtimestamp(self.checked_at,timezone.utc).isoformat() if self.checked_at else None}


def scope(principal):
    return hashlib.sha256((principal.tenant_id+'\0'+principal.identity_id).encode()).hexdigest()


def tool_data(result):
    data=result.get('structuredContent')
    if isinstance(data,dict):return data
    for item in result.get('content',[]):
        if item.get('type')=='text':
            try:parsed=json.loads(item.get('text',''))
            except (ValueError,TypeError):continue
            if isinstance(parsed,dict):return parsed
    return {}


def resource_id(data,key):
    value=data.get(key)
    if isinstance(value,str) and value:return value
    for child in ('data','result','session','task','device'):
        node=data.get(child)
        if isinstance(node,dict):
            found=resource_id(node,key)
            if found:return found
    return None


class STEBridge:
    def __init__(self,storage,client):
        self.storage=storage;self.kv=storage.kv();self.client=client;self.local=threading.RLock()

    def local_run(self,principal,path,body=None,method='POST'):
        base=os.getenv('SENTA_STE_LOCAL_URL','').rstrip('/')
        if not base:raise HTTPException(503,'本机STE运行会话未配置；云端不能用127.0.0.1访问用户电脑，普通聊天仍可继续。')
        headers={'X-Senta-Account':scope(principal),'Accept':'application/json'}
        # This is a deployment-owned local bridge, never a frontend supplied endpoint.
        try:
            with httpx.Client(timeout=httpx.Timeout(5,connect=2),trust_env=False,follow_redirects=False) as client:
                response=client.request(method,base+path,headers=headers,json=body)
            data=response.json()
        except (httpx.HTTPError,ValueError):raise HTTPException(503,'本机STE运行会话连接失败或结果未确认；不会自动重试。') from None
        if not 200<=response.status_code<300 or not isinstance(data,dict) or data.get('ok') is False or data.get('success') is False:raise HTTPException(503,'本机STE运行会话未返回成功响应；不会自动重试。')
        return data

    @contextmanager
    def mutation(self,key):
        lock='ste-lock:'+key;owner=secrets.token_hex(12)
        distributed=hasattr(self.storage,'acquire_lock')
        if distributed:
            if not self.storage.acquire_lock(lock,owner,90):raise HTTPException(409,'这条STE指令正在处理，请勿重复执行。')
        else:self.local.acquire()
        try:yield
        finally:
            if distributed:self.storage.release_lock(lock,owner)
            else:self.local.release()

    def catalog(self):
        try:tools=self.client.discover()
        except MCPFailure as error:raise HTTPException(503,str(error)) from None
        resource_constraint=('当前是共享比赛控制平面：库存与Agent状态是共享状态，不是账号专属硬件；仅明确确认GPIO10=0安全关灯，摄像头仅status。'
                             if self.client.control_plane else '仅操作当前账号已登记的任务、浏览器会话和开发板。')
        return {'tools':[dict(t,allowed=t['name'] in ALLOWED,message=DISABLED.get(t['name'],'')) for t in tools],
                'constraints':['每条动作先准备完整JSON，再明确确认执行。',resource_constraint,'云端接口不会控制用户本机文件；不透明批任务暂不开放。','不得编造患者资料、调查答案或未经授权提交真实医疗记录。']}

    def owns(self,principal,kind,value):
        return bool(value and self.kv.get('ste-own:'+scope(principal)+':'+kind+':'+str(value)))

    def policy(self,principal,tool,args):
        if tool not in ALLOWED:raise HTTPException(400,DISABLED.get(tool,'这项工具尚未开放，不能仅凭名称执行。'))
        if self.client.control_plane:
            if tool=='get_task_status' and not args:return
            if tool=='board_action':
                parameters=args.get('parameters',{})
                if (args.get('confirmed') is not True or args.get('action')!='digital_write'
                    or set(parameters)!={'pin','value'} or parameters.get('pin')!=10 or parameters.get('value')!=0):
                    raise HTTPException(400,'当前控制平面只允许明确确认GPIO10=0安全关灯，不接受其他硬件动作。')
                return
            if tool=='camera_control' and args.get('action')!='status':
                raise HTTPException(400,'当前云端控制平面仅能读取本机Agent上报的摄像头状态，不能替代本机拍照。')
        if tool in SESSION_TOOLS and not self.owns(principal,'session',args.get('session_id')):raise HTTPException(403,'请填写由当前账号创建的明确浏览器session_id，不使用STE默认共享会话。')
        if tool in TASK_TOOLS and not self.owns(principal,'task',args.get('task_id')):raise HTTPException(403,'任务不属于当前账号。')
        if tool in DEVICE_TOOLS and not self.owns(principal,'device',args.get('device_id')):raise HTTPException(403,'开发板不属于当前账号，请先在共享窗口登记。')
        if tool=='board_register':
            prefix='senta-'+scope(principal)[:16]+'-'
            if not isinstance(args.get('device_id'),str) or not args['device_id'].startswith(prefix):raise HTTPException(400,'开发板device_id必须以 '+prefix+' 开头，以隔离账号。')
        if tool=='browser_open' and not args.get('session_id'):
            raise HTTPException(400,'browser_open须填写新的账号专属session_id（以 senta-'+scope(principal)[:16]+'- 开头）。')
        if tool=='browser_open' and not self.owns(principal,'session',args.get('session_id')):
            if not args['session_id'].startswith('senta-'+scope(principal)[:16]+'-'):raise HTTPException(403,'新浏览器session_id须使用账号专属前缀。')

    def validate(self,principal,tool,args):
        found=next((t for t in self.catalog()['tools'] if t['name']==tool),None)
        if not found:raise HTTPException(400,'STE未公布该工具。')
        schema=deepcopy(found['inputSchema']);schema['additionalProperties']=False
        error=next(iter(Draft7Validator(schema).iter_errors(args)),None)
        if error:raise HTTPException(400,'参数不符合STE工具协议，请核对必填项、类型和范围。')
        self.policy(principal,tool,args)
        return hashlib.sha256(json.dumps(found['inputSchema'],sort_keys=True).encode()).hexdigest()

    def prepare(self,principal,tool,args,origin='manual',context=None):
        if len(json.dumps(args,ensure_ascii=False))>100000:raise HTTPException(400,'STE指令过长。')
        digest=self.validate(principal,tool,args)
        id=secrets.token_urlsafe(24);key='ste-draft:'+scope(principal)+':'+id
        row={'draft_id':id,'tool':tool,'arguments':deepcopy(args),'origin':origin,'status':'prepared',
             'expires_at':time.time()+900,'schema_hash':digest,
             'warning':'STE会操作外部资源。请核对完整JSON和真实数据；不得编造问卷结果。','account_prefix':'senta-'+scope(principal)[:16]+'-'}
        self.kv.set(key,row,86400)
        return self.public(row)

    def public(self,row):
        allowed={'draft_id','tool','arguments','origin','status','expires_at','warning','result','error','record_id','account_prefix'}
        return {k:deepcopy(v) for k,v in row.items() if k in allowed}

    def draft(self,principal,id):
        row=self.kv.get('ste-draft:'+scope(principal)+':'+id)
        if not isinstance(row,dict):raise HTTPException(404,'STE草稿不存在或不属于当前账号。')
        return self.public(row)

    def execute(self,principal,id,confirmed):
        if not confirmed:raise HTTPException(400,'请先核对完整参数并明确确认。')
        key='ste-draft:'+scope(principal)+':'+id
        with self.mutation(key):
            row=self.kv.get(key)
            if not isinstance(row,dict):raise HTTPException(404,'STE草稿不存在或不属于当前账号。')
            if row['status'] in {'completed','failed','uncertain'}:return self.public(row)
            if row['status']=='executing':raise HTTPException(409,'此动作曾发出但结果未确认；请到STE主界面核对，不能重复发送。')
            if row['expires_at']<time.time():raise HTTPException(409,'指令确认已过期，请重新准备。')
            if self.validate(principal,row['tool'],row['arguments'])!=row['schema_hash']:raise HTTPException(409,'STE协议已变化，请重新准备并确认。')
            row['status']='executing';row['record_id']=id;self.kv.set(key,row,86400)
            try:
                result=self.client.call(row['tool'],row['arguments'])
                # Strip images from browser return; screenshot bytes are not general chat memory.
                clean=json.dumps(result,ensure_ascii=False).replace(self.client.key,'[REDACTED]') if self.client.key else json.dumps(result,ensure_ascii=False)
                result=json.loads(clean)
                result['content']=[block for block in result.get('content',[]) if block.get('type')!='image']
                row['result']=result;row['status']='failed' if result.get('isError') else 'completed'
                data=tool_data(result)
                if data.get('ok') is False or data.get('success') is False:
                    row['status']='failed'
                if row['status']=='completed' and row['tool']=='board_action':
                    # RPC acceptance is not proof that a local Agent executed a queued action.
                    remote_state=data.get('status') or data.get('state')
                    for name in ('data','result','command'):
                        child=data.get(name)
                        if isinstance(child,dict):remote_state=child.get('status') or child.get('state') or remote_state
                    if remote_state in {'queued','pending','running','uncertain','timeout','unknown'} or (self.client.control_plane and remote_state not in {'confirmed','completed','succeeded'}):
                        row['status']='uncertain';row['error']='控制平面已接收请求，但本机硬件尚未确认执行；请查看Agent/动作状态，不要重复提交。'
                if row['status']=='completed':
                    for tool,kind,field in [('browser_open','session','session_id'),('run_survey_batch','task','task_id'),('board_register','device','device_id')]:
                        if row['tool']==tool:
                            rid=resource_id(data,field)
                            # A remote resource must be present in the actual response, not invented.
                            expected=row['arguments'].get(field)
                            if rid and (kind=='task' or rid==expected):
                                self.kv.set('ste-own:'+scope(principal)+':'+kind+':'+rid,{'draft_id':id})
                            elif kind in {'session','device'}:
                                row['status']='uncertain';row['error']='STE未明确返回请求的账号专属资源编号，未赋予后续访问权，请到STE核对。'
                    if row['tool']=='list_devices' and not self.client.control_plane:
                        # Never expose other accounts' device records through a shared remote key.
                        items=data.get('devices',data.get('data',{}).get('devices',[]) if isinstance(data.get('data'),dict) else [])
                        own=[d for d in items if isinstance(d,dict) and self.owns(principal,'device',d.get('device_id'))]
                        row['result']={'content':[{'type':'text','text':json.dumps({'devices':own},ensure_ascii=False)}]}
                    if row['tool']=='browser_close':self.kv.delete('ste-own:'+scope(principal)+':session:'+row['arguments']['session_id'])
            except MCPFailure as error:
                row['status']='uncertain' if error.uncertain else 'failed';row['error']=str(error)
            except Exception:
                row['status']='uncertain';row['error']='STE返回处理未确认，请到STE主界面核对；未自动重试。'
            self.kv.set(key,row,86400)
            return self.public(row)
