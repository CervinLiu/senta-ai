"""No external STE actions: mock MCP transport + memory storage only."""
import json,time
from types import SimpleNamespace
import httpx,pytest
from fastapi import HTTPException
from senta.api.ste_connector import STEMCP,STEBridge,MCPFailure,scope
from senta.storage.base import MemoryStorageAdapter

TOOLS=[{'name':'browser_open','inputSchema':{'type':'object','properties':{'url':{'type':'string'},'session_id':{'type':'string'}},'required':['url']}},
 {'name':'browser_inspect','inputSchema':{'type':'object','properties':{'session_id':{'type':'string'}},'required':[]}},
 {'name':'board_list','inputSchema':{'type':'object','properties':{}}},
 {'name':'file_write','inputSchema':{'type':'object','properties':{'path':{'type':'string'},'content':{'type':'string'}},'required':['path','content']}},
 {'name':'get_task_status','inputSchema':{'type':'object','properties':{'task_id':{'type':'string'}},'required':['task_id']}}]

class OfflineClient(STEMCP):
 def __init__(self):
  super().__init__('offline-secret');self.tools=TOOLS;self.connected=True;self.checked_at=time.time();self.calls=[];self.fail=None
 def discover(self,force=False):return self.tools
 def call(self,name,args):
  self.calls.append((name,args))
  if self.fail:raise self.fail
  data={'session_id':args.get('session_id')} if name=='browser_open' else {'profiles':['offline']}
  return {'content':[{'type':'text','text':json.dumps(data)}]}

@pytest.fixture
def case():
 return STEBridge(MemoryStorageAdapter(),OfflineClient()),SimpleNamespace(tenant_id='A',identity_id='A'),SimpleNamespace(tenant_id='B',identity_id='B')

def test_readonly_handshake_then_tools_only():
 calls=[]
 def handle(request):
  body=json.loads(request.content);calls.append(body['method'])
  if body['method']=='notifications/initialized':return httpx.Response(202)
  value={'protocolVersion':'2025-03-26'} if body['method']=='initialize' else {'tools':TOOLS}
  return httpx.Response(200,json={'jsonrpc':'2.0','id':body['id'],'result':value})
 c=STEMCP('offline-secret',httpx.MockTransport(handle));assert len(c.discover())==len(TOOLS)
 assert calls==['initialize','notifications/initialized','tools/list']
 assert c.status()['connected'] and 'offline-secret' not in json.dumps(c.status())

def test_prepare_not_execute_and_requires_confirmation(case):
 b,a,_=case;draft=b.prepare(a,'board_list',{})
 assert b.client.calls==[]
 with pytest.raises(HTTPException):b.execute(a,draft['draft_id'],False)
 assert b.client.calls==[]
 assert b.execute(a,draft['draft_id'],True)['status']=='completed'
 assert b.execute(a,draft['draft_id'],True)['status']=='completed'
 assert len(b.client.calls)==1

def test_cross_account_draft_and_resource_rejected(case):
 b,a,z=case;draft=b.prepare(a,'board_list',{})
 with pytest.raises(HTTPException):b.execute(z,draft['draft_id'],True)
 with pytest.raises(HTTPException):b.draft(z,draft['draft_id'])
 assert b.client.calls==[]

def test_schema_unknown_tool_and_local_cloud_actions_blocked(case):
 b,a,_=case
 for name,args in [('not_a_tool',{}),('file_write',{'path':'x','content':'y'}),('board_list',{'unexpected':True}),('browser_open',{'url':2})]:
  with pytest.raises(HTTPException):b.prepare(a,name,args)
 assert not b.client.calls

def test_browser_requires_own_explicit_session(case):
 b,a,z=case;sid='senta-'+scope(a)[:16]+'-one'
 with pytest.raises(HTTPException):b.prepare(a,'browser_inspect',{})
 d=b.prepare(a,'browser_open',{'url':'https://example.com','session_id':sid})
 assert b.execute(a,d['draft_id'],True)['status']=='completed'
 assert b.owns(a,'session',sid) and not b.owns(z,'session',sid)
 assert b.prepare(a,'browser_inspect',{'session_id':sid})['status']=='prepared'
 with pytest.raises(HTTPException):b.prepare(z,'browser_inspect',{'session_id':sid})

def test_unknown_action_result_never_retries(case):
 b,a,_=case;b.client.fail=MCPFailure('offline timeout',uncertain=True)
 d=b.prepare(a,'board_list',{})
 assert b.execute(a,d['draft_id'],True)['status']=='uncertain'
 assert b.execute(a,d['draft_id'],True)['status']=='uncertain'
 assert len(b.client.calls)==1

def test_expired_draft_and_unowned_tasks_rejected(case):
 b,a,_=case;d=b.prepare(a,'board_list',{})
 key='ste-draft:'+scope(a)+':'+d['draft_id'];row=b.kv.get(key);row['expires_at']=0;b.kv.set(key,row)
 with pytest.raises(HTTPException):b.execute(a,d['draft_id'],True)
 with pytest.raises(HTTPException):b.prepare(a,'get_task_status',{'task_id':'another-account-task'})
 assert not b.client.calls
