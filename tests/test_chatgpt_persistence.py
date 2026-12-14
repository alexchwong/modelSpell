"""Risky persistence checks using only synthetic provider sessions and private state."""
import json
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
import sys
import time

import pytest

import modelspell
from modelspell import chatgpt


APP = "Persistence test"


def open_file(path):
    return chatgpt.ChatGPTAccounts(APP, state_dir=path, storage="file")


def secret_path(state, profile):
    return state / "modelspell-chatgpt" / "credentials" / f"{profile.id}.json"


def change_record(path, **fields):
    path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))


@pytest.mark.parametrize("storage", ["file", "secure", "session"])
def test_stale_handle_refuses_changed_registration_mode(chatgpt_fake, fake_keyring, tmp_path, storage):
    from chatgpt_fake import sign_in

    state = tmp_path / "state"
    with chatgpt.ChatGPTAccounts(APP, state_dir=state, storage=storage) as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        registration = secret_path(state, profile).parent.parent / "registrations" / f"{profile.id}.json"
        other = "session" if storage != "session" else "file"
        change_record(registration, storage=other)
        original = registration.read_bytes()
        chatgpt_fake.requests.clear()
        for operation in (
            lambda: accounts.status(profile),
            lambda: accounts.resolve_profile(profile.id),
            lambda: accounts.save_connection(profile, "chosen"),
            lambda: accounts.start_sign_in(profile=profile),
            lambda: modelspell.list_models(modelspell.Endpoint(kind="chatgpt_plan", profile=profile)),
        ):
            with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
                operation()
            assert exc.value.reason == "unknown_profile"
        assert not accounts.list_profiles()
        result = accounts.sign_out(profile)
        assert not result.local_cleared and not result.remote_confirmed
        assert registration.read_bytes() == original and not chatgpt_fake.requests
        assert not (state / "connection.json").exists()


@pytest.mark.parametrize("fields", [
    {"schema": True}, {"version": "invalid"}, {"version": True}, {"version": 0}, {"generation": True},
    {"selection_since": True}, {"selection_since": 2}, {"scope": [chatgpt.PLAN_SCOPE, False]},
    {"refresh_token": {"unexpected": "value"}}, {"renewal_in_progress": "false"}, {"unusable": "false"},
])
@pytest.mark.parametrize("mode", ["file", "secure"])
@pytest.mark.parametrize("due", [False, True])
def test_malformed_record_refuses_before_use(chatgpt_fake, fake_keyring, tmp_path, fields, mode, due):
    from chatgpt_fake import sign_in

    state = tmp_path / "state"
    with chatgpt.ChatGPTAccounts(APP, state_dir=state, storage=mode) as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        saved = accounts.save_connection(profile, "gpt-test").reference
        preference = state / "connection.json"
        path = secret_path(state, profile)
        registration = path.parent.parent / "registrations" / f"{profile.id}.json"
        original = (registration.read_bytes(), preference.read_bytes())
        changes = {"expires_at": 1, **fields} if due else fields
        if mode == "file":
            change_record(path, **changes)
            read = path.read_bytes
            reason = "file_storage_unavailable"
        else:
            (key, record), = fake_keyring.records().items()
            fake_keyring.data[key] = json.dumps(dict(record, **changes))

            def read():
                return fake_keyring.data[key]

            reason = "reauthorization_required"
        malformed = read()
        chatgpt_fake.requests.clear()
        fake_keyring.calls.clear()
        status = accounts.status(profile)
        assert status.credential_state == reason
        assert not (status.renewable or status.signed_in or status.plan_access_granted)
        with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
            modelspell.list_models(modelspell.Endpoint(kind="chatgpt_plan", profile=profile))
        assert exc.value.reason == reason
        if mode == "file":
            assert exc.value.diagnostic == "unreadable_record"
        with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
            accounts.restore_connection(saved)
        assert exc.value.reason == reason
        assert not chatgpt_fake.requests and read() == malformed
        assert all(action == "get" for action, _ in fake_keyring.calls)
        assert (registration.read_bytes(), preference.read_bytes()) == original


