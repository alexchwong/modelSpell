"""Offline exercise of the trial CLI, with recorded destinations and synthetic credentials."""
import importlib.util
import json
import os
import selectors
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "examples/chatgpt_plan.py"


@pytest.fixture
def trial(monkeypatch, tmp_path, capsys):
    spec = importlib.util.spec_from_file_location("chatgpt_plan_example", HELPER)
    example = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(example)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setattr(webbrowser, "open", lambda _: pytest.fail("unexpected browser"))
    state = tmp_path / "trial"

    def run(*args):
        monkeypatch.setattr(sys, "argv", [str(HELPER), "--state-dir", str(state), *args])
        code = example.main()
        out = capsys.readouterr()
        records = [json.loads(line) for line in out.out.splitlines() if line.startswith("{")]
        return code, records, out.out + out.err

    return example, state, run


@pytest.mark.parametrize("args", [
    ["--verify-all", "--storage", "file", "--sign-out"],
    ["--verify-all", "--storage", "file", "--allow-inference"],
    ["--verify-all", "--storage", "session", "--allow-inference", "--sign-out"],
    ["--verify-all", "--storage", "file", "--allow-inference", "--sign-out", "--profile-id", "x"],
    ["--auth-only", "--verify-saved"], ["--auth-only", "--model", "private-sentinel"],
    ["--auth-only", "--sign-out"], ["--allow-inference"], ["--verify-saved"],
    ["--verify-saved", "--profile-id", "x", "--storage", "session"],
    ["--verify-saved", "--profile-id", "x", "--model", "x"],
    ["--verify-saved", "--profile-id", "x", "--allow-inference"],
    ["--verify-saved", "--profile-id", "x", "--allow-inf", "--model", "x"],
    ["--verify-saved", "--profile-id", "x", "--profile-id", "private-sentinel"],
    ["--verify-saved", "--profile-id", "x", "--sign-out"],
])
def test_refuses_bad_modes_before_side_effects(trial, args, capsys):
    _, path, run = trial
    with pytest.raises(SystemExit) as info:
        run(*args)
    assert info.value.code == 2 and not path.exists()
    assert "private-sentinel" not in capsys.readouterr().err


def test_saved_absent_and_unsafe_environment(trial, monkeypatch):
    _, path, run = trial
    args = ("--verify-saved", "--profile-id", "unknown")
    code, records, _ = run(*args)
    assert code == 3 and records[-1]["reason"] == "state_directory_missing" and not path.exists()
    path.mkdir()
    assert run(*args)[0] == 3 and not list(path.iterdir())
    monkeypatch.setenv("OPENAI_API_KEY", "private-sentinel")
    code, _, out = run(*args)
    assert code == 2 and "private-sentinel" not in out and not list(path.iterdir())


def test_auth_only_browser_refusal_cancels(trial, chatgpt_fake, monkeypatch):
    _, _, run = trial
    monkeypatch.setattr(webbrowser, "open", lambda _: False)
    code, records, out = run("--auth-only", "--storage", "session")
    assert code == 3 and records[-1]["reason"] == "browser_unavailable"
    assert "https://" not in out and not chatgpt_fake.requests


def test_fresh_trial_discloses_file_before_browser_and_requires_mode_after_cancel(
    trial, chatgpt_fake, fake_keyring, monkeypatch, capsys,
):
    _, state, run = trial

    def decline(_):
        assert "unencrypted file" in capsys.readouterr().err
        assert not fake_keyring.calls
        return False

    monkeypatch.setattr(webbrowser, "open", decline)
    assert run("--auth-only")[0] == 3
    assert state.exists()
    code, records, out = run("--auth-only")
    assert code == 3 and records[-1]["reason"] == "storage_choice_required"
    assert "--storage file" in out and not chatgpt_fake.requests


def test_cli_refuses_unavailable_secure_before_browser(trial, chatgpt_fake, fake_keyring):
    _, state, run = trial
    fake_keyring.locked = True
    code, records, out = run("--auth-only", "--storage", "secure")
    assert code == 3 and records[-1]["diagnostic"] == "collection_locked"
    assert "Linux Secret Service" in out and not state.exists() and not chatgpt_fake.requests


