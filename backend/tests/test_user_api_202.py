"""Offline personal API checks, no provider calls or production DB."""
import socket
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from senta.api.user_api import UserAPIService, PersonalAPIInput, PersonalAdapter, safe_endpoint
from senta.storage.base import MemoryStorageAdapter
from senta.models.gateway import ModelGateway
from senta.models.base import ModelRequest
from senta.core.errors import ModelUnavailableError


def principal(identity='account-a'):
    return SimpleNamespace(tenant_id=identity,identity_id=identity)


@pytest.fixture
def service(monkeypatch):
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**k:[(socket.AF_INET,socket.SOCK_STREAM,6,'',('8.8.8.8',443))])
    return UserAPIService(MemoryStorageAdapter(),'offline-encryption-secret')


def value(**extra):
    return PersonalAPIInput(**({'base_url':'https://custom.example/v1','model':'test-model','api_key':'offline-private-key','enabled':True}|extra))


def test_account_config_encrypted_and_not_returned(service):
    a,b=principal(),principal('account-b')
    result=service.save(a,value())
    assert result['enabled'] and result['key_set'] and 'api_key' not in result
    assert 'offline-private-key' not in str(service.record(a))
    assert service.private(a)['api_key']=='offline-private-key'
    assert service.public(b)['configured'] is False
    service.remove(b)
    assert service.public(a)['configured']


def test_empty_key_preserves_same_endpoint_but_not_another(service):
    a=principal();service.save(a,value())
    service.save(a,value(api_key='',model='another-model'))
    assert service.private(a)['api_key']=='offline-private-key'
    with pytest.raises(HTTPException):service.save(a,value(api_key='',base_url='https://other.example/v1'))


def test_private_mixed_and_credential_urls_rejected(monkeypatch):
    for url in ['http://localhost/v1','https://u:password@example.com/v1','https://example.com/v1?key=secret','https://example.com:8080/v1']:
        with pytest.raises(HTTPException):safe_endpoint(url)
    monkeypatch.setattr(socket,'getaddrinfo',lambda *a,**k:[(socket.AF_INET,socket.SOCK_STREAM,6,'',('127.0.0.1',443))])
    with pytest.raises(HTTPException):safe_endpoint('https://example.com/v1')


def test_disabled_api_returns_to_original_route(service):
    a=principal();service.save(a,value(enabled=False))
    assert service.beta_provider(a) is None
    assert service.core_adapter({'tenant_id':a.tenant_id,'user_id':a.identity_id}) is None


def test_core_route_and_cache_are_account_specific(service):
    a=principal();service.save(a,value())
    adapter=service.core_adapter({'tenant_id':a.tenant_id,'user_id':a.identity_id})
    gateway=ModelGateway({},routes={},fallback_order=[])
    gateway.account_route=lambda:adapter
    chain,_=gateway._route_chain('fast_chat','deepseek',True)
    assert len(chain)==1 and chain[0][0].startswith('personal_')
    b=principal('account-b');service.save(b,value())
    other=service.core_adapter({'tenant_id':b.tenant_id,'user_id':b.identity_id})
    assert other.name != adapter.name


def test_requests_pin_public_ip_and_keep_original_tls_host(service):
    adapter=service.core_adapter({'tenant_id':'account-a','user_id':'account-a'})
    # No config yet; construct an isolated adapter instead.
    assert adapter is None
    calls=[]
    def handle(request):
        calls.append(request)
        return httpx.Response(200,json={'model':'test-model','choices':[{'message':{'content':'offline reply'}}],'usage':{'prompt_tokens':1,'completion_tokens':2}})
    adapter=PersonalAdapter('https://custom.example/v1','offline-key','test-model',request_profile='generic',transport=httpx.MockTransport(handle))
    response=adapter.chat(ModelRequest(messages=[{'role':'user','content':'offline'}],capability='fast_chat',max_tokens=10))
    assert response.content=='offline reply'
    assert calls[0].url.host=='8.8.8.8'
    assert calls[0].headers['host']=='custom.example'
    assert calls[0].extensions['sni_hostname']=='custom.example'


def test_personal_rejection_never_falls_back_to_platform(service):
    a=principal();service.save(a,value())
    adapter=service.core_adapter({'tenant_id':a.tenant_id,'user_id':a.identity_id})
    adapter.transport=httpx.MockTransport(lambda r:httpx.Response(401))
    gateway=ModelGateway({},routes={},fallback_order=['deepseek','kimi'])
    gateway.account_route=lambda:adapter
    with pytest.raises(ModelUnavailableError):gateway.chat('fast_chat',[{'role':'user','content':'offline'}],adapter='kimi')


def test_guest_account_with_anon_prefix_is_allowed_but_unregistered_anonymous_is_not(monkeypatch):
    import asyncio
    import senta.api.user_api as module
    import senta.auth.login_modes as login
    guest=SimpleNamespace(identity_id='anon-valid-guest',tenant_id='anon-valid-guest',identity_type=SimpleNamespace(value='user'))
    monkeypatch.setattr(module,'customer_principal',lambda request:guest)
    monkeypatch.setattr(login,'LoginService',lambda app:SimpleNamespace(profile=lambda identity:{'mode':'guest'}))
    request=SimpleNamespace(app=object())
    assert asyncio.run(module.account(request)) is guest
    monkeypatch.setattr(login,'LoginService',lambda app:SimpleNamespace(profile=lambda identity:None))
    with pytest.raises(HTTPException) as error:asyncio.run(module.account(request))
    assert error.value.status_code==401
