"""ChatGPT plan sign-in, storage, renewal and sign-out (0.4.2 A04–A11, A20).

Uses real loopback listeners, generated RSA keys and the synthetic server in chatgpt_fake.py.
"""
import json
import os
import threading
import time
import urllib.parse

import pytest

from conftest import require_chatgpt_extra

from modelspell import Cancelled, CancelHandle, ConfigError, Endpoint, complete, list_models  # noqa: E402


def _fakes():
    require_chatgpt_extra()
    import chatgpt_fake
    return chatgpt_fake


def _query(attempt):
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(attempt.authorization_url).query))


def _record(fake_keyring, accounts, profile):
    (value,) = [v for k, v in fake_keyring.records().items() if k.endswith("|" + profile.id)]
    return value


def _set_record(fake_keyring, accounts, profile, **changes):
    key = next(k for k in fake_keyring.data if k.endswith("|" + profile.id))
    record = json.loads(fake_keyring.data[key])
    record.update(changes)
    fake_keyring.data[key] = json.dumps(record)


def _expire(fake_keyring, accounts, profile):
    _set_record(fake_keyring, accounts, profile, expires_at=time.time() - 10)


def _token_posts(fake, grant):
    return [r for r in fake.requests if r["path"] == "/api/accounts/oauth/token"
            and r.get("form", {}).get("grant_type") == grant]


def _inference_posts(fake):
    return [r for r in fake.requests if r["path"].startswith("/v1/")]


# --- A04: attempts, callbacks, registration ---------------------------------------------------------

def test_new_and_returning_attempt_request_fields(chatgpt_fake, accounts, fake_keyring):
    F = _fakes()
    attempt = accounts.start_sign_in(label="Work")
    q = _query(attempt)
    assert attempt.authorization_url.startswith("https://auth.openai.com/api/accounts/authorize?")
    assert q["client_id"] == "dynamic_agent_client" and q["agent_name_hint"] == "agentSpell"
    assert q["response_type"] == "code" and q["code_challenge_method"] == "S256"
    assert q["scope"] == "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
    assert q["resource"] == "https://api.openai.com/v1" and q["ext_agent_host_id"].startswith("urn:uuid:")
    assert q["redirect_uri"].startswith("http://127.0.0.1:") and q["redirect_uri"].endswith("/auth/callback")
    assert "prompt" not in q and "id_token_hint" not in q and len(q["state"]) >= 32 and len(q["nonce"]) >= 32
    assert "authorization_url" not in repr(attempt) and q["state"] not in repr(attempt)
    (status, _), _ = chatgpt_fake.browser(attempt)
    assert status == 200
    profile = attempt.wait(timeout=10)
    meta = json.loads((accounts._root / "registrations" / f"{profile.id}.json").read_text())
    assert meta["client_id"].startswith("oaiapp_synthetic") and meta["label"] == "Work"

    again = accounts.start_sign_in(profile=profile)
    q2 = _query(again)
    assert q2["client_id"] == meta["client_id"] and "agent_name_hint" not in q2
    assert q2["ext_agent_host_id"] == q["ext_agent_host_id"] and q2["id_token_hint"]
    assert q2["state"] != q["state"] and q2["nonce"] != q["nonce"] and q2["code_challenge"] != q["code_challenge"]
    assert urllib.parse.urlsplit(q2["redirect_uri"]).path == "/auth/callback"
    (status, _), _ = chatgpt_fake.browser(again, client_id=None)  # a returning callback may omit client_id
    second = again.wait(timeout=10)
    assert second.id == profile.id and second._generation == profile._generation + 1
    assert accounts.status(second).credential_state == "ready"


def test_host_id_persists_across_managers(chatgpt_fake, fake_keyring, tmp_path):
    from modelspell.chatgpt import ChatGPTAccounts
    with ChatGPTAccounts("agentSpell", state_dir=tmp_path / "s", storage="secure") as one:
        host = one._host_id
    with ChatGPTAccounts("agentSpell", state_dir=tmp_path / "s", storage="secure") as two:
        assert two._host_id == host
    with pytest.raises(ConfigError, match="belongs to application"):
        ChatGPTAccounts("otherApp", state_dir=tmp_path / "s")
    assert oct(os.stat(tmp_path / "s" / "modelspell-chatgpt").st_mode & 0o777) == "0o700"
    with pytest.raises(ConfigError, match="absolute"):
        ChatGPTAccounts("agentSpell", state_dir="relative/dir")


def test_issued_client_persisted_before_exchange(chatgpt_fake, accounts):
    attempt = accounts.start_sign_in()
    _, query = chatgpt_fake.browser(attempt)
    chatgpt_fake.codes.clear()  # the exchange will be refused
    from modelspell.chatgpt import ChatGPTAuthError
    with pytest.raises(ChatGPTAuthError) as info:
        attempt.wait(timeout=10)
    assert info.value.reason == "invalid_grant"
    (profile,) = accounts.list_profiles()
    meta = json.loads((accounts._root / "registrations" / f"{profile.id}.json").read_text())
    assert meta["client_id"].startswith("oaiapp_synthetic") and meta["generation"] == 0 and meta["subject"] is None
    assert accounts.status(profile).credential_state == "signed_out"
    retry = accounts.start_sign_in(profile=profile)
    assert _query(retry)["client_id"] == meta["client_id"]
    chatgpt_fake.browser(retry, client_id=None)
    assert accounts.status(retry.wait(timeout=10)).credential_state == "ready"


def test_browser_failure_leaves_attempt_usable(chatgpt_fake, accounts, monkeypatch):
    import webbrowser

    def broken(url):
        raise webbrowser.Error("no browser")

    monkeypatch.setattr(webbrowser, "open", broken)
    attempt = accounts.start_sign_in()
    assert attempt.open_browser() is False and attempt.state == "pending"
    chatgpt_fake.browser(attempt)
    assert attempt.wait(timeout=10)


def test_denial_cancel_timeout_expiry_and_replay(chatgpt_fake, accounts, plan_profile, monkeypatch):
    F = _fakes()
    from modelspell import chatgpt
    from modelspell.chatgpt import ChatGPTAuthError
    denied = accounts.start_sign_in(profile=plan_profile)
    (status, text), _ = chatgpt_fake.browser(denied, approve=False)
    with pytest.raises(ChatGPTAuthError) as info:
        denied.wait(timeout=10)
    assert info.value.reason == "consent_denied"
    assert accounts.status(plan_profile).credential_state == "ready"  # prior binding intact

    cancelled = accounts.start_sign_in()
    cancelled_query = _query(cancelled)
    cancelled.cancel()
    cancelled.cancel()  # idempotent
    assert not cancelled.authorization_url
    _assert_refused(lambda: (F.get_local(cancelled_query["redirect_uri"], {
        "state": cancelled_query["state"], "code": "stale"}), None))
    with pytest.raises(ChatGPTAuthError) as info:
        cancelled.wait(timeout=1)
    assert info.value.reason in ("sign_in_cancelled", "sign_in_finished")

    handle = CancelHandle()
    by_handle = accounts.start_sign_in()
    threading.Timer(0.2, handle.cancel).start()
    with pytest.raises(Cancelled) as info:
        by_handle.wait(timeout=10, cancel=handle)
    assert info.value.sent is False

    slow = accounts.start_sign_in()
    with pytest.raises(ChatGPTAuthError) as info:
        slow.wait(timeout=0.2)
    assert info.value.reason == "sign_in_timeout"

    monkeypatch.setattr(chatgpt, "ATTEMPT_LIFETIME", 0.3)
    expiring = accounts.start_sign_in()
    with pytest.raises(ChatGPTAuthError) as info:
        expiring.wait(timeout=10)
    assert info.value.reason == "sign_in_expired" and expiring.state == "expired"

    monkeypatch.setattr(chatgpt, "ATTEMPT_LIFETIME", 300.0)
    fresh = accounts.start_sign_in(profile=plan_profile)
    (status, _), query = chatgpt_fake.browser(fresh, client_id=None)
    profile = fresh.wait(timeout=10)
    generation = profile._generation
    replay_params = {"code": "code-replayed", "state": query["state"]}
    _assert_refused(lambda: (F.get_local(query["redirect_uri"], replay_params), None))  # closed after completion
    assert accounts.list_profiles()[0]._generation == generation


def test_callback_validation_before_consuming(chatgpt_fake, accounts):
    F = _fakes()
    attempt = accounts.start_sign_in()
    q = _query(attempt)
    redirect = q["redirect_uri"]
    assert F.get_local(redirect.replace("/auth/callback", "/other"), {"state": q["state"]})[0] == 404
    assert F.get_local(redirect, {"state": "wrong", "code": "x", "client_id": "oaiapp_a"})[0] == 400
    assert F.get_local(redirect, [("state", q["state"]), ("state", q["state"]), ("code", "x")])[0] == 400
    assert F.get_local(redirect, [("state", q["state"]), ("code", "a"), ("code", "b")])[0] == 400
    assert F.get_local(redirect, {"state": q["state"], "code": "x"}, host="evil.test")[0] == 400
    assert attempt.state == "pending"  # none of those consumed the transaction
    chatgpt_fake.browser(attempt)
    assert attempt.wait(timeout=10)


@pytest.mark.parametrize("params,reason", [
    (lambda q: {"state": q["state"], "code": "c", "error": "access_denied", "client_id": "oaiapp_x"}, "invalid_callback"),
    (lambda q: {"state": q["state"], "client_id": "oaiapp_x"}, "invalid_callback"),
    (lambda q: {"state": q["state"], "code": "c"}, "invalid_callback"),
    (lambda q: {"state": q["state"], "code": "c", "client_id": "dynamic_agent_client"}, "invalid_callback"),
])
def test_consumed_bad_callbacks_never_exchange(chatgpt_fake, accounts, params, reason):
    from modelspell.chatgpt import ChatGPTAuthError
    attempt = accounts.start_sign_in()
    q = _query(attempt)
    (status, _), _ = chatgpt_fake.browser(attempt, params=params(q))
    with pytest.raises(ChatGPTAuthError) as info:
        attempt.wait(timeout=10)
    assert info.value.reason == reason
    assert not _token_posts(chatgpt_fake, "authorization_code") and accounts.list_profiles() == ()


