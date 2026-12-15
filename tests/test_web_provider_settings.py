import socket
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest

pytest.importorskip("cryptography.fernet")
pytest.importorskip("sqlalchemy")
from cryptography.fernet import Fernet
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import select, text

from server.web import provider_client as provider
from server.web import provider_settings as settings_api
from server.web.app import create_app
from server.web.config import DatabaseSettings
from server.web.http import WebError
from server.web.models import AskTurn, Conversation, IdempotencyRecord, Message, ModelConfigRevision, Problem, ProblemRevision, User
from test_web_postgres import ORIGIN, PREFIX, _login, _write, web_db


def test_personal_egress_policy_applies_before_discovery_verification_and_frozen_worker(monkeypatch):
    monkeypatch.setenv("GET_DATA_WEB_PERSONAL_PROVIDER_ALLOWED_HOSTS", '["MODELS.example."]')
    settings = DatabaseSettings(database_url="postgresql+psycopg://fixture")
    assert settings.personal_provider_allowed_hosts == {"models.example"}
    provider.check_personal_endpoint(settings, "https://models.example.:8443/api")
    owner = uuid4()
    blocked = "https://sub.models.example/v1"
    revision = SimpleNamespace(owner_id=owner, provider=provider.PERSONAL_PROVIDER, base_url=blocked)
    actor = SimpleNamespace(id=owner)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))
    monkeypatch.setattr(settings_api, "_fetch_models", lambda *_: pytest.fail("unexpected discovery"))
    monkeypatch.setattr(provider, "open_key", lambda *_: pytest.fail("unexpected credential access"))
    monkeypatch.setattr(provider, "provider_http", lambda *_: pytest.fail("unexpected HTTP client"))
    requests = [
        lambda: settings_api.list_provider_models(settings_api.ProviderInput(base_url=blocked), actor, None, request),
        lambda: settings_api.save_provider(settings_api.SaveProvider(base_url=blocked, model="test"), actor, None, request, "key"),
        lambda: provider.check_personal_endpoint(settings, "https://models.example.other/v1"),
    ]
    for call in requests:
        with pytest.raises(WebError) as error:
            call()
        assert error.value.status == 403 and error.value.code == "PROVIDER_HOST_NOT_ALLOWED"
    with pytest.raises(WebError) as error:
        with provider.revision_client(lambda: nullcontext(SimpleNamespace(get=lambda *args: revision)), 1, owner, settings):
            pytest.fail("previously saved endpoint was allowed")
    assert error.value.code == "PROVIDER_HOST_NOT_ALLOWED"


def test_egress_policy_defaults_and_invalid_configuration(monkeypatch):
    monkeypatch.delenv("GET_DATA_WEB_PERSONAL_PROVIDER_ALLOWED_HOSTS", raising=False)
    url = "postgresql+psycopg://fixture"
    provider.check_personal_endpoint(DatabaseSettings(database_url=url), "https://any.example/v1")
    empty = DatabaseSettings(database_url=url, personal_provider_allowed_hosts=[])
    with pytest.raises(WebError):
        provider.check_personal_endpoint(empty, "https://any.example/v1")
    for invalid in ("*.example", "models.example:443", "https://models.example", "x@y.example", "a..b", ""):
        with pytest.raises(ValidationError):
            DatabaseSettings(database_url=url, personal_provider_allowed_hosts=[invalid])


