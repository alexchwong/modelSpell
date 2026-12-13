"""Dev-only smoke test of the installed wheel with the `chatgpt` extra (0.4.2 spec v1.1 A02).

Runs in a clean virtual environment holding the built wheel and its resolved extra. Drives the
synthetic sign-in, model discovery, a plain request, a two-turn tool exchange and sign-out against
tests/chatgpt_fake.py (loaded by path; everything is synthetic) and prints package provenance.
"""
import importlib.metadata
import importlib.util
import json
import os
import sys
import tempfile
from pathlib import Path

for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
    os.environ.pop(name, None)
    os.environ.pop(name.lower(), None)

import modelspell  # noqa: E402
import modelspell.chatgpt as chatgpt  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "chatgpt_fake", Path(__file__).resolve().parent.parent / "tests" / "chatgpt_fake.py")
fakes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fakes)

fake = fakes.FakeOpenAI()
fake.install()
fakes.install_keyring(None, fakes.FakeKeyring())
tools = [modelspell.ToolDefinition("read_evidence", "Read one evidence label.", {
    "type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]})]
try:
    with tempfile.TemporaryDirectory() as state, chatgpt.ChatGPTAccounts("smoke", state_dir=state) as accounts:
        fake.id_overrides = {"nonce": None}
        try:
            fakes.sign_in(fake, accounts)
        except chatgpt.ChatGPTAuthError as exc:
            assert (exc.reason, exc.diagnostic) == ("identity_invalid", "nonce_invalid")
        else:
            raise AssertionError("invalid identity was accepted")
        (provisional,) = accounts.list_profiles()
        assert accounts.status(provisional).credential_state == "signed_out"
        fake.id_overrides = {}
        profile = fakes.sign_in(fake, accounts, profile=provisional)
        assert profile.id == provisional.id
        status = accounts.status(profile)
        assert status.signed_in and status.plan_access_granted and status.credential_state == "ready", status
        endpoint = modelspell.Endpoint(kind="chatgpt_plan", profile=profile)
        assert [m.id for m in modelspell.list_models(endpoint)] == ["gpt-test"]
        assert modelspell.complete(endpoint, "gpt-test", "ping").text == "Hello."
        fake.responses = [fakes.call_events(), fakes.text_events('{"colour":"blue"}')]
        history = [modelspell.Message("user", "What colour is item 007?")]
        turn = modelspell.complete_with_tools(endpoint, "gpt-test", history, tools=tools)
        assert turn.clean and [c.name for c in turn.tool_calls] == ["read_evidence"], turn
        follow = modelspell.complete_with_tools(
            endpoint, "gpt-test", [*history, turn, modelspell.ToolOutput(turn.tool_calls[0].id, "blue")], tools=tools)
        assert follow.clean and json.loads(follow.result.text) == {"colour": "blue"}
        body = fake.requests[-1]["json"]
        assert body["store"] is False and body["stream"] is True and body["tools"][0]["type"] == "namespace"
        result = accounts.sign_out(profile)
        assert result.local_cleared and result.restart_safe and result.remote_confirmed, result
        assert accounts.status(profile).credential_state == "signed_out"
finally:
    fake.close()

versions = {}
for dist in ("modelSpell", "oauthlib", "PyJWT", "cryptography", "keyring", "SecretStorage", "jeepney"):
    try:
        versions[dist] = importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        versions[dist] = None
print("chatgpt smoke ok:", modelspell.__file__)
print("python", sys.version.split()[0], "dependencies", json.dumps(versions, sort_keys=True))