def test_returning_callback_with_changed_client_refused(chatgpt_fake, accounts, plan_profile):
    from modelspell.chatgpt import ChatGPTAuthError
    attempt = accounts.start_sign_in(profile=plan_profile)
    chatgpt_fake.browser(attempt, client_id="oaiapp_someone_else")
    with pytest.raises(ChatGPTAuthError) as info:
        attempt.wait(timeout=10)
    assert info.value.reason == "invalid_callback"
    assert accounts.status(plan_profile).credential_state == "ready"


# --- A05: identity validation ---------------------------------------------------------------------

@pytest.mark.filterwarnings("ignore:The RSA key is")  # the small_key case, deliberately
@pytest.mark.parametrize("change", [
    {"iss": "https://evil.test"}, {"aud": "oaiapp_other"}, {"exp": 1}, {"nonce": "wrong"}, {"sub": ""},
    {"iat": int(time.time()) + 3600}, {"sid": ""}, "bad_signature", "alg_none", "alg_hs256", "small_key"])
def test_identity_validation_rejects_bad_tokens(chatgpt_fake, accounts, plan_profile, change):
    from cryptography.hazmat.primitives.asymmetric import rsa

    from modelspell.chatgpt import ChatGPTAuthError
    if change == "bad_signature":
        chatgpt_fake.signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    elif change == "alg_none":
        chatgpt_fake.signing_alg = "none"
    elif change == "alg_hs256":
        chatgpt_fake.signing_alg = "HS256"
    elif change == "small_key":
        small = rsa.generate_private_key(public_exponent=65537, key_size=1024)
        F = _fakes()
        numbers = small.public_key().public_numbers()
        chatgpt_fake.jwks["keys"][0].update(n=F._b64(numbers.n), e=F._b64(numbers.e))
        chatgpt_fake.signing_key = small
    else:
        chatgpt_fake.id_overrides = change
    before = len(_inference_posts(chatgpt_fake))
    for profile in (None, plan_profile):
        attempt = accounts.start_sign_in(profile=profile)
        chatgpt_fake.browser(attempt, client_id="issue" if profile is None else None)
        with pytest.raises(ChatGPTAuthError) as info:
            attempt.wait(timeout=10)
        assert info.value.reason == "identity_invalid", change
    assert accounts.status(plan_profile).credential_state == "ready"
    assert [p.id for p in accounts.list_profiles() if accounts.status(p).signed_in] == [plan_profile.id]
    assert len(_inference_posts(chatgpt_fake)) == before


def test_discovery_must_name_openai_endpoints(chatgpt_fake, accounts):
    from modelspell.chatgpt import ChatGPTAuthError
    chatgpt_fake.discovery["jwks_uri"] = "https://evil.test/jwks.json"
    attempt = accounts.start_sign_in()
    chatgpt_fake.browser(attempt)
    with pytest.raises(ChatGPTAuthError) as info:
        attempt.wait(timeout=10)
    assert info.value.reason == "discovery_invalid"
    assert not any("evil" in d for d in chatgpt_fake.destinations)


# --- A06: identity-only grant and consent ------------------------------------------------------------

def test_identity_only_then_explicit_consent(chatgpt_fake, accounts):
    F = _fakes()
    from modelspell.chatgpt import ChatGPTAuthError
    profile = F.sign_in(chatgpt_fake, accounts, scope=F.IDENTITY_SCOPE)
    status = accounts.status(profile)
    assert status.signed_in and not status.plan_access_granted and status.credential_state == "identity_only"
    endpoint = Endpoint(kind="chatgpt_plan", profile=profile)
    for call in (lambda: list_models(endpoint), lambda: complete(endpoint, "gpt-test", "hi")):
        with pytest.raises(ChatGPTAuthError) as info:
            call()
        assert info.value.reason == "plan_permission_missing"
    assert not _inference_posts(chatgpt_fake)
    ordinary = accounts.start_sign_in(profile=profile)
    assert "prompt" not in _query(ordinary)
    ordinary.cancel()
    consent = accounts.start_sign_in(profile=profile, reconsent=True)
    assert _query(consent)["prompt"] == "consent"
    chatgpt_fake.browser(consent, client_id=None)
    granted = consent.wait(timeout=10)
    assert accounts.status(granted).plan_access_granted
    assert list_models(Endpoint(kind="chatgpt_plan", profile=granted))[0].id == "gpt-test"


def test_reduced_refresh_grant_takes_effect(chatgpt_fake, accounts, fake_keyring, plan_profile):
    from modelspell.chatgpt import ChatGPTAuthError
    chatgpt_fake.refresh_scope = "openid profile email offline_access"
    _expire(fake_keyring, accounts, plan_profile)
    with pytest.raises(ChatGPTAuthError) as info:
        complete(Endpoint(kind="chatgpt_plan", profile=plan_profile), "gpt-test", "hi")
    assert info.value.reason == "plan_permission_missing"
    assert accounts.status(plan_profile).credential_state == "identity_only"
    assert not _inference_posts(chatgpt_fake)


def test_refresh_without_scope_preserves_grant(chatgpt_fake, accounts, fake_keyring, plan_profile):
    _expire(fake_keyring, accounts, plan_profile)
    old = _record(fake_keyring, accounts, plan_profile)
    assert complete(Endpoint(kind="chatgpt_plan", profile=plan_profile), "gpt-test", "hi").text == "Hello."
    new = _record(fake_keyring, accounts, plan_profile)
    assert new["scope"] == old["scope"] and new["refresh_token"] != old["refresh_token"]
    assert new["version"] == old["version"] + 1 and chatgpt_fake.refresh_count == 1
    form = _token_posts(chatgpt_fake, "refresh_token")[0]["form"]
    assert set(form) == {"grant_type", "refresh_token", "resource", "client_id"}
    assert form["client_id"] == old["client_id"] != "dynamic_agent_client"


# --- A07: separate registrations --------------------------------------------------------------------

def test_two_same_email_registrations_stay_separate(chatgpt_fake, accounts, fake_keyring, tmp_path):
    F = _fakes()
    from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError
    a = F.sign_in(chatgpt_fake, accounts, sub="user-a", label="Personal")
    b = F.sign_in(chatgpt_fake, accounts, sub="user-b", label="Work")
    assert a.id != b.id and [p.id for p in accounts.list_profiles()] == [a.id, b.id]
    ra, rb = _record(fake_keyring, accounts, a), _record(fake_keyring, accounts, b)
    assert ra["client_id"] != rb["client_id"] and ra["access_token"] != rb["access_token"]
    complete(Endpoint(kind="chatgpt_plan", profile=b), "gpt-test", "hi")
    assert _inference_posts(chatgpt_fake)[-1]["headers"]["authorization"] == f"Bearer {rb['access_token']}"
    assert accounts.status(a).label == "Personal" and accounts.status(b).label == "Work"

    wrong = accounts.start_sign_in(profile=a)  # the browser signs in as the other account
    chatgpt_fake.browser(wrong, sub="user-b", client_id=None)
    with pytest.raises(ChatGPTAuthError) as info:
        wrong.wait(timeout=10)
    assert info.value.reason == "identity_mismatch"
    assert _record(fake_keyring, accounts, a) == ra and accounts.status(a).credential_state == "ready"

    with ChatGPTAccounts("agentSpell", state_dir=tmp_path / "other", storage="secure") as other:
        with pytest.raises(ConfigError, match="this ChatGPTAccounts manager"):
            other.status(a)
        with pytest.raises(ConfigError):
            other.sign_out(a)


# --- A08: storage modes ------------------------------------------------------------------------------

def test_secure_storage_refuses_unqualified_backends(chatgpt_fake, tmp_path, monkeypatch):
    require_chatgpt_extra()
    import keyring.backends.fail
    import keyring.backends.null

    from modelspell import chatgpt
    from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError
    for backend in (None, keyring.backends.null.Keyring(), keyring.backends.fail.Keyring()):
        monkeypatch.setattr(chatgpt, "_open_secret_service", lambda b=backend: b)
        with pytest.raises(ChatGPTAuthError) as info:
            ChatGPTAccounts("agentSpell", state_dir=tmp_path / "s", storage="secure")
        assert info.value.reason == "secure_storage_unavailable"


def test_locked_secure_store_fails_safely(chatgpt_fake, accounts, fake_keyring, plan_profile):
    from modelspell.chatgpt import ChatGPTAuthError
    fake_keyring.locked = True
    with pytest.raises(ChatGPTAuthError) as info:
        accounts.start_sign_in()
    assert info.value.reason == "secure_storage_unavailable"
    assert accounts.status(plan_profile).credential_state == "secure_storage_unavailable"
    with pytest.raises(ChatGPTAuthError) as info:
        complete(Endpoint(kind="chatgpt_plan", profile=plan_profile), "gpt-test", "hi")
    assert info.value.reason == "secure_storage_unavailable" and not _inference_posts(chatgpt_fake)


def test_session_mode_writes_no_secrets_and_forgets_on_restart(chatgpt_fake, fake_keyring, tmp_path):
    F = _fakes()
    from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError
    state = tmp_path / "state"
    with ChatGPTAccounts("agentSpell", state_dir=state, storage="secure") as secure:
        secure_profile = F.sign_in(chatgpt_fake, secure, sub="user-secure")
    calls = len(fake_keyring.calls)
    with ChatGPTAccounts("agentSpell", state_dir=state, storage="session") as session:
        assert session.list_profiles() == ()  # never loads the persistent registration
        profile = F.sign_in(chatgpt_fake, session, sub="user-session")
        assert session.status(profile).storage == "session"
        assert complete(Endpoint(kind="chatgpt_plan", profile=profile), "gpt-test", "hi").text == "Hello."
        with pytest.raises(ConfigError):
            session.start_sign_in(profile=secure_profile)
    assert len(fake_keyring.calls) == calls  # session mode never touched the keyring
    secrets_seen = set(chatgpt_fake.access) | set(chatgpt_fake.refresh)
    for path in state.rglob("*"):
        if path.is_file():
            text = path.read_text()
            assert not any(s in text for s in secrets_seen), path
            assert "eyJ" not in text, path  # no JWT
    with ChatGPTAccounts("agentSpell", state_dir=state, storage="session") as restarted:
        (again,) = restarted.list_profiles()
        assert restarted.status(again).credential_state == "signed_out"
        with pytest.raises(ChatGPTAuthError) as info:
            complete(Endpoint(kind="chatgpt_plan", profile=again), "gpt-test", "hi")
        assert info.value.reason == "signed_out"


