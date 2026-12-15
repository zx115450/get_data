from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.web.schemas import AnalysisPolicy, Materials, NewMessage, NewRevision, NewRun
from server.web.security import content_digest, csrf_matches, csrf_token, new_token, token_digest, valid_token


def test_tokens_are_unpredictable_and_bound_to_session():
    token, other = new_token(), new_token()
    assert token != other
    assert valid_token(token)
    assert not valid_token(token + "\n")
    assert not valid_token(None)
    assert token_digest(token) != token
    assert token_digest(token) != csrf_token(token)
    assert csrf_matches(token, csrf_token(token))
    assert not csrf_matches(other, csrf_token(token))
    assert not csrf_matches(token, "界" * 64)
    assert not csrf_matches(token, None)


def test_snapshot_fingerprint_is_order_independent_but_not_semantic_blind():
    original = {"statement": "题面", "target": 20}
    assert content_digest(original) == content_digest({"target": 20, "statement": "题面"})
    assert content_digest(original) != content_digest({**original, "target": 10})


def test_materials_preserve_source_bytes_as_text_and_reject_invalid_limits():
    request = {"statement": "题面\r\n", "standard_source": "  print(1)\n\n", "language": "python"}
    materials = Materials.model_validate(request)
    assert materials.standard_source == request["standard_source"]
    assert materials.statement == request["statement"]
    for change in ({"language": "sh"}, {"time_limit_ms": 60_001}, {"memory_limit_mb": True},
                   {"time_limit_ms": "1"}, {"standard_source": " "}, {"statement": "x\x00"},
                   {"statement": "\ud800"}, {"statement": "x" * 80_001}):
        with pytest.raises(ValidationError):
            Materials.model_validate({**request, **change})
    with pytest.raises(ValidationError):
        NewRevision(expected_version=True, materials=materials)


def test_client_can_only_supply_plain_message_intent_and_explicit_analysis_authorization():
    with pytest.raises(ValidationError):
        NewMessage(text="继续", role="assistant")
    with pytest.raises(ValidationError):
        NewMessage(text="\n  ")
    with pytest.raises(ValidationError):
        NewRun(input_revision=1, config_revision=1, goal="造数据", acknowledge_analysis=1)
    with pytest.raises(ValidationError):
        AnalysisPolicy(provider="test", model="fake", max_calls=6, max_output_tokens=1)
    with pytest.raises(ValidationError):
        AnalysisPolicy(provider="   ", model="fake", max_calls=1, max_output_tokens=1)