def test_exact_trial_profile_works_despite_unrelated_registration_damage(trial, chatgpt_fake, monkeypatch):
    from chatgpt_fake import sign_in
    from modelspell.chatgpt import ChatGPTAccounts, SignInAttempt

    example, state, run = trial
    with ChatGPTAccounts(example.APP_NAME, state_dir=state, storage="file") as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        broken = state / "modelspell-chatgpt" / "registrations" / f"prof_{'f' * 32}.json"
        broken.write_text("{")
        broken.chmod(0o600)
        args = ("--profile-id", profile.id)
        chatgpt_fake.requests.clear()
        assert run("--verify-saved", *args)[0] == 0
        assert [request["path"] for request in chatgpt_fake.requests] == ["/v1/models"]
        assert accounts.sign_out(profile).restart_safe
        chatgpt_fake.requests.clear()

        def approve(attempt):
            assert chatgpt_fake.browser(attempt)[0][0] == 200
            return True

        monkeypatch.setattr(SignInAttempt, "open_browser", approve)
        assert run("--auth-only", *args)[0] == 0
        assert not any(request["path"].startswith("/v1/") for request in chatgpt_fake.requests)
        assert accounts.status(accounts.resolve_profile(profile.id)).plan_access_granted
        assert run("--auth-only", "--storage", "file")[1][-1]["reason"] == "unusable_record"


_CHILD = r"""
import builtins, runpy, sys, webbrowser
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import chatgpt_fake as F
from modelspell import _plan
from urllib.parse import urlsplit
helper, base, store, handoff, *options = sys.argv[2:]
def resolve(url):
    parts = urlsplit(url)
    if parts.hostname not in ('auth.openai.com', 'api.openai.com'):
        raise AssertionError("unexpected destination")
    return base + parts.path
def synthetic_browser(url):
    if handoff == '-':
        raise SystemExit("unexpected browser")
    destination = Path(handoff)
    temp = destination.with_suffix('.tmp')
    temp.write_text(url)
    temp.replace(destination)
    return True
_plan._resolve_url = resolve
F.install_keyring(None, F.FakeKeyring(store))
webbrowser.open = synthetic_browser
def unexpected_input(*args):
    raise SystemExit("unexpected input")
builtins.input = unexpected_input
sys.argv = [helper, *options]
runpy.run_path(helper, run_name='__main__')
"""