def test_closed_manager_handles_cannot_dispatch(chatgpt_fake, accounts, plan_profile):
    from modelspell.chatgpt import ChatGPTAuthError
    endpoint = Endpoint(kind="chatgpt_plan", profile=plan_profile)
    accounts.close()
    with pytest.raises(ChatGPTAuthError) as info:
        complete(endpoint, "gpt-test", "hi")
    assert info.value.reason == "manager_closed" and not _inference_posts(chatgpt_fake)


def test_unknown_record_schema_fails_closed(chatgpt_fake, accounts, fake_keyring, plan_profile):
    from modelspell.chatgpt import ChatGPTAuthError
    key = next(k for k in fake_keyring.data if k.endswith(plan_profile.id))
    fake_keyring.data[key] = json.dumps({"schema": 99, "anything": True})
    raw = fake_keyring.data[key]
    with pytest.raises(ChatGPTAuthError) as info:
        complete(Endpoint(kind="chatgpt_plan", profile=plan_profile), "gpt-test", "hi")
    assert info.value.reason == "reauthorization_required" and fake_keyring.data[key] == raw


# --- A09: contention ----------------------------------------------------------------------------------

def test_thread_contention_rotates_once(chatgpt_fake, accounts, fake_keyring, plan_profile):
    _expire(fake_keyring, accounts, plan_profile)
    chatgpt_fake.refresh_delay = 0.3
    endpoint = Endpoint(kind="chatgpt_plan", profile=plan_profile)
    results, errors = [], []

    def worker():
        try:
            results.append(list_models(endpoint)[0].id)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert not errors and results == ["gpt-test"] * 6
    assert chatgpt_fake.refresh_count == 1 and len(_token_posts(chatgpt_fake, "refresh_token")) == 1
    bearers = {r["headers"]["authorization"] for r in _inference_posts(chatgpt_fake)}
    assert bearers == {f"Bearer {_record(fake_keyring, accounts, plan_profile)['access_token']}"}


def test_different_profiles_do_not_share_rotation(chatgpt_fake, accounts, fake_keyring):
    F = _fakes()
    a = F.sign_in(chatgpt_fake, accounts, sub="user-a")
    b = F.sign_in(chatgpt_fake, accounts, sub="user-b")
    for p in (a, b):
        _expire(fake_keyring, accounts, p)
    chatgpt_fake.refresh_delay = 0.3
    threads = [threading.Thread(target=list_models, args=(Endpoint(kind="chatgpt_plan", profile=p),)) for p in (a, b)]
    started = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert chatgpt_fake.refresh_count == 2 and time.monotonic() - started < 2.0  # in parallel, not serialized
    assert _record(fake_keyring, accounts, a)["access_token"] != _record(fake_keyring, accounts, b)["access_token"]


_CHILD = r"""
import json, sys, time
sys.path.insert(0, sys.argv[1])
import chatgpt_fake as F
import modelspell._plan as plan
from modelspell import Endpoint, list_models
from modelspell.chatgpt import ChatGPTAccounts
base = sys.argv[3]
plan._resolve_url = lambda url: base + url.split(".com", 1)[1]
F.install_keyring(None, F.FakeKeyring(sys.argv[4]))
with ChatGPTAccounts("agentSpell", state_dir=sys.argv[2]) as accounts:
    (profile,) = accounts.list_profiles()
    while time.time() < float(sys.argv[5]):
        time.sleep(0.005)
    print(json.dumps([m.id for m in list_models(Endpoint(kind="chatgpt_plan", profile=profile))]))
"""


def test_process_contention_rotates_once(chatgpt_fake, tmp_path, monkeypatch):
    import subprocess
    import sys
    F = _fakes()
    from modelspell.chatgpt import ChatGPTAccounts
    store = tmp_path / "keyring.json"
    backend = F.FakeKeyring(str(store))
    F.install_keyring(monkeypatch, backend)
    state = tmp_path / "state"
    with ChatGPTAccounts("agentSpell", state_dir=state, storage="secure") as accounts:
        profile = F.sign_in(chatgpt_fake, accounts)
        key = next(k for k in backend.records() if k.endswith(profile.id))
        data = json.loads(store.read_text())
        record = json.loads(data[key])
        record["expires_at"] = time.time() - 10
        data[key] = json.dumps(record)
        store.write_text(json.dumps(data))
    chatgpt_fake.refresh_delay = 0.5
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    start_at = str(time.time() + 1.5)
    tests_dir = os.path.dirname(__file__)
    procs = [subprocess.Popen([sys.executable, "-c", _CHILD, tests_dir, str(state), chatgpt_fake.base, str(store),
                               start_at], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
             for _ in range(3)]
    outs = [p.communicate(timeout=60) for p in procs]
    assert all(p.returncode == 0 for p in procs), [o[1][-800:] for o in outs]
    assert all(json.loads(o[0]) == ["gpt-test"] for o in outs)
    assert chatgpt_fake.refresh_count == 1 and len(_token_posts(chatgpt_fake, "refresh_token")) == 1
    final = json.loads(json.loads(store.read_text())[key])
    bearers = {r["headers"]["authorization"] for r in chatgpt_fake.requests if r["path"] == "/v1/models"}
    assert bearers == {f"Bearer {final['access_token']}"}


# --- A10: rotation failures and races ----------------------------------------------------------------

def test_ambiguous_rotation_never_replays_old_token(chatgpt_fake, accounts, fake_keyring, plan_profile):
    from modelspell.chatgpt import ChatGPTAuthError
    endpoint = Endpoint(kind="chatgpt_plan", profile=plan_profile)
    _expire(fake_keyring, accounts, plan_profile)
    chatgpt_fake.refresh_override = lambda form: (200, b"{not json")
    with pytest.raises(ChatGPTAuthError) as info:
        complete(endpoint, "gpt-test", "hi")
    assert info.value.reason == "renewal_uncertain"
    assert _record(fake_keyring, accounts, plan_profile)["renewal_in_progress"] is True
    posts = len(_token_posts(chatgpt_fake, "refresh_token"))
    with pytest.raises(ChatGPTAuthError) as info:
        complete(endpoint, "gpt-test", "hi")
    assert info.value.reason == "renewal_uncertain"
    assert len(_token_posts(chatgpt_fake, "refresh_token")) == posts and not _inference_posts(chatgpt_fake)
    assert accounts.status(plan_profile).credential_state == "renewal_uncertain"


def test_temporary_and_terminal_refresh_failures(chatgpt_fake, accounts, fake_keyring, plan_profile, monkeypatch):
    from modelspell import _plan
    from modelspell.chatgpt import ChatGPTAuthError
    endpoint = Endpoint(kind="chatgpt_plan", profile=plan_profile)
    _expire(fake_keyring, accounts, plan_profile)
    before = _record(fake_keyring, accounts, plan_profile)
    real = _plan._resolve_url
    monkeypatch.setattr(_plan, "_resolve_url", lambda url: "http://127.0.0.1:9/x" if "oauth/token" in url else real(url))
    with pytest.raises(ChatGPTAuthError) as info:
        complete(endpoint, "gpt-test", "hi")
    assert info.value.reason == "renewal_temporarily_unavailable"  # proven not sent
    assert _record(fake_keyring, accounts, plan_profile) == before
    monkeypatch.setattr(_plan, "_resolve_url", real)

    chatgpt_fake.refresh_override = lambda form: (400, {"error": "refresh_token_reused"})
    with pytest.raises(ChatGPTAuthError) as info:
        complete(endpoint, "gpt-test", "hi")
    assert info.value.reason == "reauthorization_required"
    after = _record(fake_keyring, accounts, plan_profile)
    assert after["unusable"] and after["refresh_token"] is None and after["access_token"] is None
    assert accounts.status(plan_profile).credential_state == "reauthorization_required"
    assert not _inference_posts(chatgpt_fake)
    chatgpt_fake.refresh_override = None
    again = accounts.start_sign_in(profile=plan_profile)  # reauthorize the existing registration
    chatgpt_fake.browser(again, client_id=None)
    assert accounts.status(again.wait(timeout=10)).credential_state == "ready"


@pytest.mark.parametrize("revocation, count", [("success", 1), ("unavailable", 2), ("missing", 0),
                                              ("reopen", 0), ("retry_cleanup", 1), ("reauthorize", 0)])
def test_storage_failure_after_rotation_is_quarantined(
        chatgpt_fake, accounts, fake_keyring, plan_profile, monkeypatch, revocation, count):
    from modelspell.chatgpt import ChatGPTAuthError
    fake = chatgpt_fake
    before = _record(fake_keyring, accounts, plan_profile)
    issue = fake._token
    successor = []

    def rotate(form):
        status, payload = issue(form)
        if form["grant_type"] == "refresh_token":
            if revocation == "missing":
                payload.pop("refresh_token")
            successor.append(payload.get("refresh_token"))
        return status, payload

    monkeypatch.setattr(fake, "_token", rotate)
    _expire(fake_keyring, accounts, plan_profile)
    real_set = fake_keyring.set_password
    writes = 0

    def flaky(service, user, value):
        nonlocal writes
        writes += 1
        if writes >= 2:  # the in-progress mark succeeds; the successor write fails
            raise RuntimeError("synthetic write failure")
        return real_set(service, user, value)

    monkeypatch.setattr(fake_keyring, "set_password", flaky)
    with pytest.raises(ChatGPTAuthError) as info:
        complete(Endpoint(kind="chatgpt_plan", profile=plan_profile), "gpt-test", "hi")
    assert info.value.reason == "renewal_persist_failed" and not _inference_posts(chatgpt_fake)
    assert accounts._quarantine == {plan_profile.id: (plan_profile._generation, successor[0])}
    assert accounts.status(plan_profile).credential_state == "renewal_uncertain"
    with pytest.raises(ChatGPTAuthError) as replay:
        list_models(Endpoint(kind="chatgpt_plan", profile=plan_profile))
    assert replay.value.reason == "renewal_uncertain"
    assert len(_token_posts(fake, "refresh_token")) == 1 and not _inference_posts(fake)
    if revocation == "unavailable":
        fake.revoke_status = 503
    if revocation == "reopen":
        from modelspell.chatgpt import ChatGPTAccounts
        app, state = accounts._app_name, accounts._root.parent
        accounts.close()
        assert not accounts._quarantine
        with ChatGPTAccounts(app, state_dir=state) as reopened:
            (selected,) = reopened.list_profiles()
            assert reopened.status(selected).credential_state == "renewal_uncertain"
            outcome = reopened.sign_out(selected)
    elif revocation == "reauthorize":
        monkeypatch.setattr(fake_keyring, "set_password", real_set)
        newer = _fakes().sign_in(fake, accounts, profile=plan_profile)
        assert newer._generation > plan_profile._generation and not accounts._quarantine
        outcome = accounts.sign_out(plan_profile)
        assert accounts.status(newer).credential_state == "ready"
    else:
        fake_keyring.fail_delete = revocation == "retry_cleanup"
        outcome = accounts.sign_out(plan_profile)
        if revocation == "retry_cleanup":
            assert not outcome.local_cleared and outcome.restart_safe and outcome.remote_confirmed
            fake_keyring.fail_delete = False
            outcome = accounts.sign_out(plan_profile)
    assert outcome.local_cleared and outcome.restart_safe
    assert outcome.remote_confirmed == (revocation == "success")
    assert not accounts._quarantine
    assert fake.revoked == [successor[0]] * count and before["refresh_token"] not in fake.revoked


def test_cancel_during_rotation_persists_successor_and_sends_nothing(chatgpt_fake, accounts, fake_keyring,
                                                                    plan_profile):
    _expire(fake_keyring, accounts, plan_profile)
    chatgpt_fake.refresh_delay = 0.5
    handle = CancelHandle()
    threading.Timer(0.2, handle.cancel).start()
    with pytest.raises(Cancelled) as info:
        complete(Endpoint(kind="chatgpt_plan", profile=plan_profile), "gpt-test", "hi", cancel=handle)
    assert info.value.sent is False and not _inference_posts(chatgpt_fake)
    record = _record(fake_keyring, accounts, plan_profile)
    assert record["renewal_in_progress"] is False and record["version"] == 2 and chatgpt_fake.refresh_count == 1
    assert record["access_token"] in chatgpt_fake.access


def test_cancel_while_waiting_for_refresh_lock(chatgpt_fake, accounts, plan_profile):
    handle = CancelHandle()
    held, release = threading.Event(), threading.Event()

    def holder():
        with accounts._locked(plan_profile.id, time.monotonic() + 30):
            held.set()
            release.wait(10)

    thread = threading.Thread(target=holder)
    thread.start()
    held.wait(5)
    threading.Timer(0.2, handle.cancel).start()
    started = time.monotonic()
    try:
        with pytest.raises(Cancelled) as info:
            complete(Endpoint(kind="chatgpt_plan", profile=plan_profile), "gpt-test", "hi", cancel=handle)
    finally:
        release.set()
        thread.join(5)
    assert info.value.sent is False and time.monotonic() - started < 2 and not _inference_posts(chatgpt_fake)


def test_sign_out_during_refresh_cannot_resurrect(chatgpt_fake, accounts, fake_keyring, plan_profile):
    from modelspell.chatgpt import ChatGPTAuthError
    _expire(fake_keyring, accounts, plan_profile)
    chatgpt_fake.refresh_delay = 0.5
    errors = []

    def dispatch():
        try:
            complete(Endpoint(kind="chatgpt_plan", profile=plan_profile), "gpt-test", "hi")
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=dispatch)
    thread.start()
    time.sleep(0.2)
    result = accounts.sign_out(plan_profile, timeout=10)
    thread.join(10)
    assert result.local_cleared and result.restart_safe
    assert errors and isinstance(errors[0], (Cancelled, ChatGPTAuthError))
    assert not [k for k in fake_keyring.records() if k.endswith(plan_profile.id)]
    assert not _inference_posts(chatgpt_fake)
    assert accounts.status(plan_profile).credential_state == "signed_out"
    (listed,) = accounts.list_profiles()
    assert accounts.status(listed).credential_state == "signed_out"


