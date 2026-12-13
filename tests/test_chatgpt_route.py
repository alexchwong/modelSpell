"""ChatGPT plan route: discovery, request bytes, tools, terminal handling and errors (0.4.2 A12–A20)."""
import json
import threading
import time
import traceback
from copy import deepcopy
from decimal import Decimal

import pytest

from conftest import require_chatgpt_extra
from modelspell import (BackendError, Cancelled, CancelHandle, ConfigError, Endpoint, Message, ResponseFormatError,
                        ToolDefinition, ToolOutput, complete, complete_with_tools, list_models)

TOOLS = [ToolDefinition("read_evidence", "Read one evidence label.", {
    "type": "object", "properties": {"key": {"type": "string"}, "limit": {"type": "integer", "maximum": 2 ** 70}},
    "required": ["key"], "additionalProperties": False})]
HISTORY = [Message("system", "You are terse."), Message("user", "What colour is item 007?")]


def F():
    require_chatgpt_extra()
    import chatgpt_fake
    return chatgpt_fake


@pytest.fixture
def ep(plan_profile):
    return Endpoint(kind="chatgpt_plan", profile=plan_profile)


def inference(fake):
    return [r for r in fake.requests if r["path"].startswith("/v1/")]


def token_of(fake_keyring, profile):
    (record,) = [v for k, v in fake_keyring.records().items() if k.endswith(profile.id)]
    return record["access_token"]


# --- A12: discovery ----------------------------------------------------------------------------------

def test_catalog_parsing_keeps_service_order(chatgpt_fake, ep, fake_keyring, plan_profile):
    chatgpt_fake.catalog = {"models": [
        {"slug": "zeta", "display_name": "Zeta", "visibility": "list"},
        {"slug": "hidden", "display_name": "Hidden", "visibility": "hide"},
        {"slug": "alpha", "display_name": "Alpha", "visibility": "list", "context_window": 1000},
        {"slug": "family/gpt-5.2:fast", "display_name": "GPT Fast", "visibility": "list"},
        {"slug": "zeta", "display_name": "Zeta again", "visibility": "list"},
        {"slug": "", "visibility": "list"}, {"display_name": "no slug"}, "junk", {"slug": "noname", "visibility": "list"}]}
    models = list_models(ep)
    assert [(m.id, m.name) for m in models] == [
        ("zeta", "Zeta"), ("alpha", "Alpha"), ("family/gpt-5.2:fast", "GPT Fast")]
    assert all(m.context_length is None and m.supports_tools is None and m.pricing is None for m in models)
    (request,) = [r for r in chatgpt_fake.requests if r["path"] == "/v1/models"]
    assert request["headers"]["authorization"] == f"Bearer {token_of(fake_keyring, plan_profile)}"
    assert "https://api.openai.com/v1/models" in chatgpt_fake.destinations


@pytest.mark.parametrize("catalog,expected", [({"models": []}, []), ({"models": [{"slug": "x", "visibility": "hide"}]}, [])])
def test_catalog_empty_results(chatgpt_fake, ep, catalog, expected):
    chatgpt_fake.catalog = catalog
    assert list_models(ep) == expected


@pytest.mark.parametrize("catalog", [{"data": []}, {"models": "x"}, [], {"models": [1, "a", {"id": "x"}]},
    {"models": [{"slug": "nameless", "visibility": "list"}]}])
def test_catalog_malformed(chatgpt_fake, ep, catalog):
    chatgpt_fake.catalog = catalog
    with pytest.raises(ResponseFormatError):
        list_models(ep)


# --- A13: request bytes -------------------------------------------------------------------------------

@pytest.mark.parametrize("callbacks", [False, True])
def test_plain_request_body(chatgpt_fake, ep, fake_keyring, plan_profile, callbacks):
    seen = []
    kw = {"on_text": seen.append} if callbacks else {}
    result = complete(ep, "gpt-test", HISTORY, reasoning="medium", **kw)
    assert result.text == "Hello." and result.transport == "responses" and result.cost is None
    assert result.usage.total_tokens == 7 and result.provider is None and result.finish_reason == "stop"
    assert ("".join(seen) == "Hello.") if callbacks else not seen
    (request,) = inference(chatgpt_fake)
    assert request["path"] == "/v1/responses" and chatgpt_fake.destinations[-1] == "https://api.openai.com/v1/responses"
    assert request["headers"]["authorization"] == f"Bearer {token_of(fake_keyring, plan_profile)}"
    assert request["json"] == {"model": "gpt-test", "input": [
        {"role": "developer", "content": "You are terse."}, {"role": "user", "content": "What colour is item 007?"}],
        "store": False, "stream": True, "reasoning": {"effort": "medium"}}
    assert token_of(fake_keyring, plan_profile) not in request["raw"].decode()