def test_legacy_secure_rotation_and_malformed_record_recovery(chatgpt_fake, fake_keyring, tmp_path):
    from chatgpt_fake import sign_in

    with chatgpt.ChatGPTAccounts(APP, state_dir=tmp_path, storage="secure") as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        saved = accounts.save_connection(profile, "gpt-test").reference
        (key, record), = fake_keyring.records().items()
        record.pop("selection_since")
        fake_keyring.data[key] = json.dumps(dict(record, expires_at=1))
        assert accounts.restore_connection(saved).profile == profile
        endpoint = modelspell.Endpoint(kind="chatgpt_plan", profile=profile)
        assert modelspell.list_models(endpoint)
        assert chatgpt_fake.refresh_count == 1 and fake_keyring.records()[key]["version"] == 2

        fake_keyring.data[key] = "{"
        assert accounts.status(profile).credential_state == "reauthorization_required"
        with pytest.raises(chatgpt.ChatGPTAuthError, match="reauthorized"):
            modelspell.list_models(endpoint)
        profile = sign_in(chatgpt_fake, accounts, profile=profile)
        with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
            accounts.restore_connection(saved)
        assert exc.value.reason == "connection_changed"

        fake_keyring.data[key] = json.dumps(dict(fake_keyring.records()[key], refresh_token={"bad": "value"}))
        chatgpt_fake.requests.clear()
        result = accounts.sign_out(profile)
        assert result.local_cleared and result.restart_safe and not result.remote_confirmed
        assert key not in fake_keyring.data and not chatgpt_fake.requests


@pytest.mark.parametrize("change", ["remove", "sign_out", "repair", "retain"])
def test_secure_reauthorization_after_corruption(chatgpt_fake, fake_keyring, tmp_path, monkeypatch, change):
    from chatgpt_fake import sign_in

    with chatgpt.ChatGPTAccounts(APP, state_dir=tmp_path, storage="secure") as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        saved = accounts.save_connection(profile, "gpt-test").reference
        (key, original), = fake_keyring.data.items()
        fake_keyring.data[key] = (json.dumps(dict(json.loads(original), version="invalid"))
                                  if change == "repair" else "{")
        attempt = accounts.start_sign_in(profile=profile)
        if change == "remove":
            del fake_keyring.data[key]
        elif change == "sign_out":
            def fail_write(*args, **kwargs):
                raise OSError("synthetic invalidation failure")

            with chatgpt.ChatGPTAccounts(APP, state_dir=tmp_path, storage="secure") as other:
                monkeypatch.setattr(other, "_write_meta", fail_write)
                result = other.sign_out(other.resolve_profile(profile.id))
                assert result.local_cleared and not result.restart_safe
        elif change == "repair":
            fake_keyring.data[key] = original
        assert chatgpt_fake.browser(attempt)[0][0] == 200
        if change in ("remove", "sign_out"):
            with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
                attempt.wait(timeout=10)
            assert exc.value.reason == "sign_in_finished" and key not in fake_keyring.data
        else:
            assert accounts.status(attempt.wait(timeout=10)).plan_access_granted
            with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
                accounts.restore_connection(saved)
            assert exc.value.reason == "connection_changed"


