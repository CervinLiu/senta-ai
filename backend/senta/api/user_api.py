"""Account-owned OpenAI-compatible API settings shared by Core and beta."""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken
from fastapi import APIRouter, Request, HTTPException
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from senta.api.client import customer_principal
from senta.auth.identities import SCOPE_WRITE
from senta.models.openai_compat import OpenAICompatAdapter
from senta.core.errors import ModelUnavailableError

router = APIRouter(prefix="/api/user-api", tags=["个人API"])


def safe_endpoint(base_url):
    """Return normalized URL, public DNS-pinned address, and TLS hostname.
    HTTPS/443 only; no redirects, userinfo, query secrets, private DNS or rebinding.
    """
    try:
        parts = urlsplit(base_url.strip())
        if parts.scheme != "https" or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment or parts.port not in (None, 443):
            raise ValueError()
        host = parts.hostname.encode('idna').decode('ascii')
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        ips = list(dict.fromkeys(str(item[4][0]) for item in addresses))
        if not ips or any(not ipaddress.ip_address(ip).is_global or ipaddress.ip_address(ip).is_multicast for ip in ips):
            raise ValueError()
        ip = ips[0]
        pinned = '[' + ip + ']' if ':' in ip else ip
        path = parts.path.rstrip('/')
        return urlunsplit(('https',host,path,'','')), pinned, host
    except (ValueError, OSError, UnicodeError):
        raise HTTPException(400, "API地址须为公网HTTPS/443地址，不能含密码、查询参数或指向服务器内网。") from None