def test_string_input_and_assistant_roles(chatgpt_fake, ep):
    complete(ep, "gpt-test", "hi")
    complete(ep, "gpt-test", [Message("user", "a"), Message("assistant", "b"), {"role": "user", "content": "c"}])
    first, second = (r["json"] for r in inference(chatgpt_fake))
    assert first == {"model": "gpt-test", "input": [{"role": "user", "content": "hi"}], "store": False, "stream": True}
    assert [m["role"] for m in second["input"]] == ["user", "assistant", "user"]


def test_redirect_is_not_followed(chatgpt_fake, ep):
    chatgpt_fake.responses = [(302, {}, {"Location": "https://evil.test/v1/responses"})]
    with pytest.raises(BackendError) as info:
        complete(ep, "gpt-test", "hi")
    assert "base_url" not in str(info.value) and "evil.test" not in str(info.value)
    assert len(inference(chatgpt_fake)) == 1


# --- A15, A16: tools ----------------------------------------------------------------------------------

def test_two_turn_tool_round_trip(chatgpt_fake, ep):
    f = F()
    chatgpt_fake.responses = [f.call_events(), f.text_events('{"colour":"blue"}')]
    turn = complete_with_tools(ep, "gpt-test", HISTORY, tools=TOOLS, reasoning="low")
    assert turn.clean and [(c.id, c.name, c.arguments_json) for c in turn.tool_calls] == [
        ("call_1", "read_evidence", '{"key":"007"}')]
    assert turn.result.text == "Checking." and turn.route_identity["kind"] == "chatgpt_plan"
    assert "binding" in turn.route_identity
    for value in turn.route_identity.values():
        assert "user-1" not in str(value) and "oaiapp" not in str(value) and "@" not in str(value)
    follow = complete_with_tools(ep, "gpt-test", [*HISTORY, turn, ToolOutput("call_1", "blue")], tools=TOOLS,
                                 reasoning="low")
    assert follow.clean and follow.tool_calls == () and json.loads(follow.result.text) == {"colour": "blue"}
    first, second = (r for r in inference(chatgpt_fake))
    tools = first["json"]["tools"]
    assert tools == [{"type": "namespace", "name": "modelspell", "description": "Functions provided by the calling application.",
                      "tools": [{"type": "function", "name": "read_evidence", "description": "Read one evidence label.",
                                 "parameters": {"type": "object", "properties": {"key": {"type": "string"}, "limit": {
                                     "type": "integer", "maximum": 2 ** 70}}, "required": ["key"],
                                     "additionalProperties": False},
                                 "strict": False}]}]
    assert '"maximum": 1180591620717411303424' in first["raw"].decode()  # exact digits
    replay = second["json"]["input"][2:]
    assert [i.get("type") for i in replay] == ["reasoning", "message", "function_call", "function_call_output"]
    assert replay[0]["encrypted_content"] == "opaque-reasoning-blob" and replay[1]["phase"] == "commentary"
    assert replay[2]["namespace"] == "modelspell" and replay[2]["call_id"] == "call_1"
    assert replay[3] == {"type": "function_call_output", "call_id": "call_1", "output": "blue"}
    assert second["json"]["store"] is False and second["json"]["stream"] is True
    assert set(second["json"]) == {"model", "input", "store", "stream", "reasoning", "tools"}


def test_decimal_schema_and_optional_fields_preserved(chatgpt_fake, ep):
    tool = ToolDefinition("t", "d", {"type": "object", "properties": {"x": {"type": "number", "minimum": Decimal("0.10")},
                                                                     "opt": {"type": "string"}}})
    complete_with_tools(ep, "gpt-test", "hi", tools=[tool])
    raw = inference(chatgpt_fake)[0]["raw"].decode()
    assert '"minimum": 0.10' in raw and '"required"' not in raw and '"strict": false' in raw