# --- A11: sign-out --------------------------------------------------------------------------------

def test_sign_out_success_keeps_metadata_and_other_registration(chatgpt_fake, accounts, fake_keyring):
    F = _fakes()
    from modelspell.chatgpt import ChatGPTAuthError
    a = F.sign_in(chatgpt_fake, accounts, sub="user-a")
    b = F.sign_in(chatgpt_fake, accounts, sub="user-b")
    refresh, client_a = _record(fake_keyring, accounts, a)["refresh_token"], _record(fake_keyring, accounts, a)["client_id"]
    complete(Endpoint(kind="chatgpt_plan", profile=a), "gpt-test", "hi")
    assert accounts.status(a).last_turn_model == "gpt-test"
    result = accounts.sign_out(a)
    assert (result.local_cleared, result.restart_safe, result.remote_confirmed, result.reason) == (True, True, True, None)
    assert chatgpt_fake.revoked == [refresh]
    revoke = [r for r in chatgpt_fake.requests if r["path"] == "/oauth/revoke"][0]["form"]
    assert revoke == {"token": refresh, "token_type_hint": "refresh_token", "client_id": client_a}
    status = accounts.status(a)
    assert status.credential_state == "signed_out" and status.last_turn_at is None and status.email is None
    with pytest.raises(ChatGPTAuthError):
        complete(Endpoint(kind="chatgpt_plan", profile=a), "gpt-test", "hi")
    assert [p.id for p in accounts.list_profiles()] == [a.id, b.id]  # metadata retained
    assert accounts.status(b).credential_state == "ready"
    again = accounts.sign_out(a)  # already signed out: verified absent
    assert again.local_cleared and again.restart_safe


def test_sign_out_with_unconfirmed_revocation(chatgpt_fake, accounts, plan_profile):
    chatgpt_fake.revoke_status = 503
    result = accounts.sign_out(plan_profile)
    assert result.local_cleared and result.restart_safe and not result.remote_confirmed
    assert result.reason == "remote_revocation_unconfirmed"
    assert len([r for r in chatgpt_fake.requests if r["path"] == "/oauth/revoke"]) == 2  # one bounded retry


def test_deletion_failure_after_durable_invalidation(chatgpt_fake, accounts, fake_keyring, plan_profile, tmp_path):
    from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError
    fake_keyring.fail_delete = True
    result = accounts.sign_out(plan_profile)
    assert (result.local_cleared, result.restart_safe, result.remote_confirmed) == (False, True, True)
    assert result.reason == "local_cleanup_incomplete"
    status = accounts.status(plan_profile)
    assert status.credential_state == "incomplete_sign_out" and status.sign_out_restart_safe is True
    with pytest.raises(ChatGPTAuthError):
        complete(Endpoint(kind="chatgpt_plan", profile=plan_profile), "gpt-test", "hi")
    fake_keyring.fail_delete = False
    with ChatGPTAccounts("agentSpell", state_dir=tmp_path / "state") as restarted:  # "restart"
        (listed,) = restarted.list_profiles()
        assert restarted.status(listed).credential_state == "incomplete_sign_out"
        assert [k for k in fake_keyring.records() if k.endswith(listed.id)]  # surviving record
        with pytest.raises(ChatGPTAuthError) as info:
            complete(Endpoint(kind="chatgpt_plan", profile=listed), "gpt-test", "hi")
        assert info.value.reason == "incomplete_sign_out" and not _inference_posts(chatgpt_fake)
        fake_keyring.fail_delete = True
        reauth = restarted.start_sign_in(profile=listed)
        chatgpt_fake.browser(reauth, client_id=None)
        with pytest.raises(ChatGPTAuthError) as info:
            reauth.wait(timeout=10)
        assert info.value.reason == "incomplete_sign_out"  # cleanup must precede a new session
        fake_keyring.fail_delete = False
        retry = restarted.sign_out(listed)
        assert retry.local_cleared and retry.restart_safe
        assert not [k for k in fake_keyring.records() if k.endswith(listed.id)]
        assert restarted.status(listed).credential_state == "signed_out"
        fresh = restarted.start_sign_in(profile=listed)
        chatgpt_fake.browser(fresh, client_id=None)
        new = fresh.wait(timeout=10)
        assert new._generation > listed._generation and restarted.status(new).credential_state == "ready"


def test_both_persistence_mechanisms_failing(chatgpt_fake, accounts, fake_keyring, plan_profile, monkeypatch):
    from modelspell.chatgpt import ChatGPTAuthError

    def no_write(meta, *, deadline=None):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(accounts, "_write_meta", no_write)
    fake_keyring.fail_delete = True
    result = accounts.sign_out(plan_profile)
    assert (result.local_cleared, result.restart_safe) == (False, False)
    assert result.reason == "local_cleanup_incomplete"
    status = accounts.status(plan_profile)
    assert status.credential_state == "incomplete_sign_out" and status.sign_out_restart_safe is False
    with pytest.raises(ChatGPTAuthError):  # the current manager stays fenced
        complete(Endpoint(kind="chatgpt_plan", profile=plan_profile), "gpt-test", "hi")
    assert not _inference_posts(chatgpt_fake)


def test_deletion_fences_other_managers_pending_sign_in_when_invalidation_fails(
        chatgpt_fake, accounts, plan_profile, monkeypatch, tmp_path):
    from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError

    def no_write(meta, *, deadline=None):
        raise OSError(28, "No space left on device")

    with ChatGPTAccounts("agentSpell", state_dir=tmp_path / "state") as other:
        (listed,) = other.list_profiles()
        pending = other.start_sign_in(profile=listed)
        with monkeypatch.context() as fault:
            fault.setattr(accounts, "_write_meta", no_write)
            result = accounts.sign_out(plan_profile)
        assert result.local_cleared and result.restart_safe
        chatgpt_fake.browser(pending, client_id=None)
        with pytest.raises(ChatGPTAuthError, match="removed during sign-in"):
            pending.wait()
        assert other.status(listed).credential_state == "signed_out"

        fresh = _fakes().sign_in(chatgpt_fake, other, profile=listed, client_id=None)
        assert other.status(fresh).credential_state == "ready"


def test_absence_without_invalidation_does_not_establish_restart_safety(accounts, plan_profile, monkeypatch):
    def no_write(meta, *, deadline=None):
        raise OSError(28, "No space left on device")

    accounts._store.delete(plan_profile.id)
    monkeypatch.setattr(accounts, "_write_meta", no_write)
    result = accounts.sign_out(plan_profile)
    assert result.local_cleared and not result.restart_safe
    assert result.reason == "local_cleanup_incomplete"