def test_migration_counts_only_confirmed_historical_ask_dispatches(web_db):
    _, sessions = web_db
    migration = Config(str(Path(__file__).resolve().parents[1] / "alembic-web.ini"))
    command.downgrade(migration, "0004_ask_turns")
    with sessions.begin() as db:
        owner = db.scalar(select(User.id).where(User.username == "alice"))
        config = db.scalar(select(ModelConfigRevision.id))
        problem = Problem(owner_id=owner, title="测试", current_revision=1)
        db.add(problem)
        db.flush()
        conversation = Conversation(owner_id=owner, title="测试", problem_id=problem.id)
        db.add_all([conversation, ProblemRevision(problem_id=problem.id, number=1, materials={}, digest="0" * 64)])
        db.flush()
        db.add_all([Message(conversation_id=conversation.id, seq=n, role=role, blocks=[]) for n, role in
                    ((1, "user"), (2, "assistant"), (3, "user"))])
        db.flush()
        db.execute(text("""INSERT INTO ask_turns
            (id, owner_id, problem_id, input_revision, conversation_id, config_revision, user_seq, assistant_seq, status)
            VALUES (:done, :owner, :problem, 1, :conversation, :config, 1, 2, 'completed'),
                   (:failed, :owner, :problem, 1, :conversation, :config, 3, NULL, 'failed')"""),
                   {"done": uuid4(), "failed": uuid4(), "owner": owner, "problem": problem.id,
                    "conversation": conversation.id, "config": config})
    command.upgrade(migration, "head")
    with sessions() as db:
        done, failed = db.scalars(select(AskTurn).order_by(AskTurn.user_seq)).all()
        assert done.dispatched_at == done.created_at and done.total_tokens is None
        assert failed.dispatched_at is None
        indexes = db.scalars(text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")).all()
        assert {"ix_ask_usage_owner", "ix_planning_usage_owner"} <= set(indexes)


def test_target_uses_a_checked_address_and_original_tls_hostname(monkeypatch):
    base = "https://models.example:8443/v1"
    seen = []
    lookups = []

    def public_dns(host, port, **kwargs):
        lookups.append((host, port))
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def network(request):
        seen.append(request)
        return httpx.Response(200)

    monkeypatch.setattr(socket, "getaddrinfo", public_dns)
    with provider.ProviderTransport(base, "scoped-key") as transport:
        monkeypatch.setattr(transport._network, "handle_request", network)
        transport.handle_request(httpx.Request("POST", base + "/chat/completions", content=b"{}",
                                 headers={"Authorization": "Bearer other", "OpenAI-Organization": "foreign",
                                          "X-Custom-Env-Header": "private"}))
        assert len(seen) == 1 and lookups == [("models.example", 8443)]
        request = seen[0]
        assert request.url.host == "93.184.216.34" and request.url.port == 8443
        assert request.extensions["sni_hostname"] == "models.example" and request.headers["host"] == "models.example:8443"
        assert request.headers["authorization"] == "Bearer scoped-key"
        assert "OpenAI-Organization" not in request.headers and "X-Custom-Env-Header" not in request.headers
        for target in ("https://other.example:8443/v1/models", "https://models.example:8443/other/models"):
            with pytest.raises(WebError):
                transport.handle_request(httpx.Request("GET", target))
        assert len(seen) == 1


def test_socket_connection_receives_the_validated_numeric_address(monkeypatch):
    dials = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", ("93.184.216.34", 443))])

    def dial(address, timeout=None, source_address=None):
        dials.append(address)
        raise OSError("test stops before network I/O")

    monkeypatch.setattr(socket, "create_connection", dial)
    with provider.provider_http("https://models.example/api", "fixture") as client, pytest.raises(httpx.ConnectError):
        client.get("https://models.example/api/models")
    assert dials == [("93.184.216.34", 443)]


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "169.254.0.1", "100.64.0.1", "168.63.129.16", "::1",
                                     "ff02::1", "64:ff9b::1", "::ffff:127.0.0.1", "2002:7f00:1::"])
def test_mixed_public_and_nonpublic_dns_set_is_rejected(monkeypatch, address):
    answers = [(0, 0, 0, "", (ip, 443)) for ip in ("93.184.216.34", address)]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: answers)
    with pytest.raises(WebError):
        provider.public_address("models.example", 443)


@pytest.mark.parametrize("url", ["http://public.example/v1", "https://name:password@public.example",
                                 "https://public.example/v1?q=private", "https://public.example/#fragment",
                                 "https://public.example:0/v1", "https://public.example/api/../v1"])
def test_base_url_requires_unambiguous_https(url):
    with pytest.raises(WebError):
        provider.canonical_base_url(url)
    assert provider.canonical_base_url("https://Models.Example:443/v1/") == "https://models.example/v1"


