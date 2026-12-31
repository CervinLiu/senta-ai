"""2.0.1 focused offline regressions. No live network, keys or production DB."""
from pathlib import Path
from types import SimpleNamespace
import json
import pytest

from senta.api.hosted import create_hosted_app
from senta.api.hosted_models import HostedModelBoundary, BoundedAdapter
from senta.api.client import _workspace_result
from senta.core.config import load_config
from senta.core.errors import ModelUnavailableError
from senta.models.base import ModelAdapter, ModelRequest, ModelResponse
from senta.models.gateway import ModelGateway

@pytest.fixture
def app():
    cfg=load_config('test',apply_env=False)
    cfg['storage']={'backend':'memory'}
    cfg['models'].update(enabled=False,cache_enabled=False,fallback_order=[])
    cfg['auth']['token_secret']='offline-hotfix-only'
    cfg['client']={'monthly_allowance_cny':100,'daily_tasks':120}
    a=create_hosted_app(config=cfg,frontend_dir=Path(__file__).resolve().parents[2]/'frontend')
    yield a
    a.state.client_jobs.close()

class Adapter(ModelAdapter):
    supports = {"fast_chat", "structured_extract"}
    def __init__(self,name,error=None,cost=0.001):
        self.name=name;self.api_key='offline-'+name;self.chat_model='offline-'+name
        self.error=error;self.calls=0;self.cost=cost;self.provider_name=name
    def chat(self,request):
        self.calls+=1
        if self.error:raise self.error
        return ModelResponse(content='OK',adapter=self.name,model=self.chat_model,provider=self.name,
                             cost_cny=self.cost,input_tokens=4,output_tokens=1)

def req():
    return ModelRequest(messages=[{'role':'user','content':'test'}],capability='fast_chat',max_tokens=32)

def test_actual_cost_settles_and_duplicate_settlement_does_not_refund_twice(app):
    b=HostedModelBoundary(app);inner=Adapter('deepseek');wrap=BoundedAdapter(inner,b)
    wrap.chat(req())
    keys=[k for k in app.state.kernel.storage.kv()._data if k.startswith('vendor-settled-microcny-v201:') and not k.endswith(':seeded')]
    assert len(keys)==1
    assert app.state.kernel.storage.kv().get(keys[0])==1000
    ticket=b.reserve('deepseek',req());b.settle(ticket,0);b.settle(ticket,0)
    assert app.state.kernel.storage.kv().get(keys[0])==1000

def test_known_rejection_refunds_and_cooldown_prevents_repeat(app):
    b=HostedModelBoundary(app)
    bad=Adapter('kimi',ModelUnavailableError('HTTP 401',details={'status_code':401,'ambiguous':False}))
    wrapped=BoundedAdapter(bad,b)
    app.state.gateway.adapters['kimi']=wrapped
    for _ in range(2):
        with pytest.raises(ModelUnavailableError):wrapped.chat(req())
    assert bad.calls==1
    assert b.unavailable('kimi')
    from datetime import datetime,timezone
    key='vendor-settled-microcny-v201:'+datetime.now(timezone.utc).strftime('%Y-%m')
    assert app.state.kernel.storage.kv().get(key)==0

def test_explicit_primary_falls_back_once_and_reports_real_provider():
    first=Adapter('deepseek',ModelUnavailableError('HTTP 401',details={'status_code':401,'ambiguous':False}))
    second=Adapter('kimi')
    g=ModelGateway({'deepseek':first,'kimi':second},{'fast_chat':'deepseek'},fallback_order=['deepseek','kimi'])
    _,response=g.chat('fast_chat',req().messages,adapter='deepseek',allow_fallback=True,max_tokens=32)
    assert response.adapter=='kimi' and response.degraded
    assert first.calls==second.calls==1

def test_timeout_switch_is_opt_in_and_never_same_provider_retry():
    error=ModelUnavailableError('timeout',details={'ambiguous':True})
    first=Adapter('deepseek',error);second=Adapter('kimi')
    g=ModelGateway({'deepseek':first,'kimi':second},{'fast_chat':'deepseek'},fallback_order=['deepseek','kimi'])
    with pytest.raises(ModelUnavailableError):g.chat('fast_chat',req().messages,adapter='deepseek')
    assert second.calls==0
    g.allow_ambiguous_text_fallback=True
    _,response=g.chat('fast_chat',req().messages,adapter='deepseek')
    assert response.adapter=='kimi' and second.calls==1 and first.calls==2

