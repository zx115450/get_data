"""Scoped provider credentials and HTTPS connections to a validated public address."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
from contextlib import contextmanager
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from cryptography.fernet import Fernet, InvalidToken
from openai import OpenAI

from .config import DatabaseSettings, normalize_egress_host
from .http import WebError
from .models import ModelConfigRevision
from utils.run_trace import model_traceparent
from .workflow.planning import DESTINATION

PERSONAL_PROVIDER = "openai-compatible"
_MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,159}")
_GLOBAL_V6 = ipaddress.IPv6Network("2000::/3")
_SPECIAL_V4 = (ipaddress.IPv4Network("192.0.0.0/24"), ipaddress.IPv4Network("192.88.99.0/24"),
               ipaddress.IPv4Network("168.63.129.16/32"))  # Azure host platform virtual IP.


def valid_model_id(value: object) -> bool:
    return isinstance(value, str) and _MODEL.fullmatch(value) is not None


def invalid_url() -> WebError:
    return WebError(422, "INVALID_PROVIDER_URL", "请使用公开 HTTPS 服务的 API 地址。")


def canonical_base_url(value: str) -> str:
    if not value or len(value) > 512 or any(c.isspace() or ord(c) < 32 for c in value) or any(c in value for c in "\\?#"):
        raise invalid_url()
    try:
        parts = urlsplit(value)
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.port == 0
                or parts.netloc.endswith(":") or "%" in parts.netloc or not re.fullmatch(r"[/A-Za-z0-9._~-]*", parts.path)
                or any(segment in (".", "..") for segment in parts.path.split("/"))):
            raise invalid_url()
        url = httpx.URL(value)
        canonical = str(url).rstrip("/")
        if len(canonical) > 512:
            raise invalid_url()
        return canonical
    except (ValueError, httpx.InvalidURL):
        raise invalid_url() from None


def check_personal_endpoint(settings: DatabaseSettings, base_url: str) -> None:
    allowed = settings.personal_provider_allowed_hosts
    if allowed is None:
        return
    host = httpx.URL(base_url).raw_host.decode("ascii")
    try:
        if normalize_egress_host(host) in allowed:
            return
    except ValueError:
        pass
    raise WebError(403, "PROVIDER_HOST_NOT_ALLOWED", "此模型服务地址不在管理员配置的出口白名单内。")


def _public_address(address) -> bool:
    if not address.is_global or address.is_multicast or address.is_reserved:
        return False
    if address.version == 6:
        return (address in _GLOBAL_V6 and address.sixtofour is None
                and address.teredo is None)
    # Match the conservative classification on supported older Python releases.
    return not any(address in network for network in _SPECIAL_V4)


def public_address(host: str, port: int) -> str:
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        addresses = [ipaddress.ip_address(row[4][0]) for row in records]
    except (OSError, ValueError):
        raise invalid_url() from None
    if not addresses or not all(_public_address(addr) for addr in addresses):
        raise invalid_url()
    return str(addresses[0])


class ProviderTransport(httpx.BaseTransport):
    def __init__(self, base_url: str, api_key: str, task_id: UUID | None = None):
        self.base = httpx.URL(canonical_base_url(base_url))
        self._api_key = api_key
        self._traceparent = model_traceparent(task_id) if task_id is not None else None
        self._network = httpx.HTTPTransport(trust_env=False, retries=0)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        # Limit the credential to this revision's exact origin, base path, and SDK routes.
        base_path = self.base.raw_path.rstrip(b"/")
        routes = {("GET", base_path + b"/models"), ("POST", base_path + b"/responses"),
                  ("POST", base_path + b"/chat/completions")}
        if (request.url.scheme != "https" or request.url.netloc != self.base.netloc
                or (request.method, request.url.raw_path) not in routes):
            raise invalid_url()
        host = self.base.raw_host.decode("ascii")
        address = public_address(host, self.base.port or 443)
        headers = {"Host": self.base.netloc.decode("ascii"), "Authorization": "Bearer " + self._api_key,
                   "Accept": "application/json, text/event-stream", "Accept-Encoding": "identity"}
        if request.method == "POST":
            headers["Content-Type"] = "application/json"
            if self._traceparent:
                headers["traceparent"] = self._traceparent
        # Connect to the checked numeric address. TLS verifies the original hostname.
        pinned = httpx.Request(request.method, request.url.copy_with(host=address), headers=headers,
                               content=request.read(), extensions={"sni_hostname": host,
                               "timeout": request.extensions.get("timeout", {})})
        return self._network.handle_request(pinned)

    def close(self) -> None:
        self._network.close()


def provider_http(base_url: str, api_key: str, task_id: UUID | None = None) -> httpx.Client:
    return httpx.Client(transport=ProviderTransport(base_url, api_key, task_id), timeout=25, trust_env=False,
                        follow_redirects=False)


def credential_cipher(settings: DatabaseSettings) -> Fernet:
    if settings.credential_key is not None:
        try:
            return Fernet(settings.credential_key.get_secret_value())
        except (TypeError, ValueError):
            pass
    raise WebError(503, "CREDENTIAL_STORAGE_UNAVAILABLE", "个人凭证服务尚未配置或密钥不可用。")


def seal_key(settings: DatabaseSettings, owner_id: UUID, base_url: str, api_key: str) -> str:
    payload = json.dumps([str(owner_id), base_url, api_key]).encode()
    return credential_cipher(settings).encrypt(payload).decode("ascii")


def open_key(settings: DatabaseSettings, revision: ModelConfigRevision, owner_id: UUID, base_url: str) -> str:
    if revision.owner_id == owner_id and revision.base_url == base_url and revision.encrypted_api_key:
        try:
            owner, url, key = json.loads(credential_cipher(settings).decrypt(revision.encrypted_api_key.encode("ascii")))
            if owner == str(owner_id) and url == base_url and isinstance(key, str):
                return key
        except (InvalidToken, ValueError, TypeError):
            pass
    raise WebError(409, "CREDENTIAL_UNAVAILABLE", "当前凭证与账号或 API 地址不匹配，请重新输入。")


@contextmanager
def revision_client(sessions, config_revision: int, owner_id: UUID, settings: DatabaseSettings, *, task_id: UUID | None = None):
    with sessions() as db:
        config = db.get(ModelConfigRevision, config_revision)
        if config is None or config.owner_id not in (None, owner_id):
            raise WebError(404, "MODEL_CONFIG_MISSING", "无法读取本次授权的模型配置。")
        if config.owner_id is None and config.provider == "openai":
            base_url = DESTINATION
            api_key = os.environ.get("GET_DATA_WEB_PLANNING_API_KEY", "").strip()
            if not api_key:
                raise WebError(503, "PROVIDER_UNAVAILABLE", "平台模型服务尚未配置。")
        elif config.owner_id == owner_id and config.provider == PERSONAL_PROVIDER:
            base_url = canonical_base_url(config.base_url)
            check_personal_endpoint(settings, base_url)
            api_key = open_key(settings, config, owner_id, base_url)
        else:
            raise WebError(409, "MODEL_CONFIG_UNSUPPORTED", "该配置不支持外部模型请求。")
    with provider_http(base_url, api_key, task_id) as http:
        # Only the transport may put a credential on the wire, after validating the destination.
        with OpenAI(api_key="transport-auth", base_url=base_url, http_client=http, timeout=25, max_retries=0) as client:
            yield client