@pytest.mark.parametrize("storage", ["secure", "file"])
def test_cli_process_progress_retry_and_saved_reuse(chatgpt_fake, tmp_path, monkeypatch, storage):
    from chatgpt_fake import FakeKeyring, install_keyring
    from modelspell.chatgpt import ChatGPTAccounts
    from types import SimpleNamespace

    state, store = tmp_path / "trial", tmp_path / "keyring"
    fake = chatgpt_fake
    install_keyring(monkeypatch, FakeKeyring(str(store)))
    env = {k: v for k, v in os.environ.items()
           if "proxy" not in k.lower() and k not in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "PYTHONUNBUFFERED")}

    def child(*args, handoff=None, callback=None):
        cmd = [sys.executable, "-c", _CHILD, str(ROOT / "tests"), str(HELPER), fake.base, str(store),
               str(handoff) if handoff else "-", "--state-dir", str(state), "--storage", storage, *args]
        # Keep the progress read from buffering later JSON records before communicate().
        proc = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, bufsize=0)
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                assert selector.select(6), "no flushed progress"
                first = json.loads(proc.stdout.readline())
                assert first["step"] == "environment"
                if handoff:
                    deadline = time.monotonic() + 6
                    while not handoff.exists() and proc.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.01)
                    assert handoff.exists(), "browser never started"
                    url = handoff.read_text()
                    handoff.unlink()
                    assert fake.browser(SimpleNamespace(authorization_url=url), **(callback or {}))[0][0] == 200
            report, errors = proc.communicate(timeout=12)
            if storage == "file" and "--auth-only" in args:
                assert b"unencrypted file" in errors and b"Windows apps" in errors
            else:
                assert not errors
            assert b"https://" not in report and b"prof_" not in report and b"example.test" not in report
            return proc.returncode, [json.loads(line) for line in report.splitlines()]
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.communicate()

    fake.id_overrides = {"nonce": None}
    code, records = child("--auth-only", handoff=tmp_path / "first")
    assert code == 1 and records[-1]["diagnostic"] == "nonce_invalid"
    with ChatGPTAccounts("modelSpell trial", state_dir=state, storage=storage) as accounts:
        (p,) = accounts.list_profiles()
        assert accounts.status(p).credential_state == "signed_out"
    fake.id_overrides = {}
    assert child("--auth-only")[1][-1]["reason"] == "select_profile"
    assert child("--auth-only", "--profile-id", p.id, handoff=tmp_path / "again")[0] == 0
    assert child("--auth-only", "--profile-id", p.id)[1][-1]["reason"] == "already_signed_in"
    exchanges = [entry["form"] for entry in fake.requests if entry["path"] == "/api/accounts/oauth/token"]
    assert len(exchanges) == 2 and exchanges[0]["client_id"] == exchanges[1]["client_id"]
    assert not any(entry["path"].startswith("/v1/") for entry in fake.requests)

    code, records = child("--verify-saved", "--profile-id", p.id)
    assert code == 0 and records[-1]["steps"]["plain"] == "not_run" and fake.refresh_count == 0
    if storage == "file":
        record_path = state / "modelspell-chatgpt" / "credentials" / f"{p.id}.json"
        record = json.loads(record_path.read_text())

        def update_record():
            record_path.write_text(json.dumps(record))
    else:
        backend = FakeKeyring(str(store))
        (key, record), = backend.records().items()
        service, _, user = key.partition("|")

        def update_record():
            backend.set_password(service, user, json.dumps(record))
    record["expires_at"] = time.time() + 60
    record["earliest_refresh_at"] = time.time() + 30
    update_record()
    assert child("--verify-saved", "--profile-id", p.id)[0] == 0 and fake.refresh_count == 0
    record["expires_at"] = time.time() - 10
    record["earliest_refresh_at"] = time.time() - 10
    update_record()
    assert child("--verify-saved", "--profile-id", p.id)[0] == 0
    assert child("--verify-saved", "--profile-id", p.id)[0] == 0 and fake.refresh_count == 1
    assert [r["path"] for r in fake.requests if r["path"].startswith("/v1/")] == ["/v1/models"] * 4


@pytest.mark.parametrize("fault,expected,reason,budget", [
    ("none", 0, None, 5), ("tool", 1, "tool_invalid", 2),
    ("json", 1, "tool_invalid", 3), ("duplicate_arg", 1, "tool_invalid", 2),
    ("duplicate_answer", 1, "tool_invalid", 3), ("stream", 1, "stream_invalid", 4),
    ("race", 3, "completed_before_cancel", 5), ("quota", 1, "usage_limit", 4),
])
def test_saved_opt_in_call_budget(trial, chatgpt_fake, fake_keyring, monkeypatch, fault, expected, reason, budget):
    from chatgpt_fake import call_events, sign_in, text_events
    from modelspell.chatgpt import ChatGPTAccounts

    example, path, run = trial
    fake = chatgpt_fake
    with ChatGPTAccounts("modelSpell trial", state_dir=path, storage="secure") as accounts:
        p = sign_in(fake, accounts)
    fake.responses = [
        text_events(), call_events(arguments='{"item":"wrong"}' if fault == "tool" else '{"item":"item-007"}'),
        text_events("not JSON" if fault == "json" else '{"item":"item-007","colour":"blue"}'),
        text_events("" if fault == "stream" else "Hello."), text_events("One two three."),
    ]
    if fault == "duplicate_arg":
        fake.responses[1] = call_events(arguments='{"item":"wrong","item":"item-007"}')
    if fault == "duplicate_answer":
        fake.responses[2] = text_events('{"item":"item-007","colour":"red","colour":"blue"}')
    if fault == "quota":
        fake.responses[3] = [*text_events()[:-1], {"type": "response.failed", "response": {
            "status": "failed", "error": {"code": "subscription_sharing_usage_limit_exceeded",
                                          "message": "private-sentinel"}}}]
    if fault == "race":
        # Preserve the request and its result while ensuring cancellation has lost the race.
        monkeypatch.setattr(example.CancelHandle, "cancel", lambda self: None)
    code, records, out = run("--verify-saved", "--profile-id", p.id, "--model", "gpt-test", "--allow-inference")
    assert (code, records[-1]["reason"]) == (expected, reason)
    if fault in {"duplicate_arg", "duplicate_answer"}:
        assert [records[-1]["steps"][step] for step in ("tools", "stream", "stop")] == [
            "failed", "not_run", "not_run"]
    posts = [r for r in fake.requests if r["path"] == "/v1/responses"]
    assert len(posts) == budget and all(r["json"]["model"] == "gpt-test" for r in posts)
    assert [r["path"] for r in fake.requests].count("/v1/models") == 1
    assert p.id not in out and "private-sentinel" not in out