def test_sign_out_deadline_covers_metadata_fsync(accounts, plan_profile, monkeypatch, tmp_path):
    from modelspell import chatgpt

    entered, release = threading.Event(), threading.Event()
    real_fsync = chatgpt.os.fsync

    def stalled_fsync(fd):
        entered.set()
        release.wait(3)
        return real_fsync(fd)

    with chatgpt.ChatGPTAccounts("agentSpell", state_dir=tmp_path / "state") as other:
        try:
            with monkeypatch.context() as fault:
                fault.setattr(chatgpt.os, "fsync", stalled_fsync)
                started = time.monotonic()
                result = accounts.sign_out(plan_profile, timeout=0.25)
                assert time.monotonic() - started < 1
                assert entered.is_set()
                assert result == chatgpt.SignOutResult(False, False, False, "local_cleanup_incomplete")
                # The stalled writer still holds the registration flock across managers.
                with pytest.raises(chatgpt._LockTimeout):
                    with other._locked(plan_profile.id, time.monotonic() + 0.1):
                        pytest.fail("registration unlocked with a metadata write still in flight")
        finally:
            release.set()
        (listed,) = other.list_profiles()
        assert other.status(listed).credential_state == "ready"
        assert other.sign_out(listed).local_cleared


def test_sign_out_deadline_covers_revocation_dns(accounts, chatgpt_fake, plan_profile, monkeypatch):
    import socket

    entered, release = threading.Event(), threading.Event()
    resolve = socket.getaddrinfo

    def stalled_resolution(*args):
        entered.set()
        release.wait(3)
        return resolve(*args)

    with monkeypatch.context() as fault:
        fault.setattr(socket, "getaddrinfo", stalled_resolution)
        started = time.monotonic()
        try:
            result = accounts.sign_out(plan_profile, timeout=0.35)
            assert time.monotonic() - started < 1
        finally:
            release.set()
    assert entered.is_set() and not chatgpt_fake.revoked
    assert result.local_cleared and result.restart_safe and not result.remote_confirmed


def test_sign_out_deadline_covers_tls_trust_store(accounts, chatgpt_fake, plan_profile, monkeypatch):
    import ssl
    from modelspell import chatgpt

    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    load_certs = ssl.SSLContext.load_default_certs

    def stalled_load(context, *args, **kwargs):
        entered.set()
        try:
            release.wait(3)
            return load_certs(context, *args, **kwargs)
        finally:
            finished.set()

    def resolve_https(url):
        return chatgpt_fake.resolve(url).replace("http://", "https://", 1)

    with monkeypatch.context() as fault:
        fault.setattr(chatgpt._plan, "_resolve_url", resolve_https)
        fault.setattr(ssl.SSLContext, "load_default_certs", stalled_load)
        started = time.monotonic()
        try:
            result = accounts.sign_out(plan_profile, timeout=0.35)
            assert entered.is_set() and time.monotonic() - started < 1
            assert result == chatgpt.SignOutResult(True, True, False, "remote_revocation_unconfirmed")
        finally:
            release.set()
        assert finished.wait(3)
    assert not chatgpt_fake.revoked


def test_sign_out_is_bounded_when_store_locked_or_busy(chatgpt_fake, accounts, fake_keyring, plan_profile):
    fake_keyring.locked = True
    result = accounts.sign_out(plan_profile, timeout=2)
    assert not result.local_cleared and result.restart_safe  # invalidation committed in metadata
    fake_keyring.locked = False
    held, release = threading.Event(), threading.Event()
    (listed,) = accounts.list_profiles()

    def holder():
        with accounts._locked(listed.id, time.monotonic() + 30):
            held.set()
            release.wait(10)

    thread = threading.Thread(target=holder)
    thread.start()
    held.wait(5)
    started = time.monotonic()
    try:
        busy = accounts.sign_out(listed, timeout=0.5)
    finally:
        release.set()
        thread.join(5)
    assert time.monotonic() - started < 2 and not busy.local_cleared and busy.reason == "local_cleanup_incomplete"
    assert accounts.sign_out(listed).local_cleared


def test_sign_out_cancels_in_flight_request(chatgpt_fake, accounts, plan_profile):
    F = _fakes()
    started = threading.Event()

    def slow(handler):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        handler.wfile.write(F.sse(F.text_events("Partial text")[1]))
        handler.wfile.flush()
        started.set()
        time.sleep(3)

    chatgpt_fake.responses = [slow]
    errors = []
    thread = threading.Thread(target=lambda: errors.append(_capture(
        lambda: complete(Endpoint(kind="chatgpt_plan", profile=plan_profile), "gpt-test", "hi", on_text=lambda s: None))))
    thread.start()
    started.wait(5)
    accounts.sign_out(plan_profile)
    thread.join(5)
    assert isinstance(errors[0], Cancelled) and errors[0].sent is True


def _assert_refused(callback):
    """A callback to an inactive attempt is refused: connection closed, or HTTP 400 while shutting down."""
    try:
        (status, _), _ = callback()
    except OSError:
        return
    assert status == 400


def _capture(fn):
    try:
        return fn()
    except Exception as exc:
        return exc


# --- A20 (auth): secrets never escape ---------------------------------------------------------------

def test_auth_errors_and_reprs_never_contain_secrets(chatgpt_fake, accounts, fake_keyring, plan_profile):
    import traceback

    from modelspell.chatgpt import ChatGPTAuthError
    record = _record(fake_keyring, accounts, plan_profile)
    secrets_seen = {record["access_token"], record["refresh_token"], record["id_token"]}
    _expire(fake_keyring, accounts, plan_profile)
    echoed = {"error": "server_error", "error_description": f"bad token {record['refresh_token']} {record['access_token']}"}
    chatgpt_fake.refresh_override = lambda form: (500, echoed)
    with pytest.raises(ChatGPTAuthError) as info:
        complete(Endpoint(kind="chatgpt_plan", profile=plan_profile), "gpt-test", "hi")
    text = "".join(traceback.format_exception(info.value)) + repr(info.value) + str(vars(info.value))
    assert not any(s in text for s in secrets_seen)

    attempt = accounts.start_sign_in(profile=plan_profile)
    q = _query(attempt)
    secrets_seen |= {q["state"], q["nonce"], q["code_challenge"], attempt._verifier}
    (status, body), _ = chatgpt_fake.browser(attempt, params={"state": q["state"], "code": "code-SENTINEL",
                                                              "client_id": "oaiapp_wrong"})
    with pytest.raises(ChatGPTAuthError) as info:
        attempt.wait(timeout=10)
    text = "".join(traceback.format_exception(info.value)) + body
    for value in (*secrets_seen, "code-SENTINEL"):
        assert value not in text
    for obj in (attempt, accounts, plan_profile, accounts.status(plan_profile), Endpoint(kind="chatgpt_plan", profile=plan_profile)):
        assert not any(s in repr(obj) for s in secrets_seen) and "person@example.test" not in repr(obj)

    chatgpt_fake.codes.clear()
    leaky = accounts.start_sign_in(profile=plan_profile)
    chatgpt_fake.browser(leaky, client_id=None)
    code = next(iter(chatgpt_fake.codes))
    verifier = leaky._verifier
    chatgpt_fake.codes.clear()
    with pytest.raises(ChatGPTAuthError) as info:
        leaky.wait(timeout=10)
    text = "".join(traceback.format_exception(info.value))
    assert code not in text and verifier not in text and info.value.reason == "invalid_grant"


def test_example_exercise_runs_against_fake(chatgpt_fake, fake_keyring, tmp_path, monkeypatch, capsys):
    """examples/chatgpt_plan.py uses only the public API; drive it with the synthetic browser."""
    import importlib.util
    import pathlib
    import sys
    import webbrowser
    F = _fakes()
    path = pathlib.Path(__file__).resolve().parent.parent / "examples" / "chatgpt_plan.py"
    spec = importlib.util.spec_from_file_location("chatgpt_plan_example", path)
    example = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(example)

    def browser(url):
        class Attempt:
            authorization_url = url
        threading.Thread(target=chatgpt_fake.browser, args=(Attempt(),)).start()
        return True

    monkeypatch.setattr(webbrowser, "open", browser)
    chatgpt_fake.responses = [F.text_events(), F.call_events(arguments='{"item":"item-007"}'),
                              F.text_events('{"item":"item-007","colour":"blue"}'), F.text_events("Hi there."),
                              F.text_events("One two three.")]
    monkeypatch.setattr(sys, "argv", ["chatgpt_plan.py", "--state-dir", str(tmp_path / "trial"), "--model", "gpt-test", "--sign-out"])
    assert example.main() == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]
    steps = {line["step"]: line for line in lines}
    assert steps["L01_status"]["plan_access_granted"] and steps["L03_tool"]["json_ok"] is True
    assert steps["L04_stop"]["stop"] == "cancelled" and steps["L05_sign_out"]["remote_confirmed"]
    out = json.dumps(lines)
    assert not any(token in out for token in chatgpt_fake.access) and "person@example.test" not in out


def test_close_shuts_listeners_and_refuses_new_attempts(chatgpt_fake, accounts):
    from modelspell.chatgpt import ChatGPTAuthError
    attempt = accounts.start_sign_in()
    query = _query(attempt)
    redirect = query["redirect_uri"]
    accounts.close()
    assert attempt.state == "cancelled" and not accounts._attempts and not attempt.authorization_url
    _assert_refused(lambda: (_fakes().get_local(redirect, {"state": query["state"], "code": "stale"}), None))
    with pytest.raises(ChatGPTAuthError) as info:
        accounts.start_sign_in()
    assert info.value.reason == "manager_closed"
    assert redirect.startswith("http://127.0.0.1:")


@pytest.mark.parametrize(("item", "answer", "expected_ok"), [
    ("item-008", '{"item":"item-007","colour":"blue"}', False),
    ("item-007", '{"item":"item-007","colour":"blue"}', False),
    ("item-007", '{"item":"item-007","colour":"orange"}', True),
])
def test_example_validates_l03_evidence(chatgpt_fake, plan_profile, monkeypatch, item, answer, expected_ok):
    import runpy
    from pathlib import Path

    example = runpy.run_path(str(Path(__file__).resolve().parents[1] / "examples" / "chatgpt_plan.py"))
    monkeypatch.setitem(example["EVIDENCE"], "item-007", "orange")
    events = _fakes().call_events(arguments=json.dumps({"item": item}))
    chatgpt_fake.responses = [events, _fakes().text_events(answer)]
    result = example["tool_round_trip"](Endpoint("chatgpt_plan", profile=plan_profile), "gpt-test")
    assert result.get("json_ok", False) is expected_ok
    requests = _inference_posts(chatgpt_fake)
    if item == "item-008":
        assert result["tool"] == "invalid_call" and len(requests) == 1
    else:
        (output,) = [entry for entry in requests[-1]["json"]["input"] if entry.get("type") == "function_call_output"]
        assert output["call_id"] == "call_1" and json.loads(output["output"]) == {"colour": "orange"}


