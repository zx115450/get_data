from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from utils.runtime_paths import user_root


def normalize_egress_host(host: str) -> str:
    """Canonical ASCII DNS name (including punycode), or a literal IP without a zone."""
    value = host.lower().removesuffix(".")
    if "%" not in value:
        try:
            return str(ipaddress.ip_address(value))
        except ValueError:
            pass
    if len(value) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in value.split(".")
    ):
        raise ValueError("expected an exact ASCII hostname or IP address")
    return value


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GET_DATA_WEB_", hide_input_in_errors=True)

    database_url: SecretStr
    rabbitmq_url: SecretStr | None = Field(default=None, repr=False)
    # poll: Postgres SKIP LOCKED only (compat). outbox: RabbitMQ wake-up for generation (phase 1).
    task_dispatch: Literal["poll", "outbox"] = "poll"
    # off: stage + packs-on-list only. read_only/full: multi-step read Loop (never auto write/enqueue).
    ask_tool_loop: Literal["off", "read_only", "full"] = "read_only"
    credential_key: SecretStr | None = None
    personal_provider_allowed_hosts: frozenset[str] | None = None
    redis_url: SecretStr | None = Field(default=None, repr=False)
    redis_ttl_seconds: int = Field(default=300, ge=1, le=3600)
    minio_endpoint: str | None = None
    minio_bucket: str | None = None
    minio_access_key: SecretStr | None = Field(default=None, repr=False)
    minio_secret_key: SecretStr | None = Field(default=None, repr=False)
    minio_secure: bool = True
    generation_dir: Path | None = None

    @field_validator("rabbitmq_url")
    @classmethod
    def check_broker_url(cls, value):
        if value is None:
            return None
        url = urlsplit(value.get_secret_value())
        if (url.scheme not in {"amqp", "amqps"} or not url.hostname or url.port == 0
                or url.query or url.fragment or "/" in url.path[1:]):
            raise ValueError("rabbitmq_url must be an AMQP URL with one encoded vhost")
        return value

    @field_validator("redis_url")
    @classmethod
    def check_cache_url(cls, value):
        if value is None or not value.get_secret_value().strip():
            return None
        url = urlsplit(value.get_secret_value())
        if (url.scheme not in {"redis", "rediss"} or not url.hostname or url.port == 0
                or url.query or url.fragment or not re.fullmatch(r"/?(?:[0-9]+)?", url.path)):
            raise ValueError("redis_url must be redis[s]://[credentials@]host[:port][/db]")
        return value

    @field_validator("personal_provider_allowed_hosts")
    @classmethod
    def normalize_allowed_hosts(cls, values):
        if values is None:
            return None
        return frozenset(normalize_egress_host(host) for host in values)

    @model_validator(mode="after")
    def check_object_store(self) -> DatabaseSettings:
        fields = (self.minio_endpoint, self.minio_bucket, self.minio_access_key, self.minio_secret_key)
        if all(field is None for field in fields):
            return self
        if not all(fields) or not all(key.get_secret_value().strip() for key in fields[2:]):
            raise ValueError("MinIO requires an endpoint, bucket, access key and secret key")
        endpoint = self.minio_endpoint
        if any(char in "/\\@?#%" or char.isspace() for char in endpoint) or endpoint.endswith(":"):
            raise ValueError("MinIO endpoint must be host[:port]")
        addr = urlsplit("//" + endpoint)
        if not addr.hostname or addr.port == 0:
            raise ValueError("MinIO endpoint must be host[:port]")
        normalize_egress_host(addr.hostname)
        bucket = self.minio_bucket
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket) or ".." in bucket:
            raise ValueError("invalid MinIO bucket name")
        return self

    @model_validator(mode="after")
    def check_database(self) -> DatabaseSettings:
        try:
            url = make_url(self.database_url.get_secret_value())
        except (ValueError, ArgumentError):
            raise ValueError("database_url must be a postgresql+psycopg URL") from None
        if url.drivername != "postgresql+psycopg":
            raise ValueError("database_url must use postgresql+psycopg")
        return self

    @model_validator(mode="after")
    def check_generation_dir(self) -> DatabaseSettings:
        path = self.generation_dir
        if path is None:
            object.__setattr__(self, "generation_dir", user_root() / "generation")
            return self
        if not path.is_absolute():
            raise ValueError("generation_dir must be an absolute path")
        return self


def _allows_insecure_http(hostname: str) -> bool:
    """Loopback or RFC1918/private IPs may use HTTP without Secure cookies (intranet)."""
    if hostname in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return bool(ip.is_loopback or ip.is_private)


class WebSettings(DatabaseSettings):
    origin: str
    secure_cookie: bool = True

    @model_validator(mode="after")
    def check_origin(self) -> WebSettings:
        origin = urlsplit(self.origin)
        if (origin.scheme not in {"http", "https"} or not origin.hostname
                or origin.username is not None or origin.path or origin.query or origin.fragment
                or self.origin != f"{origin.scheme}://{origin.netloc}"):
            raise ValueError("origin must be the browser origin, with no path or trailing slash")
        if self.secure_cookie and origin.scheme != "https":
            raise ValueError("secure cookies require an HTTPS origin")
        if not self.secure_cookie and (origin.scheme != "http" or not _allows_insecure_http(origin.hostname)):
            raise ValueError(
                "insecure cookies are only allowed for loopback or private-IP HTTP (intranet)"
            )
        return self