def test_encryption_binds_account_and_exact_base():
    settings = SimpleNamespace(credential_key=SecretStr(Fernet.generate_key().decode()))
    url = "https://models.example/v1"
    owner = uuid4()
    sealed = provider.seal_key(settings, owner, url, "private-key")
    assert "private-key" not in sealed
    for account, endpoint in ((uuid4(), url), (owner, url + "/other"), (owner, url)):
        revision = SimpleNamespace(owner_id=account, base_url=endpoint, encrypted_api_key=sealed)
        if (account, endpoint) == (owner, url):
            assert provider.open_key(settings, revision, account, endpoint) == "private-key"
        else:
            with pytest.raises(WebError):
                provider.open_key(settings, revision, account, endpoint)


@pytest.mark.parametrize("status", [200, 301, 401])
def test_model_discovery_exposes_only_model_identifiers(monkeypatch, status):
    sent = []
    secret = "fixture-secret"

    def response(request):
        sent.append(request.url)
        return httpx.Response(status, headers={"Location": "https://other.example"}, stream=httpx.ByteStream(
            b'{"data":[{"id":"vendor/chat"},{"id":"fixture-secret"},{"id":"bad model"},{"id":"vendor/chat"}]}'))

    monkeypatch.setattr(settings_api, "provider_http", lambda *args: httpx.Client(transport=httpx.MockTransport(response)))
    if status == 200:
        assert settings_api._fetch_models("https://models.example/v1", secret).models == ["vendor/chat"]
    else:
        with pytest.raises(WebError) as error:
            settings_api._fetch_models("https://models.example/v1", secret)
        assert secret not in error.value.message
    assert len(sent) == 1 and sent[0].path == "/v1/models"


def test_owner_scoped_api_idempotency_and_frozen_revision(web_db, monkeypatch):
    settings, sessions = web_db
    settings.credential_key = SecretStr(Fernet.generate_key().decode())
    calls = []

    def discover(url, secret):
        calls.append((url, secret))
        return settings_api.Models(models=["vendor/chat", "vendor/small"])

    monkeypatch.setattr(settings_api, "_fetch_models", discover)
    url = "https://models.example/v1"
    path = "/me/model-config"
    body = {"base_url": url, "model": "vendor/chat", "api_key": "first-private"}
    with TestClient(create_app(settings), base_url=ORIGIN) as alice, TestClient(create_app(settings), base_url=ORIGIN) as bob:
        actor, _ = _login(alice)
        other, _ = _login(bob, "admin")
        assert alice.get(PREFIX + path).json() is None
        saved = _write(alice, actor["csrf_token"], path, body, key="save1")
        assert saved.status_code == 200, saved.text
        info = saved.json()
        assert info == {"id": info["id"], "base_url": url, "model": "vendor/chat"}
        assert _write(alice, actor["csrf_token"], path, body, key="save1").json() == info
        assert _write(alice, actor["csrf_token"], path, {**body, "api_key": "changed"}, key="save1").status_code == 409
        assert len(calls) == 1 and bob.get(PREFIX + path).json() is None
        assert _write(bob, other["csrf_token"], path + "/models", {"base_url": url}).status_code == 422
        assert _write(alice, actor["csrf_token"], path + "/models", {"base_url": url + "/other"}).status_code == 422
        assert len(calls) == 1
        assert _write(alice, actor["csrf_token"], path + "/models", {"base_url": url}).json()["models"] == ["vendor/chat", "vendor/small"]
        rotated = _write(alice, actor["csrf_token"], path, {**body, "model": "vendor/small", "api_key": "new-private"})
        assert rotated.status_code == 200 and rotated.json()["id"] != info["id"]
        assert alice.get(PREFIX + path).json() == rotated.json()
    with sessions() as db:
        old = db.get(ModelConfigRevision, info["id"])
        assert provider.open_key(settings, old, UUID(actor["id"]), url) == "first-private"
        assert "private" not in old.encrypted_api_key
        assert all("private" not in repr(row.response) for row in db.scalars(select(IdempotencyRecord)))
    with pytest.raises(WebError), provider.revision_client(sessions, info["id"], UUID(other["id"]), settings):
        pass
