"""Offline beta checks; never call providers or production storage."""
import asyncio
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from senta.api.beta import BetaChat, BetaChatService, Provider, router
from senta.api.ste_access import router as ste_router
from senta.api.app import _install_trace_middleware


def provider(name):
    return Provider(name, 'https://' + name + '.invalid/v1', 'offline-only', 'offline-model', name)


def body(selected='auto'):
    return BetaChat(messages=[{'role': 'user', 'content': 'offline test'}], provider=selected)


def test_direct_chat_and_explicit_fallback_without_decision_framework():
    calls=[]
    def transport(request):
        calls.append(request.url.host)
        if request.url.host=='kimi.invalid':return httpx.Response(401)
        return httpx.Response(200,json={'choices':[{'message':{'content':'offline response'}}]})
    service=BetaChatService([provider('deepseek'),provider('kimi')],transport=httpx.MockTransport(transport))
    result=asyncio.run(service.chat(body('kimi')))
    assert result=={'text':'offline response','provider':'deepseek','switched':True}
    assert calls==['kimi.invalid','deepseek.invalid']
    assert not hasattr(service,'kernel') and not hasattr(service,'gateway')


def test_both_rejected_no_fake_answer():
    service=BetaChatService([provider('deepseek'),provider('kimi')],transport=httpx.MockTransport(lambda r:httpx.Response(401)))
    with pytest.raises(HTTPException) as error:asyncio.run(service.chat(body()))
    assert error.value.status_code==502 and '401' in error.value.detail


def test_timeout_does_not_silently_double_charge():
    calls=[]
    def transport(request):
        calls.append(request.url.host)
        raise httpx.ReadTimeout('offline',request=request)
    service=BetaChatService([provider('deepseek'),provider('kimi')],transport=httpx.MockTransport(transport))
    with pytest.raises(HTTPException) as error:asyncio.run(service.chat(body()))
    assert error.value.status_code==504 and len(calls)==1


def test_ephemeral_token_validation_and_no_message_storage():
    service=BetaChatService([])
    with pytest.raises(HTTPException):service.authorize('Bearer invalid')
    token=service.session('offline')
    service.authorize('Bearer '+token)
    assert len(service.sessions[token])==2
    assert not hasattr(service,'messages')
    for _ in range(5):service.authorize('Bearer '+token)
    with pytest.raises(HTTPException) as error:service.authorize('Bearer '+token)
    assert error.value.status_code==429


def test_account_api_rejects_anonymous_access_without_core_usage_records():
    def forbidden(*args,**kwargs):raise AssertionError('Core storage/audit touched by beta')
    app=FastAPI()
    app.state.kernel=SimpleNamespace(audit=SimpleNamespace(record=forbidden))
    app.state.rate_limiter=SimpleNamespace(check=forbidden)
    app.state.beta_chat=BetaChatService([provider('deepseek')],transport=httpx.MockTransport(lambda r:httpx.Response(200,json={'choices':[{'message':{'content':'offline response'}}]})))
    app.include_router(router);app.include_router(ste_router)
    _install_trace_middleware(app,{})
    with TestClient(app) as client:
        assert client.get('/api/beta/session').status_code==401
        assert client.get('/api/ste/status').json()['connected'] is False
        assert client.get('/api/beta/conversations').status_code==401


def test_ephemeral_daily_call_limit_is_not_unlimited():
    service=BetaChatService([provider('deepseek')],daily_calls=1,transport=httpx.MockTransport(lambda r:httpx.Response(401)))
    with pytest.raises(HTTPException):asyncio.run(service.chat(body()))
    with pytest.raises(HTTPException) as error:asyncio.run(service.chat(body()))
    assert error.value.status_code==429