def test_received_attempt_expires_before_exchange(chatgpt_fake, accounts, monkeypatch):
    from modelspell import chatgpt

    attempt = accounts.start_sign_in()
    chatgpt_fake.browser(attempt)
    monkeypatch.setattr(attempt, "_expires", time.monotonic() - 1)
    before = len(_token_posts(chatgpt_fake, "authorization_code"))
    with pytest.raises(chatgpt.ChatGPTAuthError, match="expired"):
        attempt.wait()
    assert len(_token_posts(chatgpt_fake, "authorization_code")) == before


def test_pending_reauthorization_cannot_commit_after_sign_out(chatgpt_fake, accounts, plan_profile):
    from modelspell.chatgpt import ChatGPTAuthError

    attempt = accounts.start_sign_in(profile=plan_profile)
    chatgpt_fake.browser(attempt)
    assert accounts.sign_out(plan_profile).local_cleared
    with pytest.raises(ChatGPTAuthError):
        attempt.wait()
    assert accounts.status(accounts.list_profiles()[0]).credential_state == "signed_out"


def test_503_after_rotation_never_restores_previous_token(chatgpt_fake, accounts, fake_keyring,
                                                         plan_profile, monkeypatch):
    from modelspell.chatgpt import ChatGPTAuthError

    _expire(fake_keyring, accounts, plan_profile)
    token_handler = chatgpt_fake._token

    def response_after_rotation(form):
        status, body = token_handler(form)
        if form.get("grant_type") == "refresh_token" and status == 200:
            return 503, {"error": "server_error"}
        return status, body

    monkeypatch.setattr(chatgpt_fake, "_token", response_after_rotation)
    endpoint = Endpoint("chatgpt_plan", profile=plan_profile)
    for _ in range(2):
        with pytest.raises(ChatGPTAuthError) as info:
            list_models(endpoint)
        assert info.value.reason == "renewal_uncertain"
    assert len(_token_posts(chatgpt_fake, "refresh_token")) == 1


def test_nonrenewable_grant_usable_until_expiry(chatgpt_fake, accounts, fake_keyring):
    fake = _fakes()
    chatgpt_fake.expires_in = 60
    scopes = tuple(scope for scope in fake.FULL_SCOPE if scope != "offline_access")
    profile = fake.sign_in(chatgpt_fake, accounts, scope=scopes)
    assert accounts.status(profile).plan_access_granted
    assert not accounts.status(profile).renewable
    assert list_models(Endpoint("chatgpt_plan", profile=profile))
    _expire(fake_keyring, accounts, profile)
    assert accounts.status(profile).credential_state == "reauthorization_required"


def test_sign_out_clears_storage_even_when_revocation_transport_times_out(accounts, fake_keyring,
                                                                             plan_profile, monkeypatch):
    from modelspell import chatgpt

    post_form = chatgpt._post_form

    def failed_revocation(url, *args, **kwargs):
        if url.endswith("/oauth/revoke"):
            raise TimeoutError("synthetic revocation timeout")
        return post_form(url, *args, **kwargs)

    monkeypatch.setattr(chatgpt, "_post_form", failed_revocation)
    result = accounts.sign_out(plan_profile)
    assert result.local_cleared and result.restart_safe and not result.remote_confirmed
    assert not fake_keyring.records()


def test_close_cannot_restore_session_secrets_after_refresh(chatgpt_fake, tmp_path, monkeypatch):
    from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError

    with ChatGPTAccounts("Audit session", state_dir=tmp_path / "session", storage="session") as session:
        profile = _fakes().sign_in(chatgpt_fake, session)
        record = session._store.get(profile.id)
        session._store.put(profile.id, dict(record, expires_at=time.time() - 10))
        entered, resume = threading.Event(), threading.Event()
        token_handler = chatgpt_fake._token
        errors = []

        def held_refresh(form):
            entered.set()
            assert resume.wait(5)
            return token_handler(form)

        def dispatch():
            try:
                complete(Endpoint("chatgpt_plan", profile=profile), "gpt-test", "hi")
            except (ChatGPTAuthError, Cancelled) as error:
                errors.append(error)

        monkeypatch.setattr(chatgpt_fake, "_token", held_refresh)
        worker = threading.Thread(target=dispatch)
        worker.start()
        try:
            assert entered.wait(5)
            session.close()
        finally:
            resume.set()
            worker.join(5)
        assert errors and session._store.get(profile.id) is None
        assert not _inference_posts(chatgpt_fake)


@pytest.mark.parametrize("result_kind", ["success", "uncertain", "timeout"])
def test_session_sign_out_during_rotation(chatgpt_fake, tmp_path, monkeypatch, result_kind):
    from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError

    with ChatGPTAccounts("Audit session", state_dir=tmp_path / "session", storage="session") as session:
        profile = _fakes().sign_in(chatgpt_fake, session)
        record = session._store.get(profile.id)
        session._store.put(profile.id, dict(record, expires_at=time.time() - 10))
        rotated, resume = threading.Event(), threading.Event()
        token_handler = chatgpt_fake._token
        revoke_session = session._revoke_session
        errors, successors = [], []

        def held_refresh(form):
            status, payload = token_handler(form)
            assert status == 200 and form["grant_type"] == "refresh_token"
            successors.append(payload["refresh_token"])
            rotated.set()
            assert resume.wait(5)
            return (503, {"error": "server_error"}) if result_kind == "uncertain" else (status, payload)

        def release_at_sign_out(*args):
            if result_kind != "timeout":
                resume.set()
            return revoke_session(*args)

        def dispatch():
            try:
                complete(Endpoint("chatgpt_plan", profile=profile), "gpt-test", "hi")
            except (ChatGPTAuthError, Cancelled) as error:
                errors.append(error)

        monkeypatch.setattr(chatgpt_fake, "_token", held_refresh)
        monkeypatch.setattr(session, "_revoke_session", release_at_sign_out)
        worker = threading.Thread(target=dispatch)
        worker.start()
        try:
            assert rotated.wait(3)
            result = session.sign_out(profile, timeout=0.2 if result_kind == "timeout" else 5)
        finally:
            resume.set()
            worker.join(5)
        assert errors and session._store.get(profile.id) is None and not session._session_revocations
        assert not _inference_posts(chatgpt_fake)
        assert result.local_cleared and result.restart_safe
        assert result.remote_confirmed is (result_kind == "success")
        expected = {"success": successors, "uncertain": [], "timeout": []}
        assert chatgpt_fake.revoked == expected[result_kind]


def test_failed_sign_out_requires_cleanup_even_when_metadata_recovers(chatgpt_fake, accounts, fake_keyring,
                                                                          plan_profile, monkeypatch):
    from modelspell.chatgpt import ChatGPTAuthError

    fake_keyring.fail_delete = True
    with monkeypatch.context() as fault:
        def failed_write(meta, *, deadline=None):
            raise OSError("synthetic metadata write failure")

        fault.setattr(accounts, "_write_meta", failed_write)
        outcome = accounts.sign_out(plan_profile)
    assert not outcome.local_cleared and not outcome.restart_safe
    attempt = accounts.start_sign_in(profile=plan_profile)
    chatgpt_fake.browser(attempt)
    with pytest.raises(ChatGPTAuthError) as info:
        attempt.wait()
    assert info.value.reason == "incomplete_sign_out"


@pytest.mark.parametrize("claims, expected", [
    ({"nonce": None}, "nonce_invalid"), ({"nonce": "é"}, "nonce_invalid"),
    ({"iat": None}, "token_invalid"), ({"iat": "bad"}, "token_invalid"),
    ({"iat": 4_000_000_000}, "token_not_yet_valid"), ({"nbf": 4_000_000_000}, "token_not_yet_valid"),
    ({"exp": 1}, "token_expired"), ({"iss": "https://invalid.test"}, "issuer_mismatch"),
    ({"aud": "dynamic_agent_client"}, "audience_mismatch"),
    ({"aud": ["oaiapp_issued", "another"], "azp": "another"}, "authorized_party_mismatch"),
    ({"sid": ""}, "token_invalid"),
])
def test_fixed_identity_diagnostic(chatgpt_fake, accounts, claims, expected):
    from modelspell.chatgpt import ChatGPTAuthError

    fake = chatgpt_fake
    fake.id_overrides = claims
    attempt = accounts.start_sign_in()
    assert fake.browser(attempt, client_id="oaiapp_issued")[0][0] == 200
    with pytest.raises(ChatGPTAuthError) as info:
        attempt.wait(timeout=5)
    assert (info.value.reason, info.value.diagnostic) == ("identity_invalid", expected)
    (profile,) = accounts.list_profiles()
    assert accounts.status(profile).credential_state == "signed_out"
    assert not _inference_posts(fake)
    fake.id_overrides = {"aud": ["oaiapp_issued", "another"], "azp": "oaiapp_issued"}
    saved = _fakes().sign_in(fake, accounts, profile=profile)
    assert saved.id == profile.id and accounts.status(saved).credential_state == "ready"


def test_non_ascii_state_does_not_consume_callback(chatgpt_fake, accounts):
    F = _fakes()
    attempt = accounts.start_sign_in()
    query = _query(attempt)
    assert F.get_local(query["redirect_uri"], {"code": "invented", "state": "é"})[0] == 400
    assert attempt.state == "pending" and not chatgpt_fake.requests
    assert chatgpt_fake.browser(attempt, client_id="oaiapp_issued")[0][0] == 200
    assert accounts.status(attempt.wait(timeout=5)).signed_in


