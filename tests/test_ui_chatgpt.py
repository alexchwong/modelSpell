"""Offline UI acceptance for the ChatGPT developer UI spec (A01–A05)."""
import json
import selectors
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest

from test_ui import all_events, configure, request, status_of
from ui.server import CHATGPT, UIServer, chatgpt_state_dir


@contextmanager
def running_ui(path, *, storage="secure"):
    with UIServer(chatgpt_dir=path, chatgpt_storage=storage) as ui:
        thread = threading.Thread(target=ui.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield ui
        finally:
            ui.shutdown()
            thread.join(timeout=2)


@pytest.fixture
def chat_ui(chatgpt_fake, fake_keyring, tmp_path):
    with running_ui(tmp_path / "ui") as ui:
        yield ui


def navigate(ui, attempt_id, *, intent="sign_in", profile_id="", token=True, mode="navigate", storage=None):
    conn = HTTPConnection(*ui.server_address, timeout=5)
    target = "/api/chatgpt/login?" + urlencode({"t": ui.token if token else "wrong"})
    try:
        fields = {"attempt_id": attempt_id, "intent": intent}
        if intent != "open":
            fields.update(profile_id=profile_id, storage=storage or ui.chatgpt.initial_storage)
        body = urlencode(fields)
        conn.request("POST", target, body, {"Content-Type": "application/x-www-form-urlencoded", "Sec-Fetch-Mode": mode})
        response = conn.getresponse()
        return response.status, response.headers, response.read()
    finally:
        conn.close()


def attempt_status(ui, attempt_id):
    return request(ui, "/api/chatgpt/status?" + urlencode({"attempt_id": attempt_id}))


def await_state(ui, attempt_id, expected):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = attempt_status(ui, attempt_id)
        if result["state"] == expected:
            return result
        time.sleep(0.01)
    pytest.fail(f"expected {expected}, saw {result['state']}")


def browser_sign_in(ui, fake, *, profile_id="", intent="sign_in", storage=None, **callback):
    attempt_id = uuid.uuid4().hex
    assert navigate(ui, attempt_id, intent=intent, profile_id=profile_id, storage=storage)[0] == 303
    attempt = ui.chatgpt.sign_in.attempt
    assert fake.browser(attempt, **callback)[0][0] == 200
    result = await_state(ui, attempt_id, "completed")
    return result["profile_id"]


def account_status(ui, profile_id=None, *, storage=None):
    query = {"storage": storage or ui.chatgpt.initial_storage}
    if profile_id:
        query["profile_id"] = profile_id
    return request(ui, "/api/chatgpt/status?" + urlencode(query))


def save(ui, profile, model="gpt-test", *, storage=None):
    return request(ui, "/api/config", {"kind": CHATGPT, "profile_id": profile, "model": model,
                                       "storage": storage or ui.chatgpt.initial_storage})


def test_secure_probe_is_local_metadata_only_and_authorization_rechecks(chatgpt_fake, fake_keyring, tmp_path):
    state = tmp_path / "ui"
    path = "/api/chatgpt/secure-availability"
    with running_ui(state, storage=None) as ui:
        assert status_of(lambda: request(ui, path, token=False)) == 403
        assert request(ui, path) == {"available": True}
        assert not state.exists() and not fake_keyring.calls and not chatgpt_fake.requests
        fake_keyring.locked = True
        error = refuse(ui, path, None)
        assert error["reason"] == "secure_storage_unavailable" and error["diagnostic"] == "collection_locked"
        assert not state.exists()
        status, headers, body = navigate(ui, uuid.uuid4().hex, storage="secure")
        assert status >= 400 and "Location" not in headers and b"collection_locked" in body
        assert not fake_keyring.calls and not chatgpt_fake.requests


def test_saved_secure_outage_keeps_reference(chatgpt_fake, fake_keyring, tmp_path):
    state = tmp_path / "ui"
    with running_ui(state) as ui:
        profile = browser_sign_in(ui, chatgpt_fake)
        save(ui, profile)
        preference = (state / "connection.json").read_bytes()
    fake_keyring.locked = True
    chatgpt_fake.requests.clear()
    with running_ui(state, storage=None) as ui:
        snapshot = request(ui, "/api/state")
        assert snapshot["chatgpt_saved_storage"] == "secure" and snapshot["profile_id"] == profile
        assert not snapshot["chatgpt_ready"]
        assert refuse(ui, "/api/chatgpt/secure-availability", None)["diagnostic"] == "collection_locked"
        assert (state / "connection.json").read_bytes() == preference and not chatgpt_fake.requests


def refuse(ui, path, body, *, status=400):
    with pytest.raises(HTTPError) as info:
        request(ui, path, body)
    assert info.value.code == status
    return json.load(info.value)


def test_base_routes_do_not_initialize_chatgpt(tmp_path, make_server):
    state_dir = tmp_path / "would-be-state"
    with running_ui(state_dir) as ui:
        assert request(ui, "/api/state")["kind"] == "lmstudio"
        configure(ui, make_server())
        assert not ui.chatgpt.accounts
        assert not state_dir.exists()
    proc = subprocess.run([sys.executable, "-c", "import sys; import ui.server; "
                          "assert not {'jwt', 'oauthlib', 'keyring', 'secretstorage'} & sys.modules.keys()"],
                          capture_output=True)
    assert proc.returncode == 0, proc.stderr.decode()


def test_private_state_and_explicit_storage(chat_ui, fake_keyring, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert chatgpt_state_dir() == tmp_path / "modelspell-ui"
    fake_keyring.locked = True
    attempt_id = uuid.uuid4().hex
    assert navigate(chat_ui, attempt_id)[0] == 400
    error = attempt_status(chat_ui, attempt_id)
    assert error["reason"] == "secure_storage_unavailable"
    assert "Use this session" in error["error"]
    assert request(chat_ui, "/api/state")["kind"] == "lmstudio"
    fake_keyring.locked = False
    destination = tmp_path / "destination"
    destination.mkdir(mode=0o700)
    alias = tmp_path / "alias"
    alias.symlink_to(destination, target_is_directory=True)
    with running_ui(alias) as ui:
        error = refuse(ui, "/api/chatgpt/status?storage=secure", None)
        assert error["reason"] == "state_directory"
        assert not list(destination.iterdir())


def test_navigation_protection_and_terminal_reopen(chat_ui, chatgpt_fake, fake_keyring, capsys):
    from chatgpt_fake import IDENTITY_SCOPE

    ui = chat_ui
    for path, body in (("/api/chatgpt/status", None), ("/api/chatgpt/cancel", {}),
                       ("/api/chatgpt/sign-out", {})):
        assert status_of(lambda: request(ui, path, body, token=False)) == 403
        assert status_of(lambda: request(ui, path + "?t=wrong", body, token=False)) == 403
    attempt_id = uuid.uuid4().hex
    assert navigate(ui, attempt_id, token=False)[0] == 403
    assert navigate(ui, attempt_id, mode="cors")[0] == 400
    assert not ui.chatgpt.accounts
    profile = browser_sign_in(ui, chatgpt_fake, scope=IDENTITY_SCOPE)
    code, headers, body = navigate(ui, attempt_id, intent="consent", profile_id=profile)
    assert code == 303 and body == b""
    assert headers["cache-control"] == "no-store" and headers["referrer-policy"] == "no-referrer"
    location = headers["location"]
    parts = urlsplit(location)
    assert (parts.scheme, parts.netloc) == ("https", "auth.openai.com")
    hint = parse_qs(parts.query)["id_token_hint"][0]
    assert ui.token not in location
    assert navigate(ui, attempt_id, intent="open")[1]["location"] == location
    cache_accesses = len(fake_keyring.calls)
    assert attempt_status(ui, attempt_id)["state"] == "pending"
    assert len(fake_keyring.calls) == cache_accesses
    for snapshot in (account_status(ui), request(ui, "/api/state")):
        serialized = json.dumps(snapshot)
        assert hint not in serialized and location not in serialized and "person@example.test" not in serialized
    request(ui, "/api/chatgpt/cancel", {"attempt_id": attempt_id})
    await_state(ui, attempt_id, "cancelled")
    assert navigate(ui, attempt_id, intent="open")[0] == 409
    assert browser_sign_in(ui, chatgpt_fake, intent="consent", profile_id=profile) == profile
    assert navigate(ui, attempt_id, intent="consent", profile_id=profile)[0] == 409
    logs = capsys.readouterr()
    assert hint not in logs.out + logs.err and location not in logs.out + logs.err


def test_cancel_during_initialization_and_retry(chat_ui, monkeypatch):
    ui = chat_ui
    real_manager = ui.chatgpt.account_manager
    initializing, release = threading.Event(), threading.Event()

    def delayed_manager(storage):
        initializing.set()
        assert release.wait(5)
        return real_manager(storage)

    monkeypatch.setattr(ui.chatgpt, "account_manager", delayed_manager)
    first, second = uuid.uuid4().hex, uuid.uuid4().hex
    replies = []
    thread = threading.Thread(target=lambda: replies.append(navigate(ui, first)[0]))
    thread.start()
    try:
        assert initializing.wait(5)
        assert navigate(ui, second)[0] == 409
        assert request(ui, "/api/chatgpt/cancel", {"attempt_id": first})["state"] == "cancelling"
    finally:
        release.set()
        thread.join(timeout=6)
    assert replies == [400]
    assert await_state(ui, first, "cancelled")["reason"] == "sign_in_cancelled"
    assert not real_manager("secure").list_profiles()
    assert navigate(ui, second)[0] == 303


def test_shutdown_during_initialization_refuses_redirect(chat_ui, monkeypatch):
    ui = chat_ui
    real_manager = ui.chatgpt.account_manager
    initializing, release = threading.Event(), threading.Event()

    def delayed_manager(storage):
        initializing.set()
        assert release.wait(5)
        return real_manager(storage)

    monkeypatch.setattr(ui.chatgpt, "account_manager", delayed_manager)
    attempt_id = uuid.uuid4().hex
    replies = []
    thread = threading.Thread(target=lambda: replies.append(navigate(ui, attempt_id)[0]))
    thread.start()
    try:
        assert initializing.wait(5)
        ui.chatgpt.close()
    finally:
        release.set()
        thread.join(timeout=6)
    assert replies == [400]
    assert await_state(ui, attempt_id, "cancelled")["reason"] == "sign_in_cancelled"
    assert not ui.chatgpt.accounts


def test_expiry_and_shutdown_close_pending_attempt(chat_ui, monkeypatch):
    import modelspell.chatgpt as library

    ui = chat_ui
    monkeypatch.setattr(library, "ATTEMPT_LIFETIME", 0.05)
    expired = uuid.uuid4().hex
    assert navigate(ui, expired)[0] == 303
    assert await_state(ui, expired, "expired")["reason"] == "sign_in_expired"
    assert navigate(ui, expired, intent="open")[0] == 409
    monkeypatch.setattr(library, "ATTEMPT_LIFETIME", 300)
    pending = uuid.uuid4().hex
    assert navigate(ui, pending)[0] == 303
    worker = ui.chatgpt.sign_in.worker
    ui.chatgpt.close()
    assert not worker.is_alive()
    assert attempt_status(ui, pending)["state"] == "cancelled"


def test_discovery_reconsent_save_stream_and_returning_sign_in(chat_ui, chatgpt_fake, fake_keyring):
    from chatgpt_fake import IDENTITY_SCOPE

    ui = chat_ui
    profile = browser_sign_in(ui, chatgpt_fake, scope=IDENTITY_SCOPE)
    assert account_status(ui)["selected"]["credential_state"] == "identity_only"
    draft = {"kind": CHATGPT, "profile_id": profile, "storage": "secure"}
    assert refuse(ui, "/api/models", draft)["reason"] == "plan_permission_missing"
    assert refuse(ui, "/api/config", {**draft, "model": "gpt-test"})["reason"] == "plan_permission_missing"
    assert browser_sign_in(ui, chatgpt_fake, profile_id=profile, intent="consent") == profile
    assert [model["id"] for model in request(ui, "/api/models", draft)["models"]] == ["gpt-test"]
    assert request(ui, "/api/state")["kind"] == "lmstudio"
    state = save(ui, profile)
    assert state["chatgpt_ready"] and state["profile_id"] == profile
    assert "off" not in state["supported"] and not state["key_set"]
    assert refuse(ui, "/api/checks", {})["reason"] == "owner_checks"
    body = {"prompt": "Synthetic UI test", "chatgpt_connection_id": state["chatgpt_connection_id"]}
    stream = all_events(request(ui, "/api/complete", body, raw=True))
    assert [event["type"] for event in stream] == ["started", "text", "text", "result"]
    assert stream[-1]["result"]["model"] == "gpt-test"
    assert len([item for item in chatgpt_fake.requests if item["path"] == "/v1/responses"]) == 1
    result = request(ui, "/api/chatgpt/sign-out", {"profile_id": profile, "storage": "secure"})
    assert result == {"local_cleared": True, "restart_safe": True, "remote_confirmed": True}
    assert refuse(ui, "/api/complete", body, status=409)["reason"] == "account_changed"
    assert not request(ui, "/api/state")["chatgpt_ready"]
    assert browser_sign_in(ui, chatgpt_fake, profile_id=profile) == profile
    assert len(account_status(ui)["profiles"]) == 1


_UI_PROCESS = """
import json, sys, threading
sys.path.insert(0, sys.argv[1])
from chatgpt_fake import FakeKeyring, install_keyring
from modelspell import _plan
from ui.server import UIServer
_plan._resolve_url = lambda url: sys.argv[3] + url.split(".com", 1)[1]
install_keyring(None, FakeKeyring(sys.argv[4]))
with UIServer(chatgpt_dir=sys.argv[2], chatgpt_storage=sys.argv[5]) as server:
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    print(json.dumps({"server_address": server.server_address, "token": server.token}), flush=True)
    sys.stdin.read()
    server.shutdown()
    worker.join()
"""


@contextmanager
def running_ui_process(path, fake, storage):
    keyring = path.parent / "synthetic-vault.json"
    proc = subprocess.Popen([sys.executable, "-c", _UI_PROCESS, str(Path(__file__).parent),
                             str(path), fake.base, str(keyring), storage],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        with selectors.DefaultSelector() as ready:
            ready.register(proc.stdout, selectors.EVENT_READ)
            assert ready.select(8), "isolated UI did not start"
            metadata = proc.stdout.readline()
            assert metadata, "isolated UI exited at startup"
        yield SimpleNamespace(**json.loads(metadata),
                              chatgpt=SimpleNamespace(initial_storage=storage))
    finally:
        try:
            proc.communicate(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
        assert proc.returncode == 0, "isolated UI did not shut down cleanly"


def sign_in_over_http(ui, fake, *, storage):
    attempt_id = uuid.uuid4().hex
    status, headers, _ = navigate(ui, attempt_id, storage=storage)
    assert status == 303
    attempt = SimpleNamespace(authorization_url=headers["Location"])
    assert fake.browser(attempt)[0][0] == 200
    return await_state(ui, attempt_id, "completed")["profile_id"]


@pytest.mark.parametrize("storage,restored", [("file", True), ("secure", True), ("session", False)])
def test_restart_restores_persistent_connection(chatgpt_fake, tmp_path, storage, restored):
    path = tmp_path / "state"
    with running_ui_process(path, chatgpt_fake, storage) as ui:
        profile = sign_in_over_http(ui, chatgpt_fake, storage=storage)
        save(ui, profile, model="other-model", storage=storage)
    chatgpt_fake.requests.clear()
    with running_ui_process(path, chatgpt_fake, "session") as ui:
        state = request(ui, "/api/state")
        assert state["chatgpt_initial_storage"] == "session"
        assert not chatgpt_fake.requests
        if restored:
            assert (state["kind"], state["model"], state["profile_id"]) == (CHATGPT, "other-model", profile)
            assert state["chatgpt_ready"] and state["chatgpt_saved_storage"] == storage
            chatgpt_fake.responses.append((404, {"error": {"code": "model_not_found"}}))
            stream = all_events(request(ui, "/api/complete", {"prompt": "Synthetic",
                                "chatgpt_connection_id": state["chatgpt_connection_id"]}, raw=True))
            assert stream[-1]["reason"] == "model_unavailable"
            assert [r["path"] for r in chatgpt_fake.requests] == ["/v1/responses"]
            assert not request(ui, "/api/state")["chatgpt_ready"]
            assert not (path / "connection.json").exists()
        else:
            assert state["kind"] == "lmstudio" and state["model"] == ""
        account = account_status(ui, storage=storage)["selected"]
        assert account["id"] == profile and account["plan_access_granted"] is restored
        assert len(account_status(ui, storage=storage)["profiles"]) == 1


@pytest.mark.parametrize("storage", ["file", "secure"])
def test_draft_guidance_and_direct_authorization_enforcement(chat_ui, chatgpt_fake, fake_keyring, monkeypatch,
                                                             storage):
    profile = browser_sign_in(chat_ui, chatgpt_fake, storage=storage)
    manager = chat_ui.chatgpt.account_manager(storage)
    query = urlencode({"storage": storage, "profile_id": profile})
    path = "/api/chatgpt/status?" + query
    assert "save" not in request(chat_ui, path)["guidance"]["actions"]
    assert "save" in request(chat_ui, path + "&model_selected=1")["guidance"]["actions"]
    assert refuse(chat_ui, "/api/chatgpt/status?storage=file&model_selected=1", None)["reason"] == "invalid_request"
    chatgpt_fake.requests.clear()

    def unexpected_attempt(**kwargs):
        pytest.fail("disallowed authorization reached start_sign_in")

    monkeypatch.setattr(manager, "start_sign_in", unexpected_attempt)
    for intent in ("sign_in", "consent"):
        assert navigate(chat_ui, uuid.uuid4().hex, intent=intent, profile_id=profile, storage=storage)[0] == 409
    if storage == "file":
        # Leave an ambiguous record so the account requires cleanup before it can sign in again.
        secret = manager._root / "credentials" / f"{profile}.json"
        secret.chmod(0o644)
        result = request(chat_ui, "/api/chatgpt/sign-out", {"profile_id": profile, "storage": storage})
        assert not result["local_cleared"]
        assert "retry_cleanup" in request(chat_ui, path)["guidance"]["actions"]
        assert navigate(chat_ui, uuid.uuid4().hex, profile_id=profile, storage=storage)[0] == 409
    assert not chatgpt_fake.requests


def test_cross_manager_sign_out_before_save_publication(chatgpt_fake, tmp_path, monkeypatch):
    from modelspell.chatgpt import ChatGPTAccounts, connection_info
    from ui.server import CHATGPT_APP

    state = tmp_path / "state"
    with running_ui(state, storage="file") as ui:
        profile = browser_sign_in(ui, chatgpt_fake, storage="file")
        manager = ui.chatgpt.account_manager("file")
        original = manager.save_connection

        def sign_out_before_publication(handle, model):
            binding = original(handle, model)
            with ChatGPTAccounts(CHATGPT_APP, state_dir=state, storage="file") as other:
                assert other.sign_out(other.resolve_profile(profile)).restart_safe
            return binding

        monkeypatch.setattr(manager, "save_connection", sign_out_before_publication)
        config = {"kind": CHATGPT, "profile_id": profile, "model": "gpt-test", "storage": "file"}
        assert refuse(ui, "/api/config", config)["reason"] == "signed_out"
        assert request(ui, "/api/state")["chatgpt_connection_id"] is None
        assert connection_info(CHATGPT_APP, state_dir=state).saved is None


def test_refusals_and_quota_do_not_dispatch_elsewhere(chat_ui, chatgpt_fake, monkeypatch):
    import modelspell

    ui = chat_ui
    profile = browser_sign_in(ui, chatgpt_fake)
    config = {"kind": CHATGPT, "profile_id": profile, "model": "gpt-test", "storage": "secure"}
    assert refuse(ui, "/api/config", {**config, "model": ""})["reason"] == "model_required"
    assert refuse(ui, "/api/models", {"kind": CHATGPT, "profile_id": "unknown", "storage": "secure"})["reason"] == "unknown_profile"
    for override in ("base_url", "api_key", "api_key_env", "headers", "profile"):
        assert refuse(ui, "/api/models", {**config, override: "synthetic"})["reason"] == "endpoint_override"
        assert refuse(ui, "/api/config", {**config, override: "synthetic"})["reason"] == "endpoint_override"
    state = save(ui, profile)
    body = {"prompt": "Test", "chatgpt_connection_id": state["chatgpt_connection_id"]}
    assert all_events(request(ui, "/api/complete", {**body, "settings": {"reasoning": "off"}}, raw=True))[-1][
        "reason"] == "unsupported_setting"
    assert not [item for item in chatgpt_fake.requests if item["path"] == "/v1/responses"]
    chatgpt_fake.responses.append((429, {"error": {"code": "subscription_sharing_usage_limit_exceeded",
                                                     "message": "SYNTHETIC_RAW_PROVIDER_BODY"}}))
    error = all_events(request(ui, "/api/complete", body, raw=True))[-1]
    assert error["reason"] == "usage_limit"
    assert "SYNTHETIC_RAW_PROVIDER_BODY" not in error["error"]
    assert request(ui, "/api/state")["chatgpt_ready"]
    assert len([item for item in chatgpt_fake.requests if item["path"] == "/v1/responses"]) == 1

    def fail_discovery(endpoint):
        raise modelspell.ConnectError("SYNTHETIC_RAW_PROVIDER_BODY")

    monkeypatch.setattr(modelspell, "list_models", fail_discovery)
    error = refuse(ui, "/api/models", config)
    assert "SYNTHETIC_RAW_PROVIDER_BODY" not in error["error"]
    assert request(ui, "/api/state")["chatgpt_ready"]


def test_racing_save_and_sign_out_cannot_restore_binding(chat_ui, chatgpt_fake, fake_keyring, monkeypatch):
    ui = chat_ui
    profile = browser_sign_in(ui, chatgpt_fake)
    manager = ui.chatgpt.account_manager("secure")
    original = manager.save_connection
    validated, release = threading.Event(), threading.Event()

    def delayed_save(profile, model):
        result = original(profile, model)
        validated.set()
        assert release.wait(5)
        return result

    monkeypatch.setattr(manager, "save_connection", delayed_save)
    config = {"kind": CHATGPT, "profile_id": profile, "model": "gpt-test", "storage": "secure"}
    replies = []
    thread = threading.Thread(target=lambda: replies.append(status_of(lambda: request(ui, "/api/config", config))))
    thread.start()
    try:
        assert validated.wait(5)
        fake_keyring.fail_delete = True
        chatgpt_fake.revoke_status = 503
        result = request(ui, "/api/chatgpt/sign-out", {"profile_id": profile, "storage": "secure"})
        assert not result["local_cleared"] and not result["remote_confirmed"]
    finally:
        release.set()
        thread.join(timeout=6)
    assert replies == [409]
    assert request(ui, "/api/state")["kind"] == "lmstudio"
    fake_keyring.fail_delete = False
    assert request(ui, "/api/chatgpt/sign-out", {"profile_id": profile, "storage": "secure"})["local_cleared"]


def test_multiple_registrations_require_choice_and_other_sign_out_preserves_binding(chat_ui, chatgpt_fake):
    from chatgpt_fake import sign_in

    ui = chat_ui
    primary = browser_sign_in(ui, chatgpt_fake)
    secondary = sign_in(chatgpt_fake, ui.chatgpt.account_manager("secure"), sub="user-2")
    assert account_status(ui)["selected"] is None
    assert navigate(ui, uuid.uuid4().hex)[0] == 400
    assert account_status(ui, primary)["selected"]["id"] == primary
    state = save(ui, primary)
    request(ui, "/api/chatgpt/sign-out", {"profile_id": secondary.id, "storage": "secure"})
    active = request(ui, "/api/state")
    assert active["chatgpt_ready"] and active["chatgpt_connection_id"] == state["chatgpt_connection_id"]
    new = save(ui, primary)
    assert new["chatgpt_connection_id"] != active["chatgpt_connection_id"]
    assert refuse(ui, "/api/complete", {"prompt": "Stale", "chatgpt_connection_id": active["chatgpt_connection_id"]},
                  status=409)["reason"] == "account_changed"


def test_stop_chatgpt_stream(chat_ui, chatgpt_fake):
    from chatgpt_fake import sse, text_events

    ui = chat_ui
    profile = browser_sign_in(ui, chatgpt_fake)
    state = save(ui, profile)
    arrived, release = threading.Event(), threading.Event()

    def slow_stream(handler):
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        handler.wfile.write(sse(text_events()[0]))
        handler.wfile.flush()
        arrived.set()
        release.wait(5)

    chatgpt_fake.responses.append(slow_stream)
    body = {"prompt": "Synthetic stop test", "chatgpt_connection_id": state["chatgpt_connection_id"]}
    try:
        with request(ui, "/api/complete", body, raw=True) as response:
            started = json.loads(response.readline())
            assert arrived.wait(5)
            assert request(ui, "/api/complete/stop", {"id": started["id"]})["stopping"]
            assert all_events(response)[-1]["type"] == "cancelled"
    finally:
        release.set()


def test_attempt_diagnostic_and_provisional_registration(chat_ui, chatgpt_fake):
    chatgpt_fake.id_overrides = {"nonce": None}
    attempt_id = uuid.uuid4().hex
    assert navigate(chat_ui, attempt_id)[0] == 303
    (code, _), _ = chatgpt_fake.browser(chat_ui.chatgpt.sign_in.attempt)
    assert code == 200
    failure = await_state(chat_ui, attempt_id, "failed")
    assert (failure["reason"], failure["diagnostic"], failure["storage"]) == (
        "identity_invalid", "nonce_invalid", "secure")
    snapshot = account_status(chat_ui)
    assert len(snapshot["profiles"]) == 1
    assert snapshot["selected"]["credential_state"] == "signed_out"
    assert not any(r["path"].startswith("/v1/") for r in chatgpt_fake.requests)


def test_storage_detail_survives_manager_setup_failure(tmp_path, monkeypatch, chatgpt_fake):
    from modelspell import chatgpt

    def missing_bus():
        raise chatgpt._StorageError(diagnostic="session_bus_unavailable")
    monkeypatch.setattr(chatgpt, "_open_secret_service", missing_bus)
    with running_ui(tmp_path / "ui") as ui:
        startup = request(ui, "/api/state")
        assert startup["chatgpt_initial_storage"] == "secure" and startup["chatgpt_dir_overridden"]
        assert not ui.chatgpt.accounts
        with pytest.raises(HTTPError) as info:
            account_status(ui)
        failure = json.load(info.value)
        assert failure["storage"] == "secure"
        assert failure["diagnostic"] == "session_bus_unavailable"
        assert "D-Bus" in failure["error"]


def test_unflagged_storage_chooser_and_in_process_recovery(tmp_path, monkeypatch, chatgpt_fake):
    from modelspell import chatgpt

    probes = []

    def unavailable():
        probes.append(True)
        raise chatgpt._StorageError(diagnostic="secret_service_unavailable")

    monkeypatch.setattr(chatgpt, "_open_secret_service", unavailable)
    directory = tmp_path / "unflagged"
    with running_ui(directory, storage=None) as ui:
        state = request(ui, "/api/state")
        assert state["chatgpt_initial_storage"] == "file" and state["chatgpt_saved_storage"] is None
        assert refuse(ui, "/api/chatgpt/status", None)["reason"] == "storage_required"
        assert not directory.exists() and not probes
        failure = refuse(ui, "/api/chatgpt/status?storage=secure", None)
        assert failure["diagnostic"] == "secret_service_unavailable"
        assert type(failure["server_time_ms"]) is int
        assert probes == [True]
        assert account_status(ui, storage="session")["profiles"] == []
        profile = browser_sign_in(ui, chatgpt_fake, storage="session")
        assert account_status(ui, storage="session")["selected"]["id"] == profile
        assert len(probes) == 1
        assert not any(request["path"].startswith("/v1/") for request in chatgpt_fake.requests)


def test_draft_mode_isolated_from_saved_mode_and_pending_attempt(chat_ui, chatgpt_fake):
    ui = chat_ui
    secure = browser_sign_in(ui, chatgpt_fake, storage="secure")
    saved = save(ui, secure, storage="secure")
    assert saved["chatgpt_saved_storage"] == "secure"
    assert account_status(ui, storage="session")["selected"] is None
    attempt_id = uuid.uuid4().hex
    assert navigate(ui, attempt_id, storage="session")[0] == 303
    snapshot = account_status(ui, storage="secure")
    assert snapshot["attempt"] is None and snapshot["other_mode_busy"]
    assert navigate(ui, uuid.uuid4().hex, storage="secure", profile_id=secure)[0] == 409
    conflict = "/api/chatgpt/status?" + urlencode({"attempt_id": attempt_id, "storage": "secure"})
    assert refuse(ui, conflict, None)["reason"] == "invalid_request"
    assert refuse(ui, "/api/chatgpt/cancel", {"attempt_id": attempt_id, "storage": "secure"})["reason"] == "invalid_request"
    assert navigate(ui, attempt_id, intent="open")[0] == 303
    assert chatgpt_fake.browser(ui.chatgpt.sign_in.attempt)[0][0] == 200
    session = await_state(ui, attempt_id, "completed")["profile_id"]
    assert session != secure
    assert request(ui, "/api/state")["chatgpt_connection_id"] == saved["chatgpt_connection_id"]
    wrong = {"kind": CHATGPT, "profile_id": secure, "storage": "session"}
    assert refuse(ui, "/api/models", wrong)["reason"] == "unknown_profile"
    assert refuse(ui, "/api/config", {**wrong, "model": "gpt-test"})["reason"] == "unknown_profile"
    body = {"prompt": "synthetic saved secure", "chatgpt_connection_id": saved["chatgpt_connection_id"]}
    for key in ("storage", "profile_id", "kind", "endpoint", "model"):
        assert refuse(ui, "/api/complete", {**body, key: "session"})["reason"] == "endpoint_override"
    assert all_events(request(ui, "/api/complete", body, raw=True))[-1]["type"] == "result"
    session_saved = save(ui, session, storage="session")
    assert account_status(ui, storage="secure")["selected"]["plan_access_granted"]
    assert request(ui, "/api/state")["chatgpt_connection_id"] == session_saved["chatgpt_connection_id"]
    assert session_saved["chatgpt_initial_storage"] == "secure"
    assert session_saved["chatgpt_saved_storage"] == "session"
    assert refuse(ui, "/api/chatgpt/status?storage=secure&storage=session", None)["reason"] == "invalid_request"


def test_same_account_ui_reauthorization_rebinds_saved_model(chatgpt_fake, tmp_path):
    from pathlib import Path
    import json

    path = tmp_path / "state"
    with running_ui(path, storage="file") as ui:
        profile = browser_sign_in(ui, chatgpt_fake, storage="file")
        old = save(ui, profile, model="saved-model", storage="file")
        secret = Path(path / "modelspell-chatgpt" / "credentials" / f"{profile}.json")
        value = json.loads(secret.read_text())
        value["renewal_in_progress"] = True
        secret.write_text(json.dumps(value))
        assert not request(ui, "/api/state")["chatgpt_ready"]
        assert browser_sign_in(ui, chatgpt_fake, profile_id=profile, storage="file") == profile
        state = request(ui, "/api/state")
        assert state["chatgpt_ready"] and state["model"] == "saved-model"
        assert state["chatgpt_connection_id"] != old["chatgpt_connection_id"]
        assert not any(r["path"].startswith("/v1/") for r in chatgpt_fake.requests)


@pytest.mark.parametrize("fault", ["permissions", "scan"])
def test_failed_registration_scan_blocks_new_login(chat_ui, chatgpt_fake, monkeypatch, fault):
    import os

    profile = browser_sign_in(chat_ui, chatgpt_fake, storage="file")
    manager = chat_ui.chatgpt.account_manager("file")
    directory = manager._root / "registrations"
    chatgpt_fake.requests.clear()

    listdir = os.listdir

    def failed_scan(fd="."):
        if isinstance(fd, int) and os.path.samestat(os.fstat(fd), directory.stat()):
            raise OSError("synthetic scan failure")
        return listdir(fd)

    with monkeypatch.context() as patch:
        patch.setattr(manager, "start_sign_in", lambda **kw: pytest.fail("unexpected authorization"))
        if fault == "permissions":
            directory.chmod(0)
        else:
            patch.setattr(os, "listdir", failed_scan)
        try:
            error = refuse(chat_ui, "/api/chatgpt/status?storage=file", None)
            assert error["reason"] == "unusable_record" and "sign_in" not in error["actions"]
            status, headers, _ = navigate(chat_ui, uuid.uuid4().hex, storage="file")
            assert status == 400 and "Location" not in headers
            if fault == "scan":
                assert account_status(chat_ui, profile, storage="file")["selected"]["signed_in"]
        finally:
            directory.chmod(0o700)
    assert account_status(chat_ui, storage="file")["selected"]["id"] == profile
    assert not chatgpt_fake.requests
