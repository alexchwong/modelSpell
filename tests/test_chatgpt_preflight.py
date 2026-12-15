"""ChatGPT plan: endpoint binding, pure preflight and the optional-import boundary (0.4.2 A01, A03, A14).

These run on the base install: profiles come from a session-mode manager over a hand-written
synthetic registration, which needs none of the optional packages.
"""
import json
import os
import pickle
import subprocess
import sys
import textwrap

import pytest

import modelspell
from modelspell import (Cancelled, CancelHandle, ConfigError, Endpoint, Message, ToolDefinition, ToolOutput,
                        UnsupportedSetting, check_completion, check_settings, check_tool_request, complete,
                        complete_with_tools, supported_settings)
from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError, ChatGPTProfile

PID = "prof_" + "a1" * 16
TOOLS = [ToolDefinition("read_evidence", "Read.", {"type": "object", "properties": {"key": {"type": "string"}}})]


def _registration(accounts, pid=PID, generation=1, storage="session"):
    meta = {"schema": 1, "profile_id": pid, "label": "Synthetic", "storage": storage, "client_id": "oaiapp_synthetic",
            "subject": "user-synthetic", "email": None, "name": None, "generation": generation,
            "invalidated_through": 0, "pending_cleanup": False, "created_at": 1.0}
    path = accounts._root / "registrations" / f"{pid}.json"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as handle:
        json.dump(meta, handle)


@pytest.fixture
def offline(tmp_path):
    with ChatGPTAccounts("agentSpell", state_dir=tmp_path / "state", storage="session") as manager:
        _registration(manager)
        (profile,) = manager.list_profiles()
        yield manager, profile


@pytest.fixture
def no_credentials(offline, monkeypatch):
    """Any credential access fails the test: preflight must finish first."""
    manager, profile = offline

    def boom(*a, **k):
        raise AssertionError("credentials accessed before validation finished")

    monkeypatch.setattr(manager, "_credentials", boom)
    return Endpoint(kind="chatgpt_plan", profile=profile)


# --- A14: endpoint binding and destination ---------------------------------------------------------

def test_endpoint_requires_genuine_profile(offline):
    _, profile = offline
    for bad in (None, "prof_x", {"id": PID}, object()):
        with pytest.raises(ConfigError, match="ChatGPTProfile"):
            Endpoint(kind="chatgpt_plan", profile=bad)
    with pytest.raises(TypeError):
        ChatGPTProfile()
    assert Endpoint(kind="chatgpt_plan", profile=profile).base_url == "https://api.openai.com/v1"


@pytest.mark.parametrize("url", ["https://api.openai.com/v1", "https://api.openai.com/v1/"])
def test_endpoint_accepts_only_the_canonical_url(offline, url):
    assert Endpoint("chatgpt_plan", url, profile=offline[1]).base_url == "https://api.openai.com/v1"


@pytest.mark.parametrize("url", [
    "https://api.openai.com/v1/responses", "http://api.openai.com/v1", "https://user@api.openai.com/v1",
    "https://api.openai.com/v1?x=1", "https://api.openai.com/v1#f", "https://API.openai.com/v1",
    "https://api.openai.com:443/v1", "https://example.test/v1", "http://127.0.0.1:1234/v1"])
def test_endpoint_refuses_other_destinations(offline, url):
    with pytest.raises(ConfigError, match="base_url"):
        Endpoint("chatgpt_plan", url, profile=offline[1])


@pytest.mark.parametrize("kw", [{"api_key": "sk-x"}, {"api_key": ""}, {"api_key_env": "OPENAI_API_KEY"},
                                {"headers": {"X-Test": "1"}}])
def test_endpoint_refuses_credential_inputs(offline, kw):
    with pytest.raises(ConfigError, match="api_key, api_key_env or headers"):
        Endpoint(kind="chatgpt_plan", profile=offline[1], **kw)


