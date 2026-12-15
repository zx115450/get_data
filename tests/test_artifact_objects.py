import hashlib
import io
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from storage.artifact_objects import (
    MAX_ARTIFACT_BYTES, ArtifactIntegrityError, ArtifactMissing, ArtifactStoreError, MinioArtifacts, object_store,
)


DATA = b"\x00private artifact bytes\xfe"
DIGEST = hashlib.sha256(DATA).hexdigest()
KEY = f"owners/fixture/runs/test/{DIGEST}/generation-kit.zip"
META = {"size": len(DATA), "sha256": DIGEST}


def _settings(**changes):
    pytest.importorskip("sqlalchemy")
    from server.web.config import DatabaseSettings

    return DatabaseSettings(database_url="postgresql+psycopg://fixture", **changes)


def test_unconfigured_path_requires_no_object_client_and_partial_configuration_fails(monkeypatch):
    from pydantic import ValidationError

    for name in ("ENDPOINT", "BUCKET", "ACCESS_KEY", "SECRET_KEY", "SECURE"):
        monkeypatch.delenv("GET_DATA_WEB_MINIO_" + name, raising=False)
    assert object_store(_settings()) is None
    with pytest.raises(ValidationError) as error:
        _settings(minio_access_key="do-not-leak-this-credential")
    assert "do-not-leak" not in str(error.value)
    options = dict(minio_endpoint="storage.example:9000", minio_bucket="private-bucket",
                   minio_access_key="fixture-access", minio_secret_key="fixture-secret")
    for field, value in (("minio_endpoint", "https://storage.example/path"), ("minio_endpoint", "user@storage.example"),
                         ("minio_endpoint", "storage.example:0"), ("minio_bucket", "../bucket")):
        with pytest.raises(ValidationError):
            _settings(**{**options, field: value})
    assert _settings(**options).minio_secure
    assert "fixture-secret" not in repr(_settings(**options))


class Reply:
    def __init__(self, chunks, length=None):
        self.headers = {} if length is None else {"Content-Length": str(length)}
        self.chunks = iter(chunks)
        self.cleanup = []

    def read1(self, count, decode_content):
        assert 0 < count <= 65536 and not decode_content
        value = next(self.chunks, b"")
        if isinstance(value, Exception):
            raise value
        assert len(value) <= count
        return value

    def close(self):
        self.cleanup.append("close")

    def release_conn(self):
        self.cleanup.append("release")


def test_get_verifies_chunked_bytes_and_closes_connection_on_every_path():
    cases = [
        (Reply([DATA[:2], DATA[2:]]), None),
        (Reply([], len(DATA) + 10), ArtifactIntegrityError),
        (Reply([DATA, b"!"]), ArtifactIntegrityError),
        (Reply([b"short"]), ArtifactIntegrityError),
        (Reply([b"x" * len(DATA)], len(DATA)), ArtifactIntegrityError),
        (Reply([OSError("fixture-credential")]), ArtifactStoreError),
    ]
    for response, error in cases:
        client = SimpleNamespace(get_object=lambda *args: response)
        store = MinioArtifacts(client, "bucket")
        if error:
            with pytest.raises(error) as caught:
                store.get(KEY, **META)
            assert "fixture-credential" not in str(caught.value)
        else:
            assert store.get(KEY, **META) == DATA
        assert response.cleanup == ["close", "release"]


def test_caller_cannot_publish_a_different_payload_or_repair_existing_corruption():
    reads = []
    def corrupt(*args):
        reads.append(args)
        return Reply([b"x" * len(DATA)], len(DATA))

    store = MinioArtifacts(SimpleNamespace(get_object=corrupt, put_object=lambda *a, **kw: pytest.fail("overwritten")), "bucket")
    for key, size, digest in [(KEY, -1, DIGEST), (KEY, MAX_ARTIFACT_BYTES + 1, DIGEST), (KEY, True, DIGEST),
                              ("../" + KEY, len(DATA), DIGEST), ("no-hash/object", len(DATA), DIGEST),
                              ("x/" + "0" * 64 + "/" + KEY, len(DATA), DIGEST), (KEY, len(DATA), "0" * 64)]:
        with pytest.raises(ArtifactIntegrityError):
            store.get(key, size=size, sha256=digest)
    with pytest.raises(ArtifactIntegrityError):
        store.put(KEY, b"x" * len(DATA), **META)
    assert reads == []
    with pytest.raises(ArtifactIntegrityError):
        store.put(KEY, DATA, **META)
    assert len(reads) == 1


@pytest.mark.parametrize("code,expected", [("NoSuchKey", ArtifactMissing), ("NoSuchObject", ArtifactMissing),
                                          ("NoSuchBucket", ArtifactStoreError), ("AccessDenied", ArtifactStoreError)])
def test_missing_and_service_failure_are_distinct(code, expected):
    def fail(*args):
        error = RuntimeError("sensitive backend diagnostic")
        error.code = code
        raise error

    store = MinioArtifacts(SimpleNamespace(get_object=fail), "bucket")
    with pytest.raises(expected) as caught:
        store.get(KEY, **META)
    assert type(caught.value) is expected and "sensitive" not in str(caught.value)


def test_minio_sdk_signs_and_reuses_private_objects(monkeypatch):
    pytest.importorskip("minio")
    from urllib3 import HTTPResponse, PoolManager

    settings = _settings(minio_endpoint="fixture.storage.example:9000", minio_bucket="private-bucket",
                         minio_access_key="fixture-access", minio_secret_key="fixture-secret")
    objects = {}
    requests = []

    def http(pool, method, url, *, body, headers, preload_content):
        assert "AWS4-HMAC-SHA256" in headers["Authorization"]
        assert pool.connection_pool_kw["retries"].total == 1 and pool.connection_pool_kw["retries"].read == 0
        assert pool.connection_pool_kw["timeout"].connect_timeout == 3
        path = urlsplit(url).path
        code = 200
        meta = {}
        if "location" in urlsplit(url).query:
            raw = b"<LocationConstraint>us-east-1</LocationConstraint>"
        else:
            requests.append(method)
            if method == "PUT":
                assert headers["Content-Type"] == "application/zip"
                objects[path] = body
                meta["ETag"] = '"fixture"'
                raw = b""
            elif path in objects:
                raw = objects[path]
            else:
                code = 404
                raw = b"<Error><Code>NoSuchKey</Code><Message>missing</Message></Error>"
                meta["Content-Type"] = "application/xml"
        meta["Content-Length"] = str(len(raw))
        return HTTPResponse(status=code, headers=meta, body=io.BytesIO(raw), preload_content=preload_content)

    monkeypatch.setattr(PoolManager, "urlopen", http)
    store = object_store(settings)
    assert object_store(settings) is store
    store.put(KEY, DATA, content_type="application/zip", **META)
    store.put(KEY, DATA, content_type="application/zip", **META)
    assert store.get(KEY, **META) == DATA
    assert requests == ["GET", "PUT", "GET", "GET"]