@pytest.mark.parametrize("mode", ["file", "secure"])
@pytest.mark.parametrize("change", [False, True])
def test_reauthorization_over_interrupted_successor(chatgpt_fake, fake_keyring, tmp_path, monkeypatch, mode, change):
    from chatgpt_fake import sign_in

    def fail_write(*args, **kwargs):
        raise OSError("synthetic registration write failure")

    def fail_delete(*args, **kwargs):
        raise chatgpt._FileStorageError()

    with chatgpt.ChatGPTAccounts(APP, state_dir=tmp_path, storage=mode) as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        saved = accounts.save_connection(profile, "gpt-test").reference
        with monkeypatch.context() as failure:
            failure.setattr(accounts, "_write_meta", fail_write)
            if mode == "file":
                failure.setattr(accounts._store, "delete", fail_delete)
            else:
                failure.setattr(fake_keyring, "fail_delete", True)
            with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
                sign_in(chatgpt_fake, accounts, profile=profile)
            assert exc.value.reason == "state_write_failed"

        assert accounts.status(profile).credential_state == "signed_out"
        attempt = accounts.start_sign_in(profile=profile)
        if change:
            if mode == "file":
                change_record(secret_path(tmp_path, profile), version=2)
            else:
                (key, record), = fake_keyring.records().items()
                fake_keyring.data[key] = json.dumps(dict(record, version=2))
        assert chatgpt_fake.browser(attempt)[0][0] == 200
        if change:
            with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
                attempt.wait(timeout=10)
            assert exc.value.reason == "sign_in_finished"
            assert accounts.status(profile).credential_state == "signed_out"
        else:
            assert accounts.status(attempt.wait(timeout=10)).plan_access_granted
            with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
                accounts.restore_connection(saved)
            assert exc.value.reason == "connection_changed"


def test_storage_resolution_without_a_vault(chatgpt_fake, fake_keyring, tmp_path, monkeypatch):
    from chatgpt_fake import sign_in

    state = tmp_path / "state"
    assert chatgpt.resolve_storage(APP, state_dir=state) == "file" and not state.exists()
    with chatgpt.ChatGPTAccounts(APP, state_dir=state):
        pass
    with pytest.raises(chatgpt.ChatGPTAuthError, match="Choose storage") as exc:
        chatgpt.ChatGPTAccounts(APP, state_dir=state)
    assert exc.value.reason == "storage_choice_required"
    with open_file(state) as accounts:
        file_profile = sign_in(chatgpt_fake, accounts)
        accounts.save_connection(file_profile, "gpt-test")
    assert chatgpt.resolve_storage(APP, state_dir=state) == "file"
    with chatgpt.ChatGPTAccounts(APP, state_dir=state, storage="secure") as accounts:
        secure_profile = sign_in(chatgpt_fake, accounts)
    with chatgpt.ChatGPTAccounts(APP, state_dir=tmp_path / "session", storage="session") as accounts:
        sign_in(chatgpt_fake, accounts)
    with pytest.raises(chatgpt.ChatGPTAuthError, match="Choose storage"):
        chatgpt.resolve_storage(APP, state_dir=tmp_path / "session")

    monkeypatch.setattr(chatgpt, "_open_secret_service", lambda: pytest.fail("metadata resolution probed vault"))
    with pytest.raises(chatgpt.ChatGPTAuthError, match="Choose storage"):
        chatgpt.resolve_storage(APP, state_dir=state)
    assert chatgpt.resolve_storage(APP, state_dir=state, profile_id=file_profile.id) == "file"
    assert chatgpt.resolve_storage(APP, state_dir=state, profile_id=secure_profile.id) == "secure"
    with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
        chatgpt.resolve_storage(APP, state_dir=state, profile_id=file_profile.id, storage="secure")
    assert exc.value.reason == "unknown_profile"
    with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
        chatgpt.resolve_storage(APP, state_dir=state, profile_id="prof_" + "f" * 32)
    assert exc.value.reason == "unknown_profile"


