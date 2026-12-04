"""Validate the platform bearer server-side; never trust client-supplied user IDs."""
import hashlib
import hmac
import time
from dataclasses import dataclass
import httpx
from fastapi import HTTPException


@dataclass(frozen=True)
class VerifiedIdentity:
    owner_id: str
    display_name: str = ''


class PlatformIdentity:
    def __init__(self, transport=None):
        self.transport = transport
        self.cache = {}

    async def user(self, authorization: str, cfg, service_key: str = ''):
        return (await self.profile(authorization, cfg, service_key)).owner_id

    async def profile(self, authorization: str, cfg, service_key: str = ''):
        # A supplied but invalid key must never downgrade to anonymous/local identity.
        if service_key:
            if not cfg.service_api_key or not hmac.compare_digest(service_key.encode(), cfg.service_api_key.encode()):
                raise HTTPException(401, 'API key無效')
        # The shared key identifies the application, never its end user. The OME
        # token is injected by DaoStore and verified with the identity provider.
        ome = bool(service_key)
        userinfo_url = cfg.ome_userinfo_url if ome else cfg.auth_userinfo_url
        if not userinfo_url:
            if cfg.service_api_key:
                raise HTTPException(401, '請提供有效的API key')
            if cfg.environment != 'local':
                raise HTTPException(503, '服務身份驗證未配置')
            return VerifiedIdentity('local')
        if not authorization.startswith('Bearer ') or len(authorization) < 10:
            raise HTTPException(401, '請重新登入DaoStore')
        digest = hashlib.sha256(authorization.encode()).hexdigest()
        key = (userinfo_url, 'ome' if ome else 'platform', digest)
        cached = self.cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            async with httpx.AsyncClient(timeout=10, transport=self.transport, follow_redirects=False) as client:
                response = await client.get(userinfo_url, headers={'Authorization': authorization})
            if response.status_code in {401,403}:
                raise HTTPException(401, '登入已失效，請重新開啟應用')
            if response.status_code != 200:
                raise HTTPException(503, '身份服務暫時無法使用')
            payload = response.json()
            data = payload if ome else payload.get('data') if isinstance(payload, dict) else None
            user_id = data.get('sub' if ome else 'userId') if isinstance(data, dict) else None
            if not isinstance(user_id, (str,int)) or isinstance(user_id, bool) or not str(user_id).strip():
                raise HTTPException(401, '身份服務沒有返回有效用戶')
            name = next((data.get(field).strip()[:200] for field in ('name','displayName','preferred_username') if isinstance(data.get(field),str) and data.get(field).strip()), '')
            verified = VerifiedIdentity(('ome:' if ome else '') + str(user_id).strip(), name)
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, '身份服務暫時無法使用') from None
        if len(self.cache) >= 1024:
            self.cache = {k:v for k,v in self.cache.items() if v[0] > time.monotonic()}
            if len(self.cache) >= 1024: self.cache.clear()
        self.cache[key] = (time.monotonic() + 30, verified)
        return verified