@pytest.mark.parametrize("variant,expected", [
    ("deny", "consent_denied"), ("identity-only", "plan_permission_missing"),
    ("timeout", "sign_in_timeout"), ("cancel", "sign_in_cancelled"),
])
def test_auth_only_blocked_steps(trial, chatgpt_fake, monkeypatch, variant, expected):
    from chatgpt_fake import IDENTITY_SCOPE
    from modelspell.chatgpt import SignInAttempt

    _, _, run = trial
    wait = SignInAttempt.wait

    def browser(attempt):
        if variant == "cancel":
            return True
        if variant != "timeout":
            assert chatgpt_fake.browser(attempt, approve=variant != "deny", scope=IDENTITY_SCOPE)[0][0] == 200
        return True

    def finish(attempt):
        return wait(attempt, timeout=0.05)

    monkeypatch.setattr(SignInAttempt, "open_browser", browser)
    if variant == "timeout":
        monkeypatch.setattr(SignInAttempt, "wait", finish)
    elif variant == "cancel":
        def cancelled(attempt):
            from modelspell.chatgpt import ChatGPTAuthError
            attempt.cancel()
            raise ChatGPTAuthError(reason="sign_in_cancelled")
        monkeypatch.setattr(SignInAttempt, "wait", cancelled)
    code, rows, _ = run("--auth-only", "--storage", "session")
    assert code == 3 and rows[-1]["reason"] == expected
    assert rows[-1]["steps"]["catalog"] == "not_run"
    assert rows[-1]["steps"]["identity"] == ("passed" if variant == "identity-only" else "blocked")
    assert not any(r["path"].startswith("/v1/") for r in chatgpt_fake.requests)


@pytest.mark.parametrize("catalog, expected, step", [
    ({"models": []}, (3, "empty_catalog"), "catalog"),
    ({"models": "invalid"}, (1, "operation_failed"), "catalog"),
    ({"models": [{"slug": "other", "display_name": "Other", "visibility": "list"}]}, (3, "model_unlisted"), "plain"),
])
def test_saved_refuses_catalog_problems(trial, chatgpt_fake, fake_keyring, catalog, expected, step):
    from chatgpt_fake import sign_in
    from modelspell.chatgpt import ChatGPTAccounts

    _, path, run = trial
    with ChatGPTAccounts("modelSpell trial", state_dir=path, storage="secure") as accounts:
        profile = sign_in(chatgpt_fake, accounts)
    chatgpt_fake.catalog = catalog
    code, rows, _ = run("--verify-saved", "--profile-id", profile.id, "--model", "gpt-test", "--allow-inference")
    assert (code, rows[-1]["reason"]) == expected
    assert rows[-1]["steps"][step] == ("failed" if code == 1 else "blocked")
    assert [r["path"] for r in chatgpt_fake.requests if r["path"].startswith("/v1/")] == ["/v1/models"]


@pytest.mark.parametrize("mode", ["saved", "legacy"])
@pytest.mark.parametrize("slug_kind", ["bearer", "url", "whitespace"])
def test_catalog_rejects_unsafe_slugs(trial, chatgpt_fake, fake_keyring, mode, slug_kind):
    from chatgpt_fake import sign_in
    from modelspell.chatgpt import ChatGPTAccounts

    _, path, run = trial
    with ChatGPTAccounts("modelSpell trial", state_dir=path, storage="secure") as accounts:
        profile = sign_in(chatgpt_fake, accounts)
    bearer, = chatgpt_fake.access
    slug = {"bearer": bearer, "url": "https://example.invalid/private-sentinel", "whitespace": "  "}[slug_kind]
    chatgpt_fake.catalog["models"][0]["slug"] = slug
    args = ("--verify-saved", "--model", "gpt-test", "--allow-inference") if mode == "saved" else ("--model", "gpt-test")
    code, rows, output = run("--profile-id", profile.id, *args)
    assert code == 1 and rows[-1]["reason"] == "operation_failed"
    assert bearer not in output and "private-sentinel" not in output
    assert [r["path"] for r in chatgpt_fake.requests if r["path"].startswith("/v1/")] == ["/v1/models"]