@pytest.mark.parametrize("fields", [
    {"host_id": "urn:uuid:00000000-0000-4000-8000-000000000000"},
    {"profile_id": "prof_" + "0" * 32}, {"generation": 8},
    {"client_id": "another-client"}, {"subject": "another-subject"},
])
def test_sign_out_preserves_ambiguous_file_record(chatgpt_fake, tmp_path, fields):
    from chatgpt_fake import sign_in

    state = tmp_path / "state"
    with open_file(state) as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        path = secret_path(state, profile)
        good = path.read_bytes()
        change_record(path, **fields)
        ambiguous = path.read_bytes()
        chatgpt_fake.requests.clear()
        result = accounts.sign_out(profile)
        assert not result.local_cleared and result.restart_safe and not result.remote_confirmed
        assert path.read_bytes() == ambiguous and not chatgpt_fake.requests
        assert accounts.status(profile).credential_state == "incomplete_sign_out"
        path.write_bytes(good)
        assert accounts.sign_out(profile).local_cleared
        assert not path.exists()


@pytest.mark.parametrize("committed", [False, True])
def test_sign_out_distinguishes_interrupted_from_committed_successor(chatgpt_fake, tmp_path, committed):
    from chatgpt_fake import sign_in

    state = tmp_path / "state"
    with open_file(state) as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        path = secret_path(state, profile)
        if committed:
            sign_in(chatgpt_fake, accounts, profile=profile)
        else:
            change_record(path, generation=2, selection_since=1)
        original = path.read_bytes()
        residue = path.with_name(f".{path.name}.{'a' * 16}.tmp")
        residue.touch(mode=0o600)
        chatgpt_fake.requests.clear()
        result = accounts.sign_out(profile)
        assert result.local_cleared and result.restart_safe and not result.remote_confirmed
        assert not chatgpt_fake.requests
        assert path.exists() == residue.exists() == committed
        if committed:
            assert path.read_bytes() == original


@pytest.mark.parametrize("competing_save", [False, True])
def test_save_rechecks_grant_after_concurrent_sign_out(chatgpt_fake, tmp_path, monkeypatch, competing_save):
    from chatgpt_fake import sign_in

    state = tmp_path / "state"
    with open_file(state) as accounts, open_file(state) as other:
        profile = sign_in(chatgpt_fake, accounts)
        replacement = sign_in(chatgpt_fake, other) if competing_save else None
        lock = chatgpt._preference_lock

        @contextmanager
        def sign_out_before_write(path):
            monkeypatch.setattr(chatgpt, "_preference_lock", lock)
            assert other.sign_out(other.resolve_profile(profile.id)).restart_safe
            with lock(path) as fd:
                yield fd
            if replacement:
                assert other.save_connection(replacement, "replacement").preference_updated

        monkeypatch.setattr(chatgpt, "_preference_lock", sign_out_before_write)
        with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
            accounts.save_connection(profile, "chosen")
        assert exc.value.reason == "signed_out"
        saved = chatgpt.connection_info(APP, state_dir=state).saved
        if replacement:
            assert saved.profile_id == replacement.id and saved.model == "replacement"
        else:
            assert saved is None


def test_public_options_and_file_reauthorization(chatgpt_fake, tmp_path, monkeypatch):
    from chatgpt_fake import sign_in

    state = tmp_path / "file"
    assert chatgpt.connection_info(APP, state_dir=state).first_use and not state.exists()
    modes = chatgpt.storage_options()
    assert [option.id for option in modes] == ["file", "secure", "session"]
    assert [option.id for option in modes if option.recommended] == ["file"]
    assert "Windows apps" in modes[0].disclosure and all(option.available is None for option in modes)

    def forbid_vault():
        pytest.fail("file mode probed Secret Service")

    monkeypatch.setattr(chatgpt, "_open_secret_service", forbid_vault)
    with open_file(state) as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        binding = accounts.save_connection(profile, "chosen-model")
        assert binding.preference_updated
        saved = binding.reference
        assert chatgpt.connection_info(APP, state_dir=state).saved == saved
        assert profile.id not in repr(binding)
        # An interrupted rotation does not supply valid access, but preserves verified identity continuity.
        path = secret_path(state, profile)
        rec = json.loads(path.read_text())
        rec["renewal_in_progress"] = True
        path.write_text(json.dumps(rec))
        assert accounts.status(profile).credential_state == "renewal_uncertain"
        for _ in range(2):
            profile = sign_in(chatgpt_fake, accounts, profile=profile)
            restored = accounts.restore_connection(saved)
            assert restored.profile == profile and restored.reference.model == "chosen-model"
        with monkeypatch.context() as scoped:
            write_meta = accounts._write_meta

            def refuse_invalidation(meta, **kwargs):
                if meta.get("pending_cleanup"):
                    raise OSError("synthetic metadata persistence failure")
                write_meta(meta, **kwargs)

            scoped.setattr(accounts, "_write_meta", refuse_invalidation)
            result = accounts.sign_out(profile)
            assert result.local_cleared and result.restart_safe
        sign_in(chatgpt_fake, accounts, profile=profile)
        with pytest.raises(chatgpt.ChatGPTAuthError, match="changed|reload"):
            accounts.restore_connection(saved)
    with open_file(state) as reopened:
        with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
            reopened.restore_connection(saved)
        assert exc.value.reason == "connection_changed"


