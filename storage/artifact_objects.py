"""Private content-addressed artifact bytes. Ownership is checked by the DB caller."""
from __future__ import annotations

import hashlib
import io
import os
import re
import threading
import time
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server.web.config import DatabaseSettings


MAX_ARTIFACT_BYTES = 4 * 1024 * 1024
_READ_TIMEOUT = 10
_TRANSFER_DEADLINE = 25
_KEY_PART = re.compile(r"[A-Za-z0-9_~-][A-Za-z0-9._~-]*")
_DIGEST = re.compile(r"[0-9a-f]{64}")
_factory_lock = threading.Lock()


class ArtifactStoreError(RuntimeError):
    """The configured storage service could not complete the operation."""


class ArtifactMissing(ArtifactStoreError):
    """The authorized object key does not exist."""


class ArtifactIntegrityError(ArtifactStoreError):
    """Object bytes or trusted metadata violate the size/digest contract."""


def _validate(key: str, size: int, digest: str) -> None:
    if type(size) is not int or not 0 <= size <= MAX_ARTIFACT_BYTES or not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ArtifactIntegrityError("Invalid artifact size or digest")
    if not isinstance(key, str) or not key or len(key) > 1024:
        raise ArtifactIntegrityError("Invalid artifact key")
    parts = key.split("/")
    names = [part for part in parts[:-1] if _DIGEST.fullmatch(part)]
    final_stem = parts[-1].split(".", 1)[0]
    if _DIGEST.fullmatch(final_stem):
        names.append(final_stem)
    if not all(_KEY_PART.fullmatch(part) for part in parts) or names != [digest]:
        raise ArtifactIntegrityError("Expected a content-addressed artifact key")


class MinioArtifacts:
    def __init__(self, client, bucket: str):
        self._client = client
        self._bucket = bucket

    def get(self, key: str, *, size: int, sha256: str) -> bytes:
        _validate(key, size, sha256)
        deadline = time.monotonic() + _TRANSFER_DEADLINE
        try:
            response = self._client.get_object(self._bucket, key)
        except Exception as exc:
            if getattr(exc, "code", None) in ("NoSuchKey", "NoSuchObject"):
                raise ArtifactMissing("Artifact not found") from None
            raise ArtifactStoreError("Artifact download unavailable") from None
        try:
            try:
                length = response.headers.get("Content-Length")
                if length is not None and str(length) != str(size):
                    raise ArtifactIntegrityError("Artifact size mismatch")
                data = bytearray()
                while len(data) <= size:
                    if time.monotonic() >= deadline:
                        raise ArtifactStoreError("Artifact download timed out")
                    chunk = response.read1(min(65536, size + 1 - len(data)), decode_content=False)
                    if not chunk:
                        break
                    data.extend(chunk)
                if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
                    raise ArtifactIntegrityError("Artifact bytes do not match metadata")
                return bytes(data)
            finally:
                try:
                    response.close()
                finally:
                    response.release_conn()
        except ArtifactStoreError:
            raise
        except Exception:
            raise ArtifactStoreError("Artifact download unavailable") from None

    def put(self, key: str, payload: bytes, *, size: int, sha256: str,
            content_type: str = "application/octet-stream") -> None:
        _validate(key, size, sha256)
        if not isinstance(payload, bytes) or len(payload) != size or hashlib.sha256(payload).hexdigest() != sha256:
            raise ArtifactIntegrityError("Artifact bytes do not match metadata")
        try:
            self.get(key, size=size, sha256=sha256)
        except ArtifactMissing:
            pass
        else:
            return  # Already published and independently verified. A corrupt object is never repaired here.
        try:
            self._client.put_object(self._bucket, key, io.BytesIO(payload), size, content_type=content_type)
        except Exception:
            raise ArtifactStoreError("Artifact upload unavailable") from None


@lru_cache(maxsize=4)
def _store_for_process(pid, endpoint, bucket, access_key, secret_key, secure):
    try:
        from minio import Minio
        from urllib3 import PoolManager, Retry, Timeout
    except ImportError:
        raise ArtifactStoreError("Install the minio project extra for object storage") from None
    try:
        # Retry only a failed connection. Never follow redirects or replay a partially sent upload.
        http = PoolManager(timeout=Timeout(connect=3, read=_READ_TIMEOUT, total=15), cert_reqs="CERT_REQUIRED",
                           retries=Retry(total=1, connect=1, read=0, status=0, other=0, redirect=0))
        return MinioArtifacts(Minio(endpoint, access_key=access_key, secret_key=secret_key, secure=secure,
                                   http_client=http), bucket)
    except Exception:
        raise ArtifactStoreError("Artifact client configuration unavailable") from None


def object_store(settings: DatabaseSettings) -> MinioArtifacts | None:
    if settings.minio_endpoint is None:
        return None
    with _factory_lock:
        return _store_for_process(os.getpid(), settings.minio_endpoint, settings.minio_bucket,
                                  settings.minio_access_key.get_secret_value(), settings.minio_secret_key.get_secret_value(),
                                  settings.minio_secure)