class PersonalAPIInput(BaseModel):
    base_url: str = Field(min_length=8, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    profile: str = 'generic'
    api_key: str = Field(default='', max_length=4096)
    enabled: bool = False


class PersonalAdapter(OpenAICompatAdapter):
    """Pin network address while verifying the original TLS certificate/SNI."""
    def _post_json(self, path, payload, operation):
        try:
            normalized, address, host = safe_endpoint(self.base_url)
        except HTTPException:
            raise ModelUnavailableError('个人API端点无效或不属于公网，未发送请求。', details={'provider':'personal','ambiguous':False}) from None
        source = urlsplit(normalized)
        url = 'https://' + address + source.path + path
        try:
            with httpx.Client(timeout=self.timeout, trust_env=False, follow_redirects=False, transport=self.transport) as client:
                response = client.post(url, json=payload,
                    headers={**self._headers(), 'Host':host}, extensions={'sni_hostname':host})
            if response.status_code >= 300:
                raise ModelUnavailableError(f'个人API请求未成功（HTTP {response.status_code}），未切回平台API。', details={'provider':'personal','status_code':response.status_code,'ambiguous':response.status_code >= 500})
            data = response.json()
            if not isinstance(data,dict):raise ValueError()
            return data
        except ModelUnavailableError:raise
        except httpx.HTTPError:
            raise ModelUnavailableError('个人API连接超时或中断，未切回平台API。', details={'provider':'personal','ambiguous':True}) from None
        except ValueError:
            raise ModelUnavailableError('个人API未返回兼容JSON，未切回平台API。', details={'provider':'personal','ambiguous':True}) from None


class UserAPIService:
    def __init__(self, storage, secret):
        self.kv = storage.kv()
        key = base64.urlsafe_b64encode(hashlib.sha256(('senta-personal-api-v202:'+secret).encode()).digest())
        self.cipher = Fernet(key)

    @staticmethod
    def scope(tenant, identity):
        return hashlib.sha256((str(tenant)+'\0'+str(identity)).encode()).hexdigest()

    def key(self, principal):
        return 'user-api:v202:' + self.scope(principal.tenant_id,principal.identity_id)

    def record(self, principal):
        return self.kv.get(self.key(principal)) or {}

    def public(self, principal):
        row = self.record(principal)
        return {key:row.get(key,default) for key,default in [('enabled',False),('base_url',''),('model',''),('profile','generic')]} | {'configured':bool(row),'key_set':bool(row.get('key_cipher'))}

    def save(self, principal, value):
        if value.profile not in {'generic','deepseek','kimi'} or not value.model.strip() or any(ord(c)<32 for c in value.model):
            raise HTTPException(400,'无效模型名称或API协议。')
        normalized, _, _ = safe_endpoint(value.base_url)
        old = self.record(principal)
        supplied = value.api_key.strip()
        if supplied and any(ord(c)<32 for c in supplied):raise HTTPException(400,'密钥格式不正确。')
        ciphertext = self.cipher.encrypt(supplied.encode()).decode() if supplied else old.get('key_cipher','')
        if not ciphertext:raise HTTPException(400,'首次保存需要填写API密钥。')
        # Empty key can preserve only the same endpoint: never forward an old key to a new host.
        if not supplied and normalized != old.get('base_url'):
            raise HTTPException(400,'更换API地址必须重新填写密钥，避免把旧密钥发给另一家。')
        self.kv.set(self.key(principal), {'enabled':value.enabled,'base_url':normalized,'model':value.model.strip(),'profile':value.profile,'key_cipher':ciphertext})
        return self.public(principal)

    def remove(self, principal):
        self.kv.delete(self.key(principal))
        return self.public(principal)

    def private(self, principal):
        row = self.record(principal)
        if not row.get('enabled'):return None
        try: key = self.cipher.decrypt(row['key_cipher'].encode()).decode()
        except (InvalidToken,KeyError):raise HTTPException(503,'个人API密钥暂时无法解密，请在设置中重新保存。') from None
        return dict(row,api_key=key)

    def beta_provider(self, principal):
        row=self.private(principal)
        if not row:return None
        from senta.api.beta import Provider
        return Provider('personal',row['base_url'],row['api_key'],row['model'],row['profile'])

    def core_adapter(self, owner):
        if not owner.get('tenant_id') or not owner.get('user_id'):return None
        from types import SimpleNamespace
        principal=SimpleNamespace(tenant_id=owner['tenant_id'],identity_id=owner['user_id'])
        try:row=self.private(principal)
        except HTTPException:
            raise ModelUnavailableError('个人API配置暂时不可用，未切回平台API。',details={'ambiguous':False,'provider':'personal'}) from None
        if not row:return None
        scope=self.scope(principal.tenant_id,principal.identity_id)[:16]
        config_hash=hashlib.sha256((row['base_url']+row['model']+row['api_key']).encode()).hexdigest()[:12]
        return PersonalAdapter(row['base_url'],row['api_key'],row['model'],timeout_seconds=35,
            provider_name='personal',adapter_name='personal_'+scope+'_'+config_hash,request_profile=row['profile'])


async def account(request):
    principal=await run_in_threadpool(customer_principal,request)
    from senta.auth.login_modes import LoginService
    profile=await run_in_threadpool(lambda: LoginService(request.app).profile(principal.identity_id))
    if principal.identity_type.value != 'user' or not profile or profile.get('mode') not in {'email','local','guest'}:
        raise HTTPException(401,'请先登录账号，个人API配置只按账号保存。')
    return principal


@router.get('')
async def get_settings(request: Request):
    principal=await account(request)
    return await run_in_threadpool(request.app.state.user_api.public,principal)


@router.put('')
async def save_settings(value: PersonalAPIInput, request: Request):
    principal=await account(request)
    if not principal.has_scope(SCOPE_WRITE):raise HTTPException(403,'当前账号没有写入权限。')
    return await run_in_threadpool(request.app.state.user_api.save,principal,value)


@router.delete('')
async def remove_settings(request: Request):
    principal=await account(request)
    if not principal.has_scope(SCOPE_WRITE):raise HTTPException(403,'当前账号没有写入权限。')
    return await run_in_threadpool(request.app.state.user_api.remove,principal)