def test_omitted_namespace_accepted_for_offered_name(chatgpt_fake, ep):
    chatgpt_fake.responses = [F().call_events(namespace=None)]
    turn = complete_with_tools(ep, "gpt-test", "hi", tools=TOOLS)
    assert turn.tool_calls[0].name == "read_evidence"


@pytest.mark.parametrize("events", [
    lambda f: f.call_events(namespace="other"),
    lambda f: f.call_events(name="delete_everything"),
    lambda f: [e for e in f.call_events() if e["type"] != "response.completed"],
    lambda f: f.call_events()[:3],
    lambda f: [*f.call_events()[:-1], {"type": "response.incomplete", "response": {"status": "incomplete", "output": [],
                                                                                  "incomplete_details": {"reason": "max_output_tokens"}}}],
    lambda f: [*f.call_events()[:-1], {"type": "response.completed", "response": {"status": "completed", "output": [
        f.call_events()[-1]["response"]["output"][2], dict(f.call_events()[-1]["response"]["output"][2], id="fc_2")]}}],
    lambda f: [*f.call_events()[:-1], {"type": "response.completed", "response": {"status": "completed", "output": [
        dict(f.call_events()[-1]["response"]["output"][2], arguments='{"key":"008"}')]}}],
])
def test_unclean_tool_turns_are_errors(chatgpt_fake, ep, events):
    from modelspell.chatgpt import ChatGPTRequestError
    chatgpt_fake.responses = [events(F())]
    with pytest.raises((ResponseFormatError, ChatGPTRequestError)) as info:
        complete_with_tools(ep, "gpt-test", "hi", tools=TOOLS)
    partial = getattr(info.value, "partial", None)
    assert partial is None or not hasattr(partial, "tool_calls")


def test_continuation_validation_before_inference(chatgpt_fake, accounts, ep, plan_profile):
    f = F()
    chatgpt_fake.responses = [f.call_events()]
    turn = complete_with_tools(ep, "gpt-test", HISTORY, tools=TOOLS)
    sent = len(inference(chatgpt_fake))
    for bad in ([*HISTORY, turn], [*HISTORY, turn, ToolOutput("call_9", "x")],
                [*HISTORY, turn, ToolOutput("call_1", "x"), ToolOutput("call_1", "y")]):
        with pytest.raises(ConfigError):
            complete_with_tools(ep, "gpt-test", bad, tools=TOOLS)
    other = f.sign_in(chatgpt_fake, accounts, sub="user-2")
    with pytest.raises(ConfigError, match="different ChatGPT account session"):
        complete_with_tools(Endpoint(kind="chatgpt_plan", profile=other), "gpt-test",
                            [*HISTORY, turn, ToolOutput("call_1", "x")], tools=TOOLS)
    reauth = accounts.start_sign_in(profile=plan_profile)
    chatgpt_fake.browser(reauth, client_id=None)
    newer = reauth.wait(timeout=10)
    with pytest.raises(ConfigError, match="different ChatGPT account session"):
        complete_with_tools(Endpoint(kind="chatgpt_plan", profile=newer), "gpt-test",
                            [*HISTORY, turn, ToolOutput("call_1", "x")], tools=TOOLS)
    with pytest.raises(ConfigError, match="different route"):
        complete_with_tools(Endpoint(kind="chatgpt_plan", profile=newer), "other-model",
                            [*HISTORY, turn, ToolOutput("call_1", "x")], tools=TOOLS)
    assert len(inference(chatgpt_fake)) == sent


def test_token_refresh_keeps_replay_valid(chatgpt_fake, accounts, fake_keyring, ep, plan_profile):
    f = F()
    chatgpt_fake.responses = [f.call_events(), f.text_events("ok")]
    turn = complete_with_tools(ep, "gpt-test", HISTORY, tools=TOOLS)
    key = next(k for k in fake_keyring.data if k.endswith(plan_profile.id))
    record = json.loads(fake_keyring.data[key])
    record["expires_at"] = time.time() - 10
    fake_keyring.data[key] = json.dumps(record)
    follow = complete_with_tools(ep, "gpt-test", [*HISTORY, turn, ToolOutput("call_1", "blue")], tools=TOOLS)
    assert follow.clean and chatgpt_fake.refresh_count == 1


# --- A17: terminal handling ------------------------------------------------------------------------