@pytest.mark.parametrize("failure", ["metadata", "token"])
def test_cold_refresh_rejects_unusable_successor(chatgpt_fake, fake_keyring, tmp_path, monkeypatch, failure):
    from modelspell import ConnectError, _plan
    from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError, DISCOVERY_URL

    fake = chatgpt_fake
    with ChatGPTAccounts("trial", state_dir=tmp_path, storage="secure") as accounts:
        p = _fakes().sign_in(fake, accounts)
        _expire(fake_keyring, accounts, p)

    def rotate(form):
        prior = fake.refresh.pop(form["refresh_token"])
        return 200, fake._issue(prior["client_id"], prior["sub"], prior["scope"])

    def resolve(url):
        if url == DISCOVERY_URL and failure == "metadata":
            raise ConnectError("synthetic connection failure")
        return fake.resolve(url)

    fake.refresh_override = rotate
    if failure == "token":
        fake.id_overrides = {"iat": 4_000_000_000}
    monkeypatch.setattr(_plan, "_resolve_url", resolve)
    for _ in range(2):
        with ChatGPTAccounts("trial", state_dir=tmp_path, storage="secure") as accounts:
            (profile,) = accounts.list_profiles()
            with pytest.raises(ChatGPTAuthError) as info:
                list_models(Endpoint(kind="chatgpt_plan", profile=profile))
            assert info.value.reason == accounts.status(profile).credential_state == "renewal_uncertain"
            assert info.value.diagnostic is None
    assert len(_token_posts(fake, "refresh_token")) == 1
    assert not _inference_posts(fake)


@pytest.mark.parametrize("failure,expected", [
    ("dependencies", "storage_dependencies_missing"), ("bus", "session_bus_unavailable"),
    ("service", "secret_service_unavailable"), ("ambiguous", "storage_unavailable"),
    ("timeout", "storage_unavailable"),
])
def test_secure_backend_probe_diagnostic(monkeypatch, tmp_path, failure, expected):
    from contextlib import contextmanager
    import builtins
    from modelspell import chatgpt

    _fakes()
    import secretstorage
    original = builtins.__import__

    def load(name, *args, **kwargs):
        if name == "secretstorage" and failure == "dependencies":
            raise ImportError("synthetic missing dependency")
        return original(name, *args, **kwargs)

    @contextmanager
    def connect(_):
        if failure == "bus":
            raise OSError("synthetic missing bus")
        if failure == "timeout":
            raise TimeoutError("synthetic bus timeout")
        yield object()

    def service(_):
        if failure == "ambiguous":
            raise RuntimeError("synthetic ambiguous error")
        return False

    monkeypatch.setattr(builtins, "__import__", load)
    monkeypatch.setattr(chatgpt, "_secret_connection", connect)
    monkeypatch.setattr(secretstorage, "check_service_availability", service)
    with pytest.raises(chatgpt.ChatGPTAuthError) as info:
        chatgpt.check_secure_storage()
    assert (info.value.reason, info.value.diagnostic) == ("secure_storage_unavailable", expected)
    assert not list(tmp_path.iterdir())
    with pytest.raises(chatgpt.ChatGPTAuthError) as info:
        chatgpt.ChatGPTAccounts("trial", state_dir=tmp_path, storage="secure")
    assert (info.value.reason, info.value.diagnostic) == ("secure_storage_unavailable", expected)
    with chatgpt.ChatGPTAccounts("trial", state_dir=tmp_path, storage="session") as accounts:
        assert not accounts.list_profiles()


@pytest.mark.parametrize("collection", ["absent", "locked", "unlocked"])
def test_secure_probe_requires_responding_default_collection(monkeypatch, collection):
    from contextlib import contextmanager
    from modelspell import chatgpt

    _fakes()
    import secretstorage

    @contextmanager
    def connect(_):
        yield object()

    class Collection:
        def __init__(self, _):
            if collection == "absent":
                raise secretstorage.ItemNotFoundException("synthetic missing collection")

        def is_locked(self):
            return collection == "locked"

    monkeypatch.setattr(chatgpt, "_secret_connection", connect)
    monkeypatch.setattr(secretstorage, "check_service_availability", lambda _: True)
    monkeypatch.setattr(secretstorage, "Collection", Collection)
    if collection == "unlocked":
        assert chatgpt.check_secure_storage() is None
    else:
        with pytest.raises(chatgpt.ChatGPTAuthError) as info:
            chatgpt.check_secure_storage()
        assert info.value.reason == "secure_storage_unavailable"
        expected = "collection_locked" if collection == "locked" else "secret_service_unavailable"
        assert info.value.diagnostic == expected


@pytest.mark.parametrize("failure,expected", [
    ("unreachable", "signing_keys_unavailable"), ("key", "signing_key_or_signature_rejected"),
    ("signature", "signing_key_or_signature_rejected"),
])
def test_signing_key_diagnostics(chatgpt_fake, accounts, monkeypatch, failure, expected):
    from cryptography.hazmat.primitives.asymmetric import rsa
    from modelspell import ConnectError, _plan
    from modelspell.chatgpt import ChatGPTAuthError

    fake = chatgpt_fake
    if failure == "unreachable":
        def resolve(url):
            if url.endswith("/jwks.json"):
                raise ConnectError("private-sentinel")
            return fake.resolve(url)
        monkeypatch.setattr(_plan, "_resolve_url", resolve)
    elif failure == "key":
        fake.jwks["keys"][0]["kid"] = "different"
    else:
        fake.signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    with pytest.raises(ChatGPTAuthError) as info:
        _fakes().sign_in(fake, accounts)
    assert info.value.diagnostic == expected and "private-sentinel" not in str(info.value)
    assert not _inference_posts(fake)


@pytest.fixture
def token_clock(monkeypatch, chatgpt_fake):
    """Control time at the two verifiers and waits without changing the host clock."""
    from datetime import datetime
    from types import SimpleNamespace

    import chatgpt_fake as fixture
    from jwt import api_jwt
    from modelspell import chatgpt

    wall, mono = int(time.time()), time.monotonic()
    clock = SimpleNamespace(wall=wall, mono=mono, advance_wall=5, advance_mono=5, waits=0, on_wait=None)

    def wait(_):
        clock.waits += 1
        if clock.on_wait:
            clock.on_wait()
        clock.wall += clock.advance_wall
        clock.mono += clock.advance_mono

    class VerificationTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(clock.wall, tz)

    samples = SimpleNamespace(time=lambda: clock.wall, monotonic=lambda: clock.mono, sleep=wait)
    monkeypatch.setattr(chatgpt, "time", samples)
    monkeypatch.setattr(api_jwt, "datetime", VerificationTime)
    monkeypatch.setattr(fixture, "time", SimpleNamespace(time=samples.time, monotonic=samples.monotonic,
                                                       sleep=time.sleep))
    chatgpt_fake.token_server_time = wall + 20
    return clock


@pytest.mark.parametrize("claim", ["iat", "nbf"])
@pytest.mark.parametrize("lead, succeeds, waits", [(5, True, 0), (8, True, 1), (10, True, 1),
                                                  (11, False, 1), (100, False, 1)])
@pytest.mark.parametrize("renew", [False, True], ids=["sign-in", "renewal"])
def test_token_time_boundaries(chatgpt_fake, accounts, fake_keyring, token_clock, claim, lead, succeeds, waits, renew):
    from modelspell.chatgpt import ChatGPTAuthError

    fake = chatgpt_fake
    grant = "refresh_token" if renew else "authorization_code"
    if renew:
        profile = _fakes().sign_in(fake, accounts)
        _set_record(fake_keyring, accounts, profile, expires_at=token_clock.wall - 10)
        fake.refresh_with_identity = True
        operation = lambda: list_models(Endpoint(kind="chatgpt_plan", profile=profile))
    else:
        attempt = accounts.start_sign_in()
        token_clock.on_wait = lambda: check_time_progress(attempt)
        assert fake.browser(attempt)[0][0] == 200
        operation = attempt.wait
    start = len(fake.requests)
    fake.id_time_offsets = {claim: lead}
    if succeeds:
        result = operation()
        if renew:
            assert [model.id for model in result] == ["gpt-test"]
            assert _record(fake_keyring, accounts, profile)["version"] == 2
        else:
            assert accounts.status(result).credential_state == "ready"
            assert result._generation == 1
    else:
        with pytest.raises(ChatGPTAuthError) as error:
            operation()
        if renew:
            assert error.value.reason == "renewal_uncertain" and error.value.diagnostic is None
            with pytest.raises(ChatGPTAuthError) as subsequent:
                operation()
            assert subsequent.value.reason == "renewal_uncertain"
        else:
            assert (error.value.reason, error.value.diagnostic) == ("identity_invalid", "token_not_yet_valid")
            assert accounts.status(accounts.list_profiles()[0]).credential_state == "signed_out"
    assert token_clock.waits == waits
    if not renew:
        assert attempt.time_recheck == ("rechecked" if waits else "not_run")
        assert attempt.clock_offset_seconds == 19
        assert not attempt.authorization_url
        with pytest.raises(AttributeError):
            attempt.time_recheck = "waiting"
    assert len(_token_posts(fake, grant)) == 1
    paths = [request["path"] for request in fake.requests[start:]]
    assert paths.count("/.well-known/jwks.json") == 1
    assert paths.count("/v1/models") == int(renew and succeeds)
    assert not any(request["path"] == "/v1/responses" for request in fake.requests)


def check_time_progress(attempt):
    assert attempt.time_recheck == "waiting" and attempt.clock_offset_seconds == 19


@pytest.mark.parametrize("lead, wall_delta, id_lifetime, access_lifetime, verdict", [
    (11, 8, 3600, 3600, None),
    (8, 2, 3600, 3600, "token_not_yet_valid"),
    (8, 3, 3600, 3600, None),
    (8, 20, 12, 3600, "token_expired"),
    (8, 20, 3600, 15, "token_response_invalid"),
    (8, 3, 3600, 4, "token_response_invalid"),
])
@pytest.mark.parametrize("renew", [False, True], ids=["sign-in", "renewal"])
def test_recheck_uses_current_utc_and_original_access_lifetime(
        chatgpt_fake, accounts, fake_keyring, token_clock, lead, wall_delta, id_lifetime,
        access_lifetime, verdict, renew):
    from modelspell.chatgpt import ChatGPTAuthError

    fake = chatgpt_fake
    start = token_clock.wall
    token_clock.advance_wall = wall_delta
    if renew:
        profile = _fakes().sign_in(fake, accounts)
        _set_record(fake_keyring, accounts, profile, expires_at=start - 10)
        fake.refresh_with_identity = True
        endpoint = Endpoint(kind="chatgpt_plan", profile=profile)
        operation = lambda: list_models(endpoint)
    else:
        attempt = accounts.start_sign_in()
        token_clock.on_wait = lambda: check_time_progress(attempt)
        assert fake.browser(attempt)[0][0] == 200
        operation = attempt.wait
    fake.id_time_offsets = {"iat": lead, "exp": id_lifetime}
    fake.expires_in = access_lifetime
    paths_before = len(fake.requests)
    if verdict is None:
        result = operation()
        profile = profile if renew else result
        record = _record(fake_keyring, accounts, profile)
        assert record["expires_at"] == min(start + access_lifetime, token_clock.wall + access_lifetime - 5)
        assert accounts.status(profile).credential_state == "ready"
    else:
        with pytest.raises(ChatGPTAuthError) as error:
            operation()
        if renew:
            assert error.value.reason == "renewal_uncertain"
            assert _record(fake_keyring, accounts, profile)["renewal_in_progress"]
            with pytest.raises(ChatGPTAuthError) as subsequent:
                operation()
            assert subsequent.value.reason == "renewal_uncertain"
        else:
            assert verdict in (error.value.reason, error.value.diagnostic)
            assert accounts.status(accounts.list_profiles()[0]).credential_state == "signed_out"
    if not renew:
        assert attempt.clock_offset_seconds is None and attempt.time_recheck == "rechecked"
    assert token_clock.waits == 1
    paths = [request["path"] for request in fake.requests[paths_before:]]
    assert paths.count("/.well-known/jwks.json") == paths.count("/api/accounts/oauth/token") == 1
    assert paths.count("/v1/models") == int(renew and verdict is None)


