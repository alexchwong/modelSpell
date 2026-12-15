"""Dev-only smoke test of the installed wheel with the `chatgpt` extra (0.4.2 spec v1.1 A02).

Runs in a clean virtual environment holding the built wheel and its resolved extra. Drives the
synthetic sign-in, model discovery, a plain request, a two-turn tool exchange and sign-out against
tests/chatgpt_fake.py (loaded by path; everything is synthetic) and prints package provenance.
"""
import builtins
import importlib.metadata
import importlib.util
import io
import json
import os
import runpy
import subprocess
import sys
import tempfile
import time
import webbrowser
from contextlib import redirect_stdout
from pathlib import Path

for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "OPENAI_API_KEY", "OPENROUTER_API_KEY"):
    os.environ.pop(name, None)
    os.environ.pop(name.lower(), None)

import modelspell  # noqa: E402
import modelspell.chatgpt as chatgpt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
assert Path(modelspell.__file__).resolve().is_relative_to(Path(sys.prefix).resolve())
spec = importlib.util.spec_from_file_location("chatgpt_fake", ROOT / "tests" / "chatgpt_fake.py")
fakes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fakes)

def smoke_without_vault():
    original_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name.split(".")[0] in ("keyring", "secretstorage", "jeepney"):
            raise AssertionError("file or session imported a storage client")
        return original_import(name, *args, **kwargs)

    def forbidden_service():
        raise AssertionError("file or session probed Linux Secret Service")

    builtins.__import__ = blocked
    chatgpt._open_secret_service = forbidden_service
    app = "Installed storage smoke"
    fake = fakes.FakeOpenAI()
    fake.install()
    try:
        with tempfile.TemporaryDirectory() as scratch:
            for mode in ("session", "file"):
                state = Path(scratch) / mode
                starting_refreshes = fake.refresh_count
                with chatgpt.ChatGPTAccounts(app, state_dir=state, storage=None if mode == "file" else mode) as accounts:
                    profile = fakes.sign_in(fake, accounts)
                    endpoint = modelspell.Endpoint(kind="chatgpt_plan", profile=profile)
                    assert modelspell.list_models(endpoint)[0].id == "gpt-test"
                    # Only the synthetic fixture alters expiry. Consumers never see the record.
                    record = accounts._store.get(profile.id)
                    accounts._store.put(profile.id, dict(record, expires_at=time.time() - 10))
                    assert modelspell.list_models(endpoint)[0].id == "gpt-test"
                    assert fake.refresh_count == starting_refreshes + 1
                    assert accounts.save_connection(profile, "gpt-test").preference_updated
                with chatgpt.ChatGPTAccounts(app, state_dir=state, storage=mode) as accounts:
                    returning = accounts.resolve_profile(profile.id)
                    saved = chatgpt.connection_info(app, state_dir=state).saved
                    if mode == "file":
                        restored = accounts.restore_connection(saved)
                        assert restored.profile == returning
                        dispatch = modelspell.Endpoint(kind="chatgpt_plan", profile=returning)
                        assert modelspell.complete(dispatch, restored.reference.model, "Synthetic").text
                        assert accounts.sign_out(returning).local_cleared
                    else:
                        assert saved is None and accounts.status(returning).credential_state == "signed_out"
                secrets = {*fake.access, *fake.refresh, *fake.revoked}
                files = [file.read_bytes() for file in state.rglob("*") if file.is_file()]
                assert not any(token.encode() in content for token in secrets for content in files)

            def open_synthetic(url):
                from types import SimpleNamespace
                return fake.browser(SimpleNamespace(authorization_url=url))[0][0] == 200

            def run_example(name, options):
                script = ROOT / "examples" / name
                args = sys.argv
                sys.argv = [str(script), *options]
                output = io.StringIO()
                try:
                    with redirect_stdout(output):
                        try:
                            runpy.run_path(str(script), run_name="__main__")
                        except SystemExit as exc:
                            assert exc.code == 0
                finally:
                    sys.argv = args
                result = output.getvalue()
                assert "https://" not in result and "person@example.test" not in result
                return result

            webbrowser.open = open_synthetic
            before = len(fake.requests)
            run_example("chatgpt_session.py", [str(Path(scratch) / "example"), "--new"])
            trial = Path(scratch) / "trial"
            options = ["--state-dir", str(trial)]
            report = run_example("chatgpt_plan.py", [*options, "--auth-only"])
            summary = json.loads(report.splitlines()[-1])
            assert summary["outcome"] == "passed" and summary["time_recheck"] == "not_run"
            assert summary["storage"] == "file"
            assert not any(request["path"].startswith("/v1/") for request in fake.requests[before:])

            def reject_browser(*args, **kwargs):
                raise AssertionError("Saved verification attempted to open a browser")

            webbrowser.open = reject_browser
            with chatgpt.ChatGPTAccounts("modelSpell trial", state_dir=trial, storage="file") as accounts:
                (saved,) = accounts.list_profiles()
                broken = trial / "modelspell-chatgpt" / "registrations" / f"prof_{'f' * 32}.json"
                broken.touch(mode=0o600)
                broken.write_text("{")
            before = len(fake.requests)
            report = run_example("chatgpt_plan.py", [*options, "--verify-saved", "--profile-id", saved.id])
            assert json.loads(report.splitlines()[-1])["outcome"] == "passed"
            assert [request["path"] for request in fake.requests[before:]] == ["/v1/models"]
    finally:
        fake.close()


if sys.argv[1:] == ["--session-only"]:
    smoke_without_vault()
    print("installed file and session smoke ok with storage imports and service probes forbidden")
    raise SystemExit(0)

fake = fakes.FakeOpenAI()
fake.install()
fakes.install_keyring(None, fakes.FakeKeyring())
tools = [modelspell.ToolDefinition("read_evidence", "Read one evidence label.", {
    "type": "object", "properties": {"key": {"type": "string"}}, "required": ["key"]})]
try:
    with tempfile.TemporaryDirectory() as state, chatgpt.ChatGPTAccounts("smoke", state_dir=state, storage="secure") as accounts:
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
        before = len(fake.requests)
        fake.id_time_offsets = {"iat": 8}
        attempt = accounts.start_sign_in(profile=profile)
        assert fake.browser(attempt)[0][0] == 200
        profile = attempt.wait()
        assert time.monotonic() - fake.id_issued_at >= 5
        assert attempt.time_recheck == "rechecked"
        ready = accounts.status(profile)
        assert ready.signed_in and ready.plan_access_granted and ready.credential_state == "ready"
        requests = fake.requests[before:]
        assert [request["path"] for request in requests] == [
            "/api/accounts/oauth/token", "/.well-known/jwks.json"]
        assert requests[0]["form"]["grant_type"] == "authorization_code"
        print("A06 installed sign-in recovered after a real five-second recheck")
        fake.id_time_offsets = {}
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

subprocess.run([sys.executable, "-I", __file__, "--session-only"], check=True)

versions = {}
for dist in ("modelSpell", "oauthlib", "PyJWT", "cryptography", "keyring", "SecretStorage", "jeepney"):
    try:
        versions[dist] = importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        versions[dist] = None
print("chatgpt smoke ok:", modelspell.__file__)
print("python", sys.version.split()[0], "dependencies", json.dumps(versions, sort_keys=True))