def test_unknown_usage_or_timeout_stays_reserved(app):
    b=HostedModelBoundary(app)
    bad=Adapter('deepseek',ModelUnavailableError('timeout',details={'ambiguous':True}))
    with pytest.raises(ModelUnavailableError):BoundedAdapter(bad,b).chat(req())
    from datetime import datetime,timezone
    key='vendor-settled-microcny-v201:'+datetime.now(timezone.utc).strftime('%Y-%m')
    assert app.state.kernel.storage.kv().get(key)>0

def test_history_is_returned_with_source_version_and_stale_marker(app):
    docs=app.state.kernel.docs
    docs.save('decision_result','D201-v1-ab','P201',{'internal_id':'r','result_id':'D201-v1-ab','decision_id':'D201','created_at':'2026-11-11T00:00:00Z'})
    docs.save('client_analysis','A201','P201',{'internal_id':'a','decision_id':'D201','context_version':1,'analysis_summary':'previous analysis','created_at':'2026-11-11T00:00:00Z'})
    kernel=SimpleNamespace(docs=docs,get_result=lambda did:None)
    result=_workspace_result(kernel,SimpleNamespace(decision_id='D201',version=2))
    assert result['result_stale'] is True and result['context_version']==1
    assert result['current_context_version']==2 and result['analysis_summary']=='previous analysis'


def test_invalid_successful_response_is_not_recharged_with_another_api():
    class Invalid(Adapter):
        def chat(self,request):
            r=super().chat(request);r.content='not json';return r
    first=Invalid('deepseek');second=Adapter('kimi')
    g=ModelGateway({'deepseek':first,'kimi':second},{'structured_extract':'deepseek'},fallback_order=['deepseek','kimi'])
    g.allow_ambiguous_text_fallback=True
    with pytest.raises(ModelUnavailableError):
        g.chat('structured_extract',req().messages,json_schema={'type':'object'},adapter='deepseek')
    assert first.calls==1 and second.calls==0

# Reuse the existing local-memory API fixture; no live customer records are written.
from test_client_api import customer_app, _bootstrap, _headers, _project_and_conversation, _confirmed_decision, _wait_task

def test_compare_model_failure_still_persists_rule_result(customer_app, monkeypatch):
    client,a,fake=customer_app
    headers=_headers(_bootstrap(client))
    pid,cid=_project_and_conversation(client,headers)
    did=_confirmed_decision(client,headers,pid,cid)
    def fail(*args,**kwargs):
        raise ModelUnavailableError('Both configured APIs rejected authentication',details={'status_code':401,'ambiguous':False})
    monkeypatch.setattr(fake,'chat',fail)
    row=client.post('/v2/api/client/compare/'+did,headers=headers,json={'mode':'quick','idempotency_key':'offline201'})
    assert row.status_code==202
    task=_wait_task(client,headers,row.json()['data']['task_id'])
    assert task['status']=='completed' and task['result']['degraded']
    assert task['result']['result'] and task['result']['model_error']
    restored=client.get('/v2/api/client/workspace/'+pid,headers=headers).json()['data']
    saved=restored['analysis_bydecision'][did]
    assert saved['currentDecisionResult'] and saved['analysis_summary']

    source_version=saved['source_version']
    changed=client.patch('/v2/decisions/'+did+'/context',headers=headers,json={'problem':'changed background'})
    assert changed.status_code==200
    after=client.get('/v2/api/client/workspace/'+pid,headers=headers).json()['data']['analysis_bydecision'][did]
    assert after['result_stale'] and after['source_version']==source_version
    versions=client.get('/v2/api/client/decisions/'+did+'/versions',headers=headers).json()['data']['versions']
    past=next(v for v in versions if v['version']==source_version)
    assert past['result']['currentDecisionResult'] and past['result']['model_error']