@pytest.mark.parametrize("exchange", ["transport", "timeout", "refusal", "expiry", "earliest"])
def test_auth_only_exchange_failure_summary(trial, chatgpt_fake, monkeypatch, exchange):
    from modelspell import ConnectError, RequestTimeout, _plan
    from modelspell.chatgpt import SignInAttempt, TOKEN_URL

    _, _, run = trial
    fake = chatgpt_fake

    def browser(attempt):
        assert fake.browser(attempt)[0][0] == 200
        if exchange == "refusal":
            fake.codes.clear()
        return True

    def resolve(url):
        if url == TOKEN_URL and exchange in {"transport", "timeout"}:
            error_type = ConnectError if exchange == "transport" else RequestTimeout
            raise error_type("private-sentinel")
        return fake.resolve(url)

    if exchange == "expiry":
        fake.token_extra["expires_in"] = 10**400
    if exchange == "earliest":
        fake.token_extra["earliest_refresh_at"] = 10**400
    monkeypatch.setattr(SignInAttempt, "open_browser", browser)
    monkeypatch.setattr(_plan, "_resolve_url", resolve)
    code, rows, output = run("--auth-only", "--storage", "session")
    expected = {"transport": (3, "token_exchange_failed"), "timeout": (3, "token_exchange_failed"),
                "refusal": (1, "invalid_grant"),
                "expiry": (1, "token_response_invalid"), "earliest": (1, "token_response_invalid")}
    assert (code, rows[-1]["reason"]) == expected[exchange]
    assert rows[-1]["step"] == "summary" and "private-sentinel" not in output
    assert rows[-1]["steps"]["catalog"] == "not_run"
    assert not any(r["path"].startswith("/v1/") for r in fake.requests)


@pytest.mark.parametrize("fault", ["successor_expiry", "successor_earliest", "record_earliest", "record_expiry"])
def test_saved_rejects_bad_times_without_dispatch(trial, chatgpt_fake, fake_keyring, fault):
    from chatgpt_fake import sign_in
    from modelspell.chatgpt import ChatGPTAccounts

    _, path, run = trial
    fake = chatgpt_fake
    with ChatGPTAccounts("modelSpell trial", state_dir=path, storage="secure") as accounts:
        profile = sign_in(fake, accounts)
    (key, stored), = fake_keyring.records().items()
    stored["expires_at"] = time.time() - 20
    if fault == "record_earliest":
        stored["earliest_refresh_at"] = "private-sentinel"
    if fault == "record_expiry":
        stored["expires_at"] = 10**400
    if fault == "successor_expiry":
        fake.token_extra["expires_in"] = 10**400
    if fault == "successor_earliest":
        fake.token_extra["earliest_refresh_at"] = "private-sentinel"
    fake_keyring.data[key] = json.dumps(stored)

    rotates = fault.startswith("successor")
    for _ in range(2):
        code, rows, output = run("--verify-saved", "--profile-id", profile.id)
        assert code == 3 and rows[-1]["step"] == "summary"
        assert rows[-1]["reason"] == ("renewal_uncertain" if rotates else "reauthorization_required")
        assert "private-sentinel" not in output
    assert fake.refresh_count == int(rotates)
    assert not any(r["path"].startswith("/v1/") for r in fake.requests)


@pytest.mark.parametrize("offset, stage, expected", [
    (None, "not_run", {"time_recheck": "not_run"}),
    (True, "interrupted", {"time_recheck": "interrupted"}),
    (-3600, "rechecked", {"clock_offset_seconds": -3600, "time_recheck": "rechecked"}),
    (3601, "secret-sentinel", {}),
    (5.0, [], {}),
    ("secret-sentinel", None, {}),
])
def test_cli_timing_allowlist(trial, offset, stage, expected):
    from types import SimpleNamespace

    example, _, _ = trial
    assert example.timing_fields(SimpleNamespace(clock_offset_seconds=offset, time_recheck=stage)) == expected
    assert example.timing_fields(object()) == {}