def _mixed_events():
    message = {"type": "message", "id": "m", "role": "assistant", "status": "completed", "content": [
        {"type": "output_text", "text": "First. "}, {"type": "output_text", "text": "Second."}]}
    reasoning = {"type": "reasoning", "id": "r", "summary": [{"type": "summary_text", "text": "Think A. "},
                                                            {"type": "summary_text", "text": "Think B."}]}
    return [
        {"type": "response.reasoning_summary_text.delta", "output_index": 0, "summary_index": 1, "delta": "Think B."},
        {"type": "response.output_text.delta", "output_index": 1, "content_index": 1, "delta": "Sec"},
        {"type": "response.output_text.delta", "output_index": 1, "content_index": 1, "delta": "ond."},
        {"type": "response.completed", "response": {"status": "completed", "model": "gpt-test",
                                                    "output": [reasoning, message]}}]


@pytest.mark.parametrize("callbacks", [False, True])
def test_terminal_reconciliation(chatgpt_fake, ep, callbacks):
    f = F()
    texts, thoughts = [], []
    kw = {"on_text": texts.append, "on_reasoning": thoughts.append} if callbacks else {}
    chatgpt_fake.responses = [f.text_events("Only terminal.", stream=False), f.text_events("Streamed."), _mixed_events()]
    assert complete(ep, "gpt-test", "a", **kw).text == "Only terminal."
    assert complete(ep, "gpt-test", "b", **kw).text == "Streamed."
    mixed = complete(ep, "gpt-test", "c", **kw)
    assert mixed.text == "First. Second." and mixed.reasoning == "Think A. Think B."
    if callbacks:
        assert sorted(texts) == sorted(["Only terminal.", "Stre", "amed.", "Sec", "ond.", "First. "])
        assert sorted(thoughts) == sorted(["Think B.", "Think A. "])


def test_divergent_stream_is_refused(chatgpt_fake, ep):
    events = _mixed_events()
    events[1]["delta"] = "Different"
    chatgpt_fake.responses = [events]
    with pytest.raises(ResponseFormatError, match="differs"):
        complete(ep, "gpt-test", "hi")


def test_stops_reading_at_terminal_event(chatgpt_fake, ep):
    f = F()

    def held(handler):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        handler.wfile.write(f.sse(*f.text_events("Done.")))
        handler.wfile.flush()
        time.sleep(4)  # the socket stays open after the terminal event

    chatgpt_fake.responses = [held]
    started = time.monotonic()
    assert complete(ep, "gpt-test", "hi").text == "Done."
    assert time.monotonic() - started < 2


