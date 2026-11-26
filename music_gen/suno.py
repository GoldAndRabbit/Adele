"""Suno's official MCP transport and loopback OAuth authorization."""
import asyncio
import base64
import hashlib
import json
import os
import tempfile
from pathlib import Path
import secrets
import time
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse

MCP_URL = "https://api.suno.com/mcp"
ISSUER = "https://studio-api-prod.suno.com/api/v2/external/oauth"
LOCAL = "http://127.0.0.1:8765"
CALLBACK = LOCAL + "/api/suno/callback"
SCOPES = "api:v0 credits:spend download library:read library:write profile:read offline_access"
router = APIRouter()
_pending = {}
_client_id = None
_tokens = {}
_lock = asyncio.Lock()
_auth_file = Path.home() / "Library" / "Application Support" / "Adele Music" / "suno-oauth.json"


def restore_connection():
    global _client_id
    if _client_id or not _auth_file.is_file():
        return
    data = json.loads(_auth_file.read_text())
    _client_id = data["client_id"]
    _tokens.update(data["tokens"])


def save_connection():
    _auth_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=_auth_file.parent, delete=False) as output:
        temp = Path(output.name)
        try:
            json.dump({"client_id": _client_id, "tokens": _tokens}, output)
            output.flush()
            os.replace(temp, _auth_file)
        finally:
            temp.unlink(missing_ok=True)


@router.get("/api/suno/status")
async def connection_status():
    try:
        await access_token()
    except HTTPException as error:
        if error.status_code != 401:
            raise
        return {"authorized": False}
    return {"authorized": True}


def check_origin(request):
    if request.headers.get("origin") != LOCAL or request.headers.get("host") != "127.0.0.1:8765":
        raise HTTPException(403, "请从本地歌曲创作页面操作。")


@router.post("/api/suno/connect")
async def connect(request: Request):
    check_origin(request)
    global _client_id
    async with _lock, httpx.AsyncClient(timeout=15) as client:
        restore_connection()
        if not _client_id:
            response = await client.post(ISSUER + "/register/", json={
                "client_name": "本地歌曲创作工作台",
                "redirect_uris": [CALLBACK],
                "token_endpoint_auth_method": "none",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "scope": SCOPES,
            })
            if response.is_error:
                raise HTTPException(502, f"Suno 拒绝注册本地客户端（HTTP {response.status_code}）。")
            _client_id = response.json()["client_id"]

        now = time.monotonic()
        for key in list(_pending):
            if _pending[key][1] < now:
                del _pending[key]
        state = secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        _pending[state] = (verifier, now + 600)
        params = urlencode(dict(client_id=_client_id, redirect_uri=CALLBACK, response_type="code",
                                scope=SCOPES, state=state, code_challenge=challenge,
                                code_challenge_method="S256", resource=MCP_URL))
        return {"url": ISSUER + "/authorize/?" + params}


async def exchange(client, fields):
    response = await client.post(ISSUER + "/token/", data={"client_id": _client_id, **fields})
    if response.is_error:
        raise HTTPException(401, "Suno 授权无效，请重新连接。")
    tokens = response.json()
    if "refresh_token" not in tokens and _tokens.get("refresh_token"):
        tokens["refresh_token"] = _tokens["refresh_token"]
    _tokens.clear()
    _tokens.update(tokens, expires_at=time.time() + int(tokens.get("expires_in", 3600)),
                   requested_scope=SCOPES)
    save_connection()


@router.get("/api/suno/callback")
async def callback(state: str = "", code: str = ""):
    proof = _pending.pop(state, None)
    if not code or not proof or proof[1] < time.monotonic():
        raise HTTPException(400, "授权未完成或已过期，请返回歌曲创作页面重试。")
    async with _lock, httpx.AsyncClient(timeout=15) as client:
        await exchange(client, dict(grant_type="authorization_code", code=code,
                                    code_verifier=proof[0], redirect_uri=CALLBACK, resource=MCP_URL))
    return RedirectResponse("/api/suno/connected", headers={"Referrer-Policy": "no-referrer"})


@router.get("/api/suno/connected")
async def connected():
    from fastapi.responses import HTMLResponse
    return HTMLResponse('<meta charset="utf-8"><title>Suno 已授权</title>'
                        '<p>已授权 Suno，可以返回歌曲创作页面。</p>')


async def access_token():
    async with _lock:
        restore_connection()
        granted = _tokens.get("scope") or _tokens.get("requested_scope", "")
        if not set(SCOPES.split()).issubset(granted.split()):
            raise HTTPException(401, "请连接 Suno 并授权创作与播放所需权限。")
        if _tokens.get("expires_at", 0) <= time.time() + 30:
            if not _tokens.get("refresh_token"):
                raise HTTPException(401, "请先连接 Suno。")
            async with httpx.AsyncClient(timeout=15) as client:
                await exchange(client, dict(grant_type="refresh_token", refresh_token=_tokens["refresh_token"]))
        return _tokens["access_token"]


class SunoSession:
    def __init__(self, client, token):
        self.client = client
        self.headers = {"Authorization": "Bearer " + token,
                        "Accept": "application/json, text/event-stream"}
        self.request_id = 0

    async def send(self, method, params=None):
        message = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        if not method.startswith("notifications/"):
            self.request_id += 1
            message["id"] = self.request_id
        async with self.client.stream("POST", MCP_URL, json=message, headers=self.headers) as response:
            if response.status_code == 401:
                raise HTTPException(401, "Suno 授权无效，请重新连接。")
            response.raise_for_status()
            if response.headers.get("mcp-session-id"):
                self.headers["Mcp-Session-Id"] = response.headers["mcp-session-id"]
            if response.status_code == 202 or "id" not in message:
                return
            if "text/event-stream" in response.headers.get("content-type", ""):
                data = []
                async for line in response.aiter_lines():
                    if line.startswith("data:"):
                        data.append(line[5:].lstrip())
                    elif not line and data:
                        result = json.loads("\n".join(data))
                        if result.get("id") == message["id"]:
                            break
                        data.clear()
                else:
                    raise RuntimeError("Suno 没有返回 MCP 结果。")
            else:
                result = json.loads(await response.aread())
            if "error" in result:
                raise RuntimeError(f"Suno MCP 调用失败（{result['error'].get('code')}）。")
            return result["result"]

    async def initialize(self):
        result = await self.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "music-gen", "version": "1"}})
        self.headers["MCP-Protocol-Version"] = result["protocolVersion"]
        await self.send("notifications/initialized")

    async def call(self, name, arguments):
        result = await self.send("tools/call", {"name": name, "arguments": arguments})
        if result.get("isError"):
            message = next((item.get("text") for item in result.get("content", [])
                            if item.get("type") == "text"), None)
            raise RuntimeError((message or "Suno 拒绝了请求。")[:350])
        if result.get("structuredContent") is not None:
            return result["structuredContent"]
        for item in result.get("content", []):
            if item.get("type") == "text":
                try:
                    return json.loads(item["text"])
                except ValueError:
                    continue
        raise RuntimeError("Suno 未返回可读数据。")

    async def tools(self):
        tools = []
        params = {}
        while True:
            result = await self.send("tools/list", params)
            tools.extend(result["tools"])
            if not result.get("nextCursor"):
                return tools
            params = {"cursor": result["nextCursor"]}


@router.get("/api/suno/tools")
async def list_tools():
    token = await access_token()
    async with httpx.AsyncClient(timeout=30) as client:
        session = SunoSession(client, token)
        await session.initialize()
        return await session.tools()
