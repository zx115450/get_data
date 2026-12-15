"""Short-lived read-through cache for authorized, versioned text. PostgreSQL owns membership."""
from __future__ import annotations

import logging
from collections.abc import Callable
from hashlib import sha256
from time import monotonic
from typing import TypeVar

from .config import DatabaseSettings

T = TypeVar("T")
MAX_TEXT_BYTES = 128 * 1024
PREFIX = "get-data:context:v1:"
log = logging.getLogger(__name__)


class ContextCache:
    def __init__(self, client, ttl: int):
        self.client = client
        self.ttl = ttl
        self._retry_after = 0.0

    @property
    def available(self) -> bool:
        return monotonic() >= self._retry_after

    def _offline(self):
        # Avoid charging every interactive request a socket timeout during an outage.
        if self.available:
            log.warning("Redis context cache unavailable. Reading from PostgreSQL.")
        self._retry_after = monotonic() + 5

    def read_texts(self, keys: dict[T, str], load: Callable[[list[T]], dict[T, str]]) -> dict[T, str]:
        """Callers select current IDs/versions in PostgreSQL before asking for their bodies."""
        from redis.exceptions import RedisError

        if not keys or not self.available:
            return load(list(keys)) if keys else {}
        keys = {item: PREFIX + key for item, key in keys.items()}
        try:
            blobs = self.client.mget(list(keys.values()))
        except (RedisError, OSError):
            self._offline()
            return load(list(keys))

        found = {}
        for (item, key), blob in zip(keys.items(), blobs):
            if blob is None or not 32 <= len(blob) <= 32 + MAX_TEXT_BYTES:
                continue
            body = blob[32:]
            # Bind each value to its key; a damaged or misplaced value is a cache miss.
            if blob[:32] == sha256(key.encode() + b"\0" + body).digest():
                try:
                    found[item] = body.decode("utf-8")
                except UnicodeDecodeError:
                    pass
        missing = [item for item in keys if item not in found]
        if missing:
            loaded = load(missing)
            found.update(loaded)
            try:
                with self.client.pipeline(transaction=False) as pipe:
                    for item, text in loaded.items():
                        if not isinstance(text, str):
                            continue
                        body = text.encode("utf-8")
                        if len(body) <= MAX_TEXT_BYTES:
                            key = keys[item]
                            tag = sha256(key.encode() + b"\0" + body).digest()
                            pipe.set(key, tag + body, ex=self.ttl)
                    pipe.execute()
            except (RedisError, OSError):
                self._offline()
        return found

    def discard(self, key: str):
        from redis.exceptions import RedisError

        try:
            self.client.delete(PREFIX + key)
        except (RedisError, OSError):
            self._offline()


def open_cache(settings: DatabaseSettings) -> ContextCache | None:
    if settings.redis_url is None:
        return None
    from redis import Redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    client = Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=False,
                            socket_connect_timeout=0.2, socket_timeout=0.2, max_connections=32,
                            retry=Retry(NoBackoff(), 0))
    return ContextCache(client, settings.redis_ttl_seconds)
