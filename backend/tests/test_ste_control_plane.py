"""Targeted migration checks. Memory storage and mocks only; no hardware or managed DB."""
import json
from types import SimpleNamespace
import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from senta.api import ste_access
from senta.api.ste_connector import STEMCP, STEBridge, scope
from senta.storage.base import MemoryStorageAdapter

PRINCIPAL = SimpleNamespace(tenant_id='offline-A', identity_id='offline-A', has_scope=lambda _: True)
TOOLS = [
    {'name': 'get_task_status', 'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'name': 'camera_control', 'inputSchema': {'type': 'object', 'properties': {'action': {'enum': ['status', 'capture']}}, 'required': ['action']}},
    {'name': 'board_action', 'inputSchema': {'type': 'object', 'properties': {'device_id': {'type': 'string'}, 'action': {'type': 'string'}, 'parameters': {'type': 'object'}, 'confirmed': {'type': 'boolean'}}, 'required': ['device_id', 'action', 'parameters', 'confirmed']}}
]

class ControlClient(STEMCP):
    def __init__(self):
        super().__init__('offline-only')
        self.control_plane = True
        self.calls = []
    def discover(self, force=False):
        return TOOLS
    def call(self, name, args):
        self.calls.append((name, args))
        return {'content': [{'type': 'text', 'text': json.dumps({'status': 'queued', 'command': {'status': 'pending'}})}]}

def service():
    return STEBridge(MemoryStorageAdapter(), ControlClient())

def test_new_status_schema_and_camera_boundary():
    b = service()
    assert b.prepare(PRINCIPAL, 'get_task_status', {})['status'] == 'prepared'
    assert b.prepare(PRINCIPAL, 'camera_control', {'action': 'status'})['status'] == 'prepared'
    with pytest.raises(HTTPException):
        b.prepare(PRINCIPAL, 'get_task_status', {'task_id': 'old-protocol'})
    with pytest.raises(HTTPException):
        b.prepare(PRINCIPAL, 'camera_control', {'action': 'capture'})
    assert b.client.calls == []

def test_only_confirmed_safe_off_and_queue_is_not_success():
    b = service()
    args = {'device_id': 'senta-com5-live', 'action': 'digital_write', 'parameters': {'pin': 10, 'value': 0}, 'confirmed': True}
    for bad in [dict(args, confirmed=False), dict(args, parameters={'pin': 10, 'value': 1}), dict(args, action='unknown')]:
        with pytest.raises(HTTPException):
            b.prepare(PRINCIPAL, 'board_action', bad)
    draft = b.prepare(PRINCIPAL, 'board_action', args)
    with pytest.raises(HTTPException):
        b.execute(PRINCIPAL, draft['draft_id'], False)
    assert b.execute(PRINCIPAL, draft['draft_id'], True)['status'] == 'uncertain'
    assert b.execute(PRINCIPAL, draft['draft_id'], True)['status'] == 'uncertain'
    assert len(b.client.calls) == 1

def test_local_not_configured_fails_immediately(monkeypatch):
    monkeypatch.delenv('SENTA_STE_LOCAL_URL', raising=False)
    def forbidden(*a, **kw):
        pytest.fail('unconfigured local run must not create a network client')
    monkeypatch.setattr(httpx, 'Client', forbidden)
    with pytest.raises(HTTPException) as failure:
        service().local_run(PRINCIPAL, '/api/ste/runs/start', {'preflight': True})
    assert failure.value.status_code == 503

def test_proxy_account_header_and_no_secret_or_retry(monkeypatch):
    monkeypatch.setenv('SENTA_STE_LOCAL_URL', 'http://127.0.0.1:3001')
    requests = []
    original = httpx.Client
    def handle(request):
        requests.append(request)
        return httpx.Response(200, json={'ok': True, 'data': {'run_id': 'offline-run'}})
    monkeypatch.setattr(httpx, 'Client', lambda **kw: original(transport=httpx.MockTransport(handle), **kw))
    assert service().local_run(PRINCIPAL, '/api/ste/runs/start', {'preflight': True})['ok']
    assert len(requests) == 1
    assert requests[0].headers['X-Senta-Account'] == scope(PRINCIPAL)
    assert 'authorization' not in requests[0].headers

def test_run_route_fields_paths_and_write_permission(monkeypatch):
    app = FastAPI()
    app.state.ste_connector = service()
    app.include_router(ste_access.router)
    async def identity(request):
        return PRINCIPAL
    monkeypatch.setattr(ste_access, 'account', identity)
    monkeypatch.delenv('SENTA_STE_LOCAL_URL', raising=False)
    with TestClient(app) as client:
        assert client.post('/api/ste/runs/start', json={'preflight': True}).status_code == 503
        assert client.post('/api/ste/runs/start', json={'extra': 'bad'}).status_code == 422
        assert client.post('/api/ste/runs/unsafe.id/state', json={'state': 'running'}).status_code == 422
        assert client.post('/api/ste/runs/id/state', json={'state': 'running', 'progress': 101}).status_code == 422
        assert client.post('/api/ste/runs/id/finish', json={'status': 'failed', 'result': 'bad string'}).status_code == 422
        PRINCIPAL.has_scope = lambda _: False
        try:
            assert client.post('/api/ste/runs/id/state', json={'state': 'running'}).status_code == 403
        finally:
            PRINCIPAL.has_scope = lambda _: True
