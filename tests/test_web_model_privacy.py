import json
from dataclasses import replace

from server.web.ask_prompt import build_ask_input
from utils.redaction import redact_sensitive_text as model_text
from server.web.workflow.planning import model_input
from test_web_planning import _work


def test_sensitive_fields_masked_in_all_model_bound_text_without_changing_contest_numbers():
    contact = "邮箱 author@example.test，手机：13812345678。"
    key = "sk-" + "x" * 24
    personal = "Bearer " + "X" * 24
    private = "-----BEGIN PRIVATE KEY-----\nfixture\n-----END PRIVATE KEY-----"
    policy = "n ≤ 13812345678"
    history = [{"role": "user", "content": key}, {"role": "assistant", "content": private}]
    _, payload = build_ask_input({"statement": contact + policy, "input_description": personal, "output_description": key},
                                 history, contact, workspace_context=contact)
    work = _work()
    source = replace(work.source, statement=contact + policy, goal=private, output_description=key, input_description=personal)
    planning = model_input(replace(work, source=source, answers={**work.answers, "note": contact}))
    for data in (payload, planning):
        for secret in ("author@example.test", "手机：13812345678", key, personal, "fixture"):
            assert secret not in data
        assert policy in data and "[凭证已隐藏]" in data and "[私钥已隐藏]" in data
        assert "[邮箱已隐藏]" in data and "[电话已隐藏]" in data
    assert json.loads(payload)["workspace_context"] == model_text(contact) == json.loads(planning)["approved_requirements"]["note"]
    assert source.goal == private and model_text("gds_" + "a" * 43) == "[凭证已隐藏]"