def test_endpoint_never_reads_api_key_environment(offline, monkeypatch):
    for name in ("OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        monkeypatch.setenv(name, "sk-should-not-be-read")
    endpoint = Endpoint(kind="chatgpt_plan", profile=offline[1])
    assert endpoint._resolve_key() is None and endpoint.api_key_env is None


@pytest.mark.parametrize("kind", ["lmstudio", "openrouter", "openai_compat"])
def test_profile_refused_on_other_kinds(offline, kind):
    with pytest.raises(ConfigError, match="profile is only valid"):
        Endpoint(kind, "http://127.0.0.1:1/v1", profile=offline[1])


def test_repr_and_pickling_hide_identity(offline):
    _, profile = offline
    endpoint = Endpoint(kind="chatgpt_plan", profile=profile)
    for text in (repr(profile), repr(endpoint)):
        assert PID not in text and "oaiapp" not in text and "user-synthetic" not in text
    assert repr(endpoint).startswith("Endpoint(kind='chatgpt_plan'")
    for obj in (profile, endpoint):
        with pytest.raises(TypeError):
            pickle.dumps(obj)
    assert hash(endpoint) == hash(Endpoint(kind="chatgpt_plan", profile=profile))


def test_legacy_endpoint_repr_and_fields_unchanged():
    endpoint = Endpoint("lmstudio")
    assert repr(endpoint) == ("Endpoint(kind='lmstudio', base_url='http://localhost:1234/v1', api_key=None, "
                              "api_key_env=None, headers=None)")
    assert Endpoint("lmstudio", "http://h/v1", None, None, {"X": "1"}).headers == {"X": "1"}  # positional order kept


# --- settings table (§6.2) -------------------------------------------------------------------------

def test_supported_settings_is_reasoning_only():
    for reasoning in (None, "low", "medium", "high"):
        assert supported_settings("chatgpt_plan", reasoning) == frozenset({"reasoning"})
    with pytest.raises(UnsupportedSetting, match='reasoning="off"'):
        supported_settings("chatgpt_plan", "off")


@pytest.mark.parametrize("name,value", [("max_tokens", 10), ("temperature", 0.5), ("top_p", 0.9), ("top_k", 5),
                                        ("min_p", 0.1), ("repetition_penalty", 1.1), ("presence_penalty", 0.0),
                                        ("frequency_penalty", 0.0), ("seed", 1), ("stop", ["x"])])
def test_named_settings_refused_without_bypass_hint(name, value, no_credentials):
    for check in (lambda: check_settings("chatgpt_plan", **{name: value}),
                  lambda: check_completion(no_credentials, "m", **{name: value}),
                  lambda: check_tool_request("chatgpt_plan", tools=TOOLS, **{name: value}),
                  lambda: complete(no_credentials, "m", "hi", **{name: value}),
                  lambda: complete_with_tools(no_credentials, "m", "hi", tools=TOOLS, **{name: value})):
        with pytest.raises(UnsupportedSetting) as info:
            check()
        text = str(info.value)
        assert "extra" not in text and "LM Studio" not in text and 'reasoning="off"' not in text


def test_provider_extra_and_retries_refused_before_io(no_credentials):
    endpoint = no_credentials
    with pytest.raises(UnsupportedSetting, match="openrouter"):
        complete(endpoint, "m", "hi", provider={"order": ["x"]})
    with pytest.raises(UnsupportedSetting, match="extra"):
        complete(endpoint, "m", "hi", extra={"temperature": 0})
    with pytest.raises(ConfigError):
        complete(endpoint, "m", "hi", extra={"stream": False})
    for retries in (1, 3):
        with pytest.raises(UnsupportedSetting, match="rate_limit_retries"):
            check_completion(endpoint, "m", rate_limit_retries=retries)
        with pytest.raises(UnsupportedSetting, match="rate_limit_retries"):
            check_tool_request("chatgpt_plan", tools=TOOLS, rate_limit_retries=retries)
        with pytest.raises(UnsupportedSetting, match="rate_limit_retries"):
            complete(endpoint, "m", "hi", rate_limit_retries=retries)
    with pytest.raises(ConfigError, match="rate_limit_retries"):
        check_completion(endpoint, "m", rate_limit_retries=9)  # range check unchanged
    check_completion(endpoint, "m", reasoning="high", idle_timeout=5, timeout=30)
    check_tool_request("chatgpt_plan", tools=TOOLS, reasoning="low")


def test_dispatch_validates_inputs_before_credentials(no_credentials):
    endpoint = no_credentials
    with pytest.raises(ConfigError):
        complete(endpoint, "m", [])
    with pytest.raises(ConfigError):
        complete(endpoint, "", "hi")
    with pytest.raises(ConfigError):
        complete(endpoint, "m", "hi", on_text="not callable")
    with pytest.raises(ConfigError):
        complete(endpoint, "m", "hi", cancel=object())
    with pytest.raises(ConfigError):
        complete(endpoint, "m", "hi", idle_timeout=-1)
    with pytest.raises(ConfigError, match="does not follow"):
        complete_with_tools(endpoint, "m", [Message("user", "x"), ToolOutput("c", "y")], tools=TOOLS)
    with pytest.raises(UnsupportedSetting):
        complete_with_tools(endpoint, "m", "hi", tools=TOOLS, reasoning="off")


def test_pre_cancelled_request_touches_no_credentials(no_credentials):
    handle = CancelHandle()
    handle.cancel()
    for call in (lambda: complete(no_credentials, "m", "hi", cancel=handle),
                 lambda: complete_with_tools(no_credentials, "m", "hi", tools=TOOLS, cancel=handle)):
        with pytest.raises(Cancelled) as info:
            call()
        assert info.value.sent is False and info.value.partial.finish_reason == "cancelled"


def test_signed_out_session_profile_refused_before_network(offline):
    _, profile = offline
    with pytest.raises(ChatGPTAuthError) as info:
        complete(Endpoint(kind="chatgpt_plan", profile=profile), "m", "hi")
    assert info.value.reason == "signed_out"


# --- A01, A03: optional imports and side effects ----------------------------------------------------

_BLOCK = textwrap.dedent("""
    import builtins, os, socket, sys
    BLOCKED = ("jwt", "oauthlib", "keyring", "secretstorage", "cryptography", "jeepney", "webbrowser")
    class Blocker:
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in BLOCKED:
                raise ImportError(f"blocked optional module {name}")
    sys.meta_path.insert(0, Blocker())
    class NoSocket(socket.socket):
        def __init__(self, *a, **k): raise AssertionError("socket created")
    socket.socket = NoSocket
""")


def _run(code: str, tmp_path) -> str:
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    env["HOME"] = str(tmp_path / "home")
    return subprocess.run([sys.executable, "-c", _BLOCK + textwrap.dedent(code)], cwd=tmp_path, env=env,
                          capture_output=True, text=True, check=True).stdout


def test_imports_need_no_optional_packages_and_touch_nothing(tmp_path):
    out = _run("""
        real_open, real_os_open, real_mkdir = builtins.open, os.open, os.mkdir
        def deny(*a, **k): raise AssertionError(f"file access at import: {a[:1]}")
        builtins.open, os.open, os.mkdir = deny, deny, deny
        import modelspell, modelspell.chatgpt
        builtins.open, os.open, os.mkdir = real_open, real_os_open, real_mkdir
        loaded = sorted(m for m in sys.modules if m.split(".")[0] in BLOCKED)
        print("loaded", loaded)
        print("files", os.listdir("."))
    """, tmp_path)
    assert "loaded []" in out and "files []" in out


def test_preflight_and_session_manager_without_optional_packages(tmp_path):
    out = _run(f"""
        import json
        import modelspell
        from modelspell import Endpoint, check_completion, check_settings, check_tool_request, ToolDefinition
        from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError
        for name in ("OPENAI_API_KEY",): os.environ[name] = "sk-not-read"
        tools = [ToolDefinition("t", "d", {{"type": "object"}})]
        check_settings("chatgpt_plan", reasoning="low")
        check_tool_request("chatgpt_plan", tools=tools)
        accounts = ChatGPTAccounts("app", state_dir=os.path.abspath("state"), storage="session")
        meta = json.loads({json.dumps(json.dumps(dict(schema=1, profile_id=PID, label="S", storage="session",
                                                      client_id="oaiapp_s", subject="u", email=None, name=None,
                                                      generation=1, invalidated_through=0, pending_cleanup=False,
                                                      created_at=1.0)))})
        path = accounts._root / "registrations" / "{PID}.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600); os.write(fd, json.dumps(meta).encode()); os.close(fd)
        (profile,) = accounts.list_profiles()
        endpoint = Endpoint(kind="chatgpt_plan", profile=profile)
        check_completion(endpoint, "m", reasoning="high")
        try:
            accounts.start_sign_in()
        except modelspell.ConfigError as exc:
            print("install-error", "modelSpell[chatgpt]" in str(exc))
        try:
            ChatGPTAccounts("app", state_dir=os.path.abspath("state"), storage="secure")
        except ChatGPTAuthError as exc:
            print("secure", exc.reason)
        print("loaded", sorted(m for m in sys.modules if m.split(".")[0] in BLOCKED))
    """, tmp_path)
    assert "install-error True" in out and "secure secure_storage_unavailable" in out and "loaded []" in out