def test_cli_preserves_timing_fields_after_failed_auth_only(trial, chatgpt_fake, monkeypatch):
    from modelspell.chatgpt import SignInAttempt

    fake = chatgpt_fake
    _, _, run = trial
    fake.id_overrides = {"nonce": "synthetic-wrong-nonce"}
    fake.token_server_time = int(time.time()) + 20
    monkeypatch.setattr(SignInAttempt, "open_browser", lambda attempt: fake.browser(attempt)[0][0] == 200)
    code, records, output = run("--auth-only", "--storage", "session")
    summary = records[-1]
    assert code == 1 and summary["diagnostic"] == "nonce_invalid"
    assert summary["time_recheck"] == "not_run" and 5 < summary["clock_offset_seconds"] <= 20
    assert "synthetic-wrong-nonce" not in output and "person@example.test" not in output
    assert not any(request["path"].startswith("/v1/") for request in fake.requests)


def test_trial_requires_cleanup_before_reauthorization(trial, chatgpt_fake, monkeypatch):
    from chatgpt_fake import sign_in
    from modelspell.chatgpt import ChatGPTAccounts

    example, state, run = trial
    with ChatGPTAccounts(example.APP_NAME, state_dir=state, storage="file") as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        path = state / "modelspell-chatgpt" / "credentials" / f"{profile.id}.json"
        path.chmod(0o644)
        assert not accounts.sign_out(profile).local_cleared
        path.chmod(0o600)
    chatgpt_fake.requests.clear()
    monkeypatch.setattr(ChatGPTAccounts, "start_sign_in", lambda *a, **kw: pytest.fail("unexpected authorization"))
    for flags, expected in [((), 1), (("--auth-only",), 3)]:
        code, rows, _ = run("--storage", "file", "--profile-id", profile.id, *flags)
        assert (code, rows[-1]["reason"]) == (expected, "incomplete_sign_out")
    assert not chatgpt_fake.requests


ALL = ("--verify-all", "--allow-inference", "--sign-out", "--storage")


def test_all_preflight(trial, chatgpt_fake, fake_keyring):
    _, path, run = trial
    fake_keyring.locked = True
    code, rows, _ = run(*ALL, "secure")
    assert code == 3 and rows[-1]["steps"]["secure_storage"] == "blocked"
    path.mkdir()
    (path / "existing").touch()
    assert run(*ALL, "file")[0] == 3
    assert not chatgpt_fake.requests


@pytest.mark.parametrize("storage", ["file", "secure"])
def test_logout_child_failure_preserves_restart_results(trial, monkeypatch, storage):
    cli, _, run = trial

    def run_phase(phase, directory, storage, state):
        if phase == "login":
            state["id"] = "synthetic"
        elif phase == "exercise":
            state["steps"].update(login_restart="passed", model_restart="passed", remote_revocation="passed")
        else:
            raise cli.TrialOutcome("failed", "child_failed")
        return state

    monkeypatch.setattr(cli, "check_secure_storage", lambda: None)
    monkeypatch.setattr(cli, "run_phase", run_phase)
    code, rows, _ = run(*ALL, storage)
    steps = rows[-1]["steps"]
    assert code == 1 and steps["logout_restart"] == "failed"
    assert steps["login_restart"] == steps["model_restart"] == steps["remote_revocation"] == "passed"


def test_partial_stream_failure_is_not_provider_block(trial, monkeypatch):
    cli, _, _ = trial

    def interrupted(endpoint, model, prompt, on_text):
        on_text("partial")
        raise cli.ChatGPTRequestError(reason="temporarily_unavailable", partial=object())

    monkeypatch.setattr(cli, "complete", interrupted)
    monkeypatch.setattr(cli, "stop_exercise", lambda *_: {"stop": "completed_before_cancel"})
    monkeypatch.setattr(cli, "tool_round_trip", lambda *_: {"json_ok": True, "second_turn_clean": True})
    steps = {}
    assert cli.exercise_models(None, ["test-model"], steps) == {"test-model": "failed"}
    assert steps["stream"] == steps["subscription_inference"] == "failed"
    assert cli.safe_error(cli.ChatGPTRequestError(reason="temporarily_unavailable"))[0] == "blocked"
    cancelled = cli.Cancelled("stopped")
    cancelled.partial = object()
    assert cli.safe_error(cancelled)[0] == "blocked"