@pytest.mark.parametrize("events,reason", [
    (lambda f: f.text_events()[:-1], "interrupted"),
    (lambda f: [], "interrupted"),
    (lambda f: [*f.text_events()[:-1], {"type": "response.incomplete", "response": {
        "status": "incomplete", "incomplete_details": {"reason": "content_filter"}}}], "incomplete"),
    (lambda f: [*f.text_events()[:-1], {"type": "response.failed", "response": {
        "status": "failed", "error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}}}], "usage_limit"),
    (lambda f: [*f.text_events()[:-1], {"type": "error", "code": "subscription_sharing_usage_unavailable",
                                         "message": "later"}], "temporarily_unavailable"),
    (lambda f: [*f.text_events()[:-1], {"type": "response.failed", "response": {
        "status": "failed", "error": {"code": "brand_new_code"}}}], "failed"),
])
def test_failed_endings_never_succeed(chatgpt_fake, ep, events, reason):
    from modelspell.chatgpt import ChatGPTRequestError
    texts = []
    chatgpt_fake.responses = [events(F())]
    with pytest.raises(ChatGPTRequestError) as info:
        complete(ep, "gpt-test", "hi", on_text=texts.append)
    assert info.value.reason == reason
    if reason == "usage_limit":
        assert "".join(texts) == "Hello." and info.value.partial.text == "Hello."  # display only
        assert info.value.code == "subscription_sharing_usage_limit_exceeded"
    if reason == "failed":
        assert info.value.code == "brand_new_code"  # unknown codes preserved
    assert len(inference(chatgpt_fake)) == 1  # no retry


def test_completed_event_with_other_status_is_refused(chatgpt_fake, ep):
    events = F().text_events()
    events[-1]["response"]["status"] = "incomplete"
    chatgpt_fake.responses = [events]
    with pytest.raises(ResponseFormatError, match="status"):
        complete(ep, "gpt-test", "hi")


def test_reset_mid_stream_is_interrupted(chatgpt_fake, ep):
    from modelspell.chatgpt import ChatGPTRequestError
    f = F()

    def reset(handler):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.send_header("Content-Length", "100000")
        handler.end_headers()
        handler.wfile.write(f.sse(f.text_events("Partial")[1]))
        handler.wfile.flush()
        handler.close_connection = True

    chatgpt_fake.responses = [reset]
    with pytest.raises(ChatGPTRequestError) as info:
        complete(ep, "gpt-test", "hi")
    assert info.value.reason == "interrupted" and info.value.partial.finish_reason == "interrupted"


# --- A18: cancellation -------------------------------------------------------------------------------

def test_midstream_and_post_terminal_cancellation(chatgpt_fake, ep):
    f = F()
    handle = CancelHandle()

    def stop_after_first(text):
        handle.cancel()

    chatgpt_fake.responses = [f.text_events("Hello there.")]
    with pytest.raises(Cancelled) as info:
        complete(ep, "gpt-test", "hi", on_text=stop_after_first, cancel=handle)
    assert info.value.sent is True and info.value.partial.text == "Hello "
    late = CancelHandle()
    assert complete(ep, "gpt-test", "hi", cancel=late).text == "Hello."
    late.cancel()  # after commit: nothing changes, nothing resent
    assert len(inference(chatgpt_fake)) == 2


def test_cancel_before_first_byte(chatgpt_fake, ep):
    started = threading.Event()

    def stall(handler):
        started.set()
        time.sleep(3)

    chatgpt_fake.responses = [stall]
    handle = CancelHandle()
    threading.Thread(target=lambda: (started.wait(5), handle.cancel())).start()
    t0 = time.monotonic()
    with pytest.raises(Cancelled) as info:
        complete(ep, "gpt-test", "hi", cancel=handle)
    assert info.value.sent is True and time.monotonic() - t0 < 2 and len(inference(chatgpt_fake)) == 1


# --- A19: HTTP errors ---------------------------------------------------------------------------------

@pytest.mark.parametrize("status,body,cls,reason,code", [
    (401, {"error": {"code": "subscription_sharing_invalid_user", "message": "x"}}, "auth", "invalid_user",
     "subscription_sharing_invalid_user"),
    (401, {"detail": "Signed identity not accepted"}, "auth", "unauthorized", None),
    (403, {"detail": "Region blocked"}, "request", "policy_restricted", None),
    (403, {"error": {"code": "subscription_sharing_user_not_eligible"}}, "request", "not_eligible",
     "subscription_sharing_user_not_eligible"),
    (403, {"error": {"code": "chatpass_v2_scope_not_authorized"}}, "auth", "authorization_context",
     "chatpass_v2_scope_not_authorized"),
    (429, {"error": {"code": "subscription_sharing_usage_limit_exceeded"}}, "request", "usage_limit",
     "subscription_sharing_usage_limit_exceeded"),
    (503, {"error": {"code": "subscription_sharing_usage_unavailable"}}, "request", "temporarily_unavailable",
     "subscription_sharing_usage_unavailable"),
    (400, {"error": {"code": "subscription_sharing_unsupported_capability", "param": "tools[0]"}}, "request",
     "unsupported_capability", "subscription_sharing_unsupported_capability"),
    (404, {"error": {"code": "model_not_found"}}, "request", "model_unavailable", "model_not_found"),
    (400, {"error": {"code": "something_new"}}, "request", "invalid_request", "something_new"),
    (500, {"error": {"message": "oops"}}, "request", "service_error", None),
])
def test_http_errors_are_classified(chatgpt_fake, accounts, plan_profile, ep, status, body, cls, reason, code):
    from modelspell.chatgpt import ChatGPTAuthError, ChatGPTRequestError
    chatgpt_fake.responses = [(status, body, {"x-request-id": "req_abc123"})]
    with pytest.raises(ChatGPTAuthError if cls == "auth" else ChatGPTRequestError) as info:
        complete(ep, "gpt-test", "hi")
    error = info.value
    assert (error.reason, error.code, error.status, error.request_id) == (reason, code, status, "req_abc123")
    if code == "subscription_sharing_unsupported_capability":
        assert error.param == "tools[0]"
    assert "LM Studio" not in str(error) and len(inference(chatgpt_fake)) == 1
    assert accounts.status(plan_profile).credential_state == "ready"  # credentials retained


# --- A20 (route): secrets never escape ------------------------------------------------------------

def test_request_errors_redact_bearer(chatgpt_fake, ep, fake_keyring, plan_profile):
    from modelspell.chatgpt import ChatGPTRequestError
    token = token_of(fake_keyring, plan_profile)
    chatgpt_fake.responses = [(400, {"error": {"code": "x", "message": f"bad bearer {token} " + "y" * 2000}})]
    with pytest.raises(ChatGPTRequestError) as info:
        complete(ep, "gpt-test", "hi")
    text = "".join(traceback.format_exception(info.value)) + info.value.body + repr(info.value)
    assert token not in text and "***" in text
    chatgpt_fake.responses = [[{"type": "response.failed", "response": {"status": "failed", "error": {
        "code": "subscription_sharing_usage_unavailable", "message": token}}}]]
    with pytest.raises(ChatGPTRequestError) as info:
        complete(ep, "gpt-test", "hi")
    assert token not in "".join(traceback.format_exception(info.value)) + info.value.body


def test_streamed_namespace_conflict_is_refused(chatgpt_fake, ep):
    events = F().call_events()
    events[1]["item"]["namespace"] = "unexpected"
    chatgpt_fake.responses = [events]
    with pytest.raises(ResponseFormatError, match="namespace"):
        complete_with_tools(ep, "gpt-test", "hi", tools=TOOLS)


@pytest.mark.parametrize("conflict", [None, "call_id", "arguments"])
def test_empty_terminal_output_reconciles_done_call(chatgpt_fake, ep, conflict):
    events = F().call_events()
    events[-1]["response"]["output"] = []
    if conflict == "call_id":
        events[1]["item"]["call_id"] = "different_call"
    if conflict == "arguments":
        events[2]["delta"] = '{"key":"008"}'
    chatgpt_fake.responses = [events]
    if conflict is not None:
        with pytest.raises(ResponseFormatError, match=conflict):
            complete_with_tools(ep, "gpt-test", "hi", tools=TOOLS)
    else:
        turn = complete_with_tools(ep, "gpt-test", "hi", tools=TOOLS)
        assert turn.clean and [call.id for call in turn.tool_calls] == ["call_1"]


@pytest.mark.parametrize("index", [1, 3, 4])
@pytest.mark.parametrize("conflict", [False, True])
def test_repeated_tool_stream_events_preserve_evidence(chatgpt_fake, ep, index, conflict):
    events = F().call_events()
    events[-1]["response"]["output"] = []
    repeated = deepcopy(events[index])
    if conflict:
        if index == 3:
            repeated["arguments"] = '{"key":"008"}'
        else:
            repeated["item"]["call_id"] = "different_call"
    events.insert(index, repeated)
    chatgpt_fake.responses = [events]
    if conflict:
        with pytest.raises(ResponseFormatError, match="conflicting"):
            complete_with_tools(ep, "gpt-test", "hi", tools=TOOLS)
    else:
        turn = complete_with_tools(ep, "gpt-test", "hi", tools=TOOLS)
        assert turn.clean and [call.id for call in turn.tool_calls] == ["call_1"]


def test_invalid_terminal_output_raises_package_error(chatgpt_fake, ep):
    events = F().text_events()
    events[-1]["response"]["output"] = 1
    chatgpt_fake.responses = [events]
    with pytest.raises(ResponseFormatError, match="output list"):
        complete(ep, "gpt-test", "hi")


def test_plan_preserves_caller_backend_error(chatgpt_fake, ep):
    error = BackendError("caller error")

    def callback(text):
        raise error

    with pytest.raises(BackendError) as info:
        complete(ep, "gpt-test", "hi", on_text=callback)
    assert info.value is error


def test_plan_redacts_public_error_fields(chatgpt_fake, ep, fake_keyring, plan_profile):
    from modelspell.chatgpt import ChatGPTRequestError

    token = token_of(fake_keyring, plan_profile)
    chatgpt_fake.responses = [(400, {"error": {"code": token, "param": token}}, {"x-request-id": token})]
    with pytest.raises(ChatGPTRequestError) as info:
        complete(ep, "gpt-test", "hi")
    assert (info.value.code, info.value.param, info.value.request_id) == (None, None, None)