_CHILD = """
import os, sys, time
sys.path.insert(0, sys.argv[1])
from modelspell import chatgpt, Endpoint, list_models, _plan
_plan._resolve_url = lambda url: sys.argv[3] + url.split(".com", 1)[1]

with chatgpt.ChatGPTAccounts("Persistence test", state_dir=sys.argv[2], storage="file") as accounts:
    saved = chatgpt.connection_info("Persistence test", state_dir=sys.argv[2]).saved
    profile = accounts.restore_connection(saved).profile
    while time.time() < float(sys.argv[4]):
        time.sleep(.005)
    if sys.argv[5] == "crash":
        replace = os.replace
        def crash(src, dest, **kwargs):
            if str(dest).startswith("prof_") and kwargs and str(src).endswith(".tmp"):
                crash.count += 1
                if crash.count == 2:
                    os._exit(79)
            return replace(src, dest, **kwargs)
        crash.count = 0
        os.replace = crash
    assert list_models(Endpoint(kind="chatgpt_plan", profile=profile))[0].id == "gpt-test"
"""


def expire(state, profile):
    path = secret_path(state, profile)
    record = json.loads(path.read_text())
    record["expires_at"] = time.time() - 10
    path.write_text(json.dumps(record))


@pytest.mark.parametrize("case", ["contention", "crash"])
def test_file_process_rotation(chatgpt_fake, tmp_path, case, monkeypatch):
    from chatgpt_fake import sign_in

    state = tmp_path / "state"
    with open_file(state) as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        accounts.save_connection(profile, "gpt-test")
        expire(state, profile)
    before = chatgpt_fake.refresh_count
    tests_dir = str(Path(__file__).parent)
    start = str(time.time() + .35)
    procs = [subprocess.Popen([sys.executable, "-c", _CHILD, tests_dir, str(state),
                               chatgpt_fake.base, start, case], env=os.environ.copy(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
             for _ in range(2 if case == "contention" else 1)]
    for proc in procs:
        _, stderr = proc.communicate(timeout=20)
        assert proc.returncode == (79 if case == "crash" else 0), stderr.decode()
    assert chatgpt_fake.refresh_count == before + 1
    with open_file(state) as accounts:
        handle = accounts.resolve_profile(profile.id)
        if case == "crash":
            directory = secret_path(state, handle).parent
            assert any(directory.glob(".*.tmp"))
            assert accounts.status(handle).credential_state == "renewal_uncertain"
            with pytest.raises(chatgpt.ChatGPTAuthError, match="cleanly"):
                modelspell.list_models(modelspell.Endpoint(kind="chatgpt_plan", profile=handle))
            original = os.fsync

            def fail_sync(fd):
                if os.readlink(f"/proc/self/fd/{fd}") == str(directory):
                    raise OSError("synthetic directory sync failure")
                original(fd)

            with monkeypatch.context() as scoped:
                scoped.setattr(os, "fsync", fail_sync)
                incomplete = accounts.sign_out(handle)
                assert not incomplete.local_cleared and incomplete.restart_safe
            assert accounts.status(handle).credential_state == "incomplete_sign_out"
        result = accounts.sign_out(handle)
        assert result.local_cleared and result.restart_safe
        assert result.remote_confirmed is (case == "contention")
        assert not list(secret_path(state, handle).parent.iterdir())


def test_bad_registration_does_not_block_exact_restore(chatgpt_fake, tmp_path):
    from chatgpt_fake import sign_in

    state = tmp_path / "state"
    with open_file(state) as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        saved = accounts.save_connection(profile, "gpt-test").reference
        bad = state / "modelspell-chatgpt" / "registrations" / ("prof_" + "a" * 32 + ".json")
        bad.write_text("{")
        bad.chmod(0o600)
        with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
            accounts.list_profiles()
        assert exc.value.reason == "unusable_record"
        assert accounts.restore_connection(saved).profile == profile

        path = secret_path(state, profile)
        path.chmod(0o644)
        status = accounts.status(profile)
        assert status.credential_state == "file_storage_unavailable"
        assert "send" not in chatgpt.account_guidance(status=status, active=True).actions
        assert not accounts.sign_out(profile).local_cleared
        assert path.exists()


def test_preference_failure_keeps_current_binding(chatgpt_fake, tmp_path, monkeypatch):
    from chatgpt_fake import sign_in

    state = tmp_path / "state"
    with open_file(state) as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        old = accounts.save_connection(profile, "old")
        write = chatgpt._atomic_write

        def refuse(path, *args, **kwargs):
            if path.name == "connection.json":
                raise OSError("synthetic preference failure")
            write(path, *args, **kwargs)

        monkeypatch.setattr(chatgpt, "_atomic_write", refuse)
        new = accounts.save_connection(profile, "new")
        assert not new.preference_updated and new.reference.model == "new" and new.profile == profile
        assert chatgpt.connection_info(APP, state_dir=state).saved == old.reference
        assert chatgpt.clear_connection(APP, state_dir=state, match=new.reference)
        assert chatgpt.connection_info(APP, state_dir=state).saved == old.reference


def test_interrupted_initial_login_cleans_owned_residue_without_main_record(chatgpt_fake, tmp_path):
    from types import SimpleNamespace

    state = tmp_path / "state"
    child = """
import os, sys
from modelspell import chatgpt, _plan
_plan._resolve_url = lambda url: sys.argv[2] + url.split(".com", 1)[1]
replace = os.replace
def crash(src, dest, **kwargs):
    if str(dest).startswith("prof_") and not os.path.dirname(dest) and kwargs:
        os._exit(79)
    return replace(src, dest, **kwargs)
with chatgpt.ChatGPTAccounts("Persistence test", state_dir=sys.argv[1], storage="file") as accounts:
    attempt = accounts.start_sign_in()
    print(attempt.authorization_url, flush=True)
    # Generation-zero metadata is durably written before the code exchange.
    original_write = accounts._write_meta
    def watch_initial_metadata(meta, **options):
        original_write(meta, **options)
        if not meta["generation"]:
            os.replace = crash
    accounts._write_meta = watch_initial_metadata
    attempt.wait(timeout=8)
"""
    proc = subprocess.Popen([sys.executable, "-c", child, str(state), chatgpt_fake.base],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        import selectors
        with selectors.DefaultSelector() as ready:
            ready.register(proc.stdout, selectors.EVENT_READ)
            assert ready.select(8), "isolated authorization did not start"
            attempt = SimpleNamespace(authorization_url=proc.stdout.readline().strip())
        assert chatgpt_fake.browser(attempt)[0][0] == 200
        proc.communicate(timeout=12)
        assert proc.returncode == 79
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.communicate()

    with open_file(state) as accounts:
        (profile,) = accounts.list_profiles()
        path = secret_path(state, profile)
        assert not path.exists()
        (temporary,) = path.parent.glob(f".{path.name}.*.tmp")
        unrelated = path.parent / (".prof_" + "b" * 32 + ".json." + "c" * 16 + ".tmp")
        unrelated.touch(mode=0o600)
        result = accounts.sign_out(profile)
        assert result.local_cleared and result.restart_safe and not result.remote_confirmed
        assert not temporary.exists() and unrelated.exists()


def test_later_rotation_revokes_latest_committed_token_after_sync_error(chatgpt_fake, tmp_path, monkeypatch):
    from chatgpt_fake import sign_in

    state = tmp_path / "file"
    with open_file(state) as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        expire(state, profile)
        endpoint = modelspell.Endpoint(kind="chatgpt_plan", profile=profile)
        write = chatgpt._atomic_write

        def uncertain_sync(path, value, **kwargs):
            write(path, value, **kwargs)
            if path.name == f"{profile.id}.json" and value.get("version") == 2:
                raise OSError("synthetic post-replacement error")

        with monkeypatch.context() as scoped:
            scoped.setattr(chatgpt, "_atomic_write", uncertain_sync)
            with pytest.raises(chatgpt.ChatGPTAuthError) as exc:
                modelspell.list_models(endpoint)
            assert exc.value.reason == "renewal_persist_failed"
            assert not any(r["path"] == "/v1/models" for r in chatgpt_fake.requests)
        assert accounts.status(profile).credential_state == "ready"
        expire(state, profile)
        assert modelspell.list_models(endpoint)
        successor = json.loads(secret_path(state, profile).read_text())["refresh_token"]
        assert accounts.sign_out(profile).remote_confirmed
        assert successor in chatgpt_fake.revoked


@pytest.mark.parametrize("schema", [True, 1.0])
def test_manifest_requires_integer_schema(chatgpt_fake, tmp_path, schema):
    from chatgpt_fake import sign_in

    state = tmp_path / "state"
    with open_file(state) as accounts:
        profile = sign_in(chatgpt_fake, accounts)
        saved = accounts.save_connection(profile, "chosen").reference
        pref = state / "connection.json"
        original = pref.read_bytes()
        chatgpt_fake.requests.clear()
        change_record(state / "modelspell-chatgpt" / "manifest.json", schema=schema)
        with pytest.raises(modelspell.ConfigError):
            accounts.restore_connection(saved)
        assert not chatgpt.clear_connection(APP, state_dir=state)
        assert not accounts.save_connection(profile, "other").preference_updated
    with pytest.raises(modelspell.ConfigError):
        open_file(state)
    assert pref.read_bytes() == original and not chatgpt_fake.requests


def test_invalid_registration_time_isolated_from_exact_lookup(chatgpt_fake, tmp_path):
    from chatgpt_fake import sign_in

    state = tmp_path / "state"
    with open_file(state) as accounts:
        first = sign_in(chatgpt_fake, accounts)
        second = sign_in(chatgpt_fake, accounts)
        path = state / "modelspell-chatgpt" / "registrations" / f"{second.id}.json"
        chatgpt_fake.requests.clear()
        for value in ("invalid", True, None, -1, float("inf")):
            change_record(path, created_at=value)
            with pytest.raises(chatgpt.ChatGPTAuthError) as error:
                accounts.list_profiles()
            assert error.value.reason == "unusable_record"
            assert accounts.status(accounts.resolve_profile(first.id)).signed_in
        legacy = json.loads(path.read_text())
        del legacy["created_at"]
        path.write_text(json.dumps(legacy))
        assert [p.id for p in accounts.list_profiles()] == [second.id, first.id]
        assert not chatgpt_fake.requests