def _offline_phase(base, store, handoff, fault, phase, directory, storage, state, pipe):
    from chatgpt_fake import FakeKeyring, install_keyring
    from examples import chatgpt_plan as cli
    from modelspell import _plan
    from urllib.parse import urlsplit
    _plan._resolve_url = lambda url: base + urlsplit(url).path
    install_keyring(None, FakeKeyring(store))
    def browser(url):
        assert phase == 'login'
        handoff.send(url)
        return True
    webbrowser.open = browser
    if fault == "restore" and phase == "exercise":
        cli.ChatGPTAccounts.restore_connection = lambda self, expected: None
    cli.trial_phase(phase, directory, storage, state, pipe)


@pytest.mark.parametrize('storage, fault', [('file', None), ('secure', None), ('file', 'single'),
                                            ('file', 'empty'), ('file', 'second_invalid'),
                                            ('file', 'revoke'), ('file', 'stream'), ('file', 'restore')])
def test_all_restarts(trial, chatgpt_fake, monkeypatch, storage, fault):
    from functools import partial
    from chatgpt_fake import text_events, call_events
    cli, path, run = trial
    fake = chatgpt_fake
    for key in list(os.environ):
        if 'proxy' in key.lower():
            monkeypatch.delenv(key)
    monkeypatch.setattr(cli, 'check_secure_storage', lambda: None)
    from threading import Thread
    from types import SimpleNamespace
    reader, writer = cli.multiprocessing.Pipe(False)
    def approve():
        if reader.poll(8):
            fake.browser(SimpleNamespace(authorization_url=reader.recv()))
    Thread(target=approve, daemon=True).start()
    monkeypatch.setattr(cli, 'trial_phase', partial(_offline_phase, fake.base, str(path.parent / 'store'), writer, fault))
    fake.responses = [text_events('' if fault == 'stream' else 'Hello')]
    if fault == 'empty':
        fake.catalog['models'] = []
    elif fault != 'single':
        fake.catalog['models'].append(dict(fake.catalog['models'][0], slug='another-model'))
        fake.responses.append(text_events('' if fault == 'second_invalid' else 'Hello', model='another-model'))
    fake.responses += [text_events(), call_events(arguments='{"item":"item-007"}'),
                       text_events('{"item":"item-007","colour":"blue"}')]
    if fault == 'revoke':
        fake.revoke_status = 500
    code, rows, output = run(*ALL, storage)
    steps = rows[-1]['steps']
    assert steps['logout_restart'] == 'passed', output
    results = rows[-1]['model_results']
    if fault == 'empty':
        assert code == 3 and steps['subscription_inference'] == 'blocked'
        assert not results and not any(r['path'] == '/v1/responses' for r in fake.requests)
        return
    assert results['gpt-test'] == ('failed' if fault == 'stream' else 'passed')
    if fault == 'single':
        assert len(results) == 1 and rows[-1]['additional_model'] == 'not_run'
    else:
        assert results['another-model'] == rows[-1]['additional_model'] == (
            'failed' if fault == 'second_invalid' else 'passed')
    assert steps['login_restart'] == steps['tools'] == steps['stop'] == 'passed'
    assert steps['model_restart'] == ('failed' if fault == 'restore' else 'passed')
    assert steps['subscription_inference'] == ('failed' if fault in ('stream', 'second_invalid') else 'passed')
    assert steps['remote_revocation'] == ('inconclusive' if fault == 'revoke' else 'passed')
    assert steps['secure_storage'] == ('passed' if storage == 'secure' else 'not_run')
    assert code == {None: 0, 'single': 0, 'stream': 1, 'restore': 1, 'second_invalid': 1}.get(fault, 3)
    assert len(set(fake.revoked)) == 1


def test_distinct_catalog_ids_in_order(trial):
    from types import SimpleNamespace
    cli, _, _ = trial
    ids = ['astra', 'astra', 'other', 'third']
    assert cli.representatives(SimpleNamespace(id=value) for value in ids) == ['astra', 'other']