@pytest.mark.parametrize("fault, expected", [
    ("audience", "audience_mismatch"), ("nonce", "nonce_invalid"), ("subject", "identity_mismatch"),
])
def test_recheck_preserves_full_identity_validation(chatgpt_fake, accounts, plan_profile, token_clock, fault, expected):
    from modelspell.chatgpt import ChatGPTAuthError

    fake = chatgpt_fake
    attempt = accounts.start_sign_in(profile=plan_profile, reconsent=True)
    fake.id_time_offsets = {"iat": 8}
    if fault == "audience":
        fake.id_overrides = {"aud": "different-client"}
    elif fault == "nonce":
        fake.id_overrides = {"nonce": "different-nonce"}
    assert fake.browser(attempt, sub="different-subject" if fault == "subject" else "user-1")[0][0] == 200
    with pytest.raises(ChatGPTAuthError) as error:
        attempt.wait()
    assert expected in (error.value.reason, error.value.diagnostic)
    assert token_clock.waits == 1 and attempt.time_recheck == "rechecked"
    assert accounts.status(plan_profile).credential_state == "ready"


@pytest.mark.parametrize("interrupt, expected", [
    ("short-budget", "token_not_yet_valid"), ("caller", "cancelled"), ("attempt", "sign_in_cancelled"),
    ("close", "manager_closed"), ("late", "sign_in_timeout"), ("expiry", "sign_in_expired"),
])
def test_time_recheck_is_bounded(chatgpt_fake, accounts, token_clock, monkeypatch, interrupt, expected):
    from modelspell import chatgpt

    if interrupt == "expiry":
        monkeypatch.setattr(chatgpt, "ATTEMPT_LIFETIME", 5.5)
    attempt = accounts.start_sign_in()
    handle = CancelHandle()
    chatgpt_fake.id_time_offsets = {"iat": 8}
    assert chatgpt_fake.browser(attempt)[0][0] == 200
    token_clock.on_wait = {"caller": handle.cancel, "attempt": attempt.cancel, "close": accounts.close}.get(interrupt)
    if interrupt in ("late", "expiry"):
        token_clock.advance_mono = token_clock.advance_wall = 7
    timeout = {"short-budget": 4, "late": 6}.get(interrupt, 30)
    with pytest.raises((Cancelled, chatgpt.ChatGPTAuthError)) as error:
        attempt.wait(timeout=timeout, cancel=handle)
    if interrupt == "caller":
        assert isinstance(error.value, Cancelled) and error.value.sent
    else:
        assert expected in (error.value.reason, error.value.diagnostic)
    assert attempt.time_recheck == ("not_run" if interrupt == "short-budget" else "interrupted")
    assert len(_token_posts(chatgpt_fake, "authorization_code")) == 1
    if interrupt != "close":
        assert accounts.status(accounts.list_profiles()[0]).credential_state == "signed_out"


def test_rotating_identity_recheck_real_elapsed(chatgpt_fake, accounts, fake_keyring, plan_profile, monkeypatch):
    from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError

    fake = chatgpt_fake
    _expire(fake_keyring, accounts, plan_profile)
    fake.refresh_with_identity = True
    fake.id_time_offsets = {"iat": 8}
    verify = ChatGPTAccounts._verify_id_token
    observed = []
    identity = None

    def observe(jwt, key, token, *args):
        nonlocal identity
        if identity is None:
            identity = token
        assert identity == token
        try:
            claims = verify(jwt, key, token, *args)
        except ChatGPTAuthError as exc:
            observed.append(exc.diagnostic)
            raise
        observed.append("verified")
        return claims

    monkeypatch.setattr(ChatGPTAccounts, "_verify_id_token", staticmethod(observe))
    old = _record(fake_keyring, accounts, plan_profile)
    endpoint = Endpoint(kind="chatgpt_plan", profile=plan_profile)
    start = len(fake.requests)
    assert [model.id for model in list_models(endpoint)] == ["gpt-test"]
    assert time.monotonic() - fake.id_issued_at >= 5
    assert observed == ["token_not_yet_valid", "verified"]
    current = _record(fake_keyring, accounts, plan_profile)
    assert current["refresh_token"] != old["refresh_token"] and old["refresh_token"] not in fake.refresh
    assert current["version"] == old["version"] + 1 and not current["renewal_in_progress"]
    assert accounts.status(plan_profile).credential_state == "ready"
    assert [request["path"] for request in fake.requests[start:]] == [
        "/api/accounts/oauth/token", "/.well-known/jwks.json", "/v1/models"]
    assert fake.requests[-1]["headers"]["authorization"] == "Bearer " + current["access_token"]
    assert not any(request["path"] == "/v1/responses" for request in fake.requests)


@pytest.mark.parametrize("fields, start, end, expected", [
    ([("Date", "Thu, 01 Jan 1970 00:01:50 GMT")], (100, 10), (100.5, 10.5), 8),
    ([("Date", "Thu, 01 Jan 1970 00:01:30 GMT")], (100, 10), (100.5, 10.5), -9),
    ([("Date", "Thu, 01 Jan 1970 00:01:40 GMT")], (100, 10), (100.5, 10.5), 0),
    ([("Date", "Thu, 01 Jan 1970 01:01:50 GMT")], (100, 10), (100.5, 10.5), 3600),
    ([("Date", "Thu, 01 Jan 1970 00:01:50 GMT")], (100, 10), (100.5, 13), None),
    ([("Date", "Thu, 01 Jan 1970 00:01:50 GMT")], (100, 10), (102, 10.5), None),
    ([("Date", "Thu, 01 Jan 1970 00:01:50 GMT")], (100, 10), (99, 10.5), None),
    ([("Date", "Thu, 01 Jan 1970 00:01:50 GMT")], (100, 10), (100, 9.9), None),
    ([("Date", "Thu, 01 Jan 1970 00:01:50 GMT")], (float("nan"), 10), (100, 10.5), None),
    ([("Date", "Thu, 01 Jan 1970 00:01:50 GMT"), ("Age", "0")], (100, 10), (100.5, 10.5), None),
    ([("Date", "Thu, 01 Jan 1970 00:01:50 GMT"), ("Date", "Thu, 01 Jan 1970 00:01:50 GMT")],
     (100, 10), (100.5, 10.5), None),
    ([("Date", "Thu, 01 Jan 1970 00:01:50 GMT, Thu, 01 Jan 1970 00:01:50 GMT")],
     (100, 10), (100.5, 10.5), None),
    ([("Date", "Thu, 99 Jan 1970 00:01:50 GMT")], (100, 10), (100.5, 10.5), None),
    ([], (100, 10), (100.5, 10.5), None),
])
def test_service_time_estimate(fields, start, end, expected):
    from email.message import Message
    from modelspell.chatgpt import _service_clock_offset

    headers = Message()
    for name, value in fields:
        headers[name] = value
    assert _service_clock_offset(headers, start, end) == expected


@pytest.mark.parametrize("race", ["sign-out", "returning-sign-in"])
def test_interactive_recheck_cannot_commit_a_stale_generation(
        chatgpt_fake, accounts, plan_profile, token_clock, race):
    from modelspell.chatgpt import ChatGPTAuthError

    fake = chatgpt_fake
    attempt = accounts.start_sign_in(profile=plan_profile)
    fake.id_time_offsets = {"iat": 8}
    assert fake.browser(attempt)[0][0] == 200

    def concurrent_change():
        if race == "sign-out":
            assert accounts.sign_out(plan_profile).local_cleared
        else:
            fake.id_time_offsets = {}
            replacement = _fakes().sign_in(fake, accounts, profile=plan_profile)
            assert replacement._generation == plan_profile._generation + 1

    token_clock.on_wait = concurrent_change
    with pytest.raises(ChatGPTAuthError) as error:
        attempt.wait()
    assert error.value.reason == "sign_in_finished"
    assert attempt.time_recheck == "rechecked"
    (current,) = accounts.list_profiles()
    if race == "sign-out":
        assert accounts.status(current).credential_state == "signed_out"
    else:
        assert current._generation == plan_profile._generation + 1
        assert accounts.status(current).credential_state == "ready"


def test_cancel_during_rotating_time_recheck_persists_successor(
        chatgpt_fake, accounts, fake_keyring, token_clock):
    fake = chatgpt_fake
    profile = _fakes().sign_in(fake, accounts)
    endpoint = Endpoint(kind="chatgpt_plan", profile=profile)
    _set_record(fake_keyring, accounts, profile, expires_at=token_clock.wall - 10)
    fake.refresh_with_identity = True
    fake.id_time_offsets = {"nbf": 8}
    handle = CancelHandle()
    token_clock.on_wait = handle.cancel
    with pytest.raises(Cancelled) as cancelled:
        complete(endpoint, "gpt-test", "synthetic", cancel=handle)
    assert not cancelled.value.sent and not _inference_posts(fake)
    assert token_clock.waits == 1
    assert accounts.status(profile).credential_state == "ready"
    assert list_models(endpoint)[0].id == "gpt-test"
    assert len(_token_posts(fake, "refresh_token")) == 1
