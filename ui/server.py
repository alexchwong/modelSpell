"""Developer test UI for modelSpell. Not part of the library and never shipped in the wheel.

Run from the repository root: python -m ui (see --help for options).

Binds to 127.0.0.1 only. Every request must carry the per-launch session token (the page URL's
`t` parameter; API calls send it as X-Session-Token), so other web pages in the browser cannot
drive the server or spend API credit. API keys are write-only: held in this process's memory,
keyed by (kind, base_url) so a key is never sent to a different endpoint, and never returned.

Connection settings (model source, base URL, key, model, OpenRouter provider) are held once per
process. Generation settings are not stored here: the page sends them with each /api/complete
request (spec v6 §18.3).

Stop cancels the running request through a modelspell.CancelHandle (POST /api/complete/stop), so it
acts at any stage, including before the first token. The owner checks (ui/owner_checks.py) run from
POST /api/checks; at most one battery runs at a time, and its slot stays occupied until every
worker thread has exited (spec v8 §18.3).
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
import dataclasses
import json
import os
import pathlib
import re
import secrets
import stat
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

import modelspell
from modelspell import CancelHandle, Cancelled, Endpoint, ModelSpellError
from modelspell.chatgpt import (ChatGPTAccounts, ChatGPTAuthError, account_guidance, check_secure_storage, clear_connection,
                                connection_info, resolve_storage, storage_options)

from . import owner_checks

if TYPE_CHECKING:
    from modelspell.chatgpt import SignInAttempt

INDEX = pathlib.Path(__file__).with_name("index.html")
DEFAULT_SETTINGS = {"kind": "lmstudio", "base_url": "", "model": "", "provider": "",
                    "provider_mode": "managed", "provider_preset": "balanced", "balanced_min_tps": None}


def _selection_options(settings):
    mode = settings["provider_mode"]
    return {"mode": mode, "pin": (settings["provider"] or None) if mode == "manual" else None,
            "preset": settings["provider_preset"], "balanced_min_tps": settings["balanced_min_tps"]}
# The generation arguments the page may send with /api/complete. provider comes from the dialog.
PAGE_SETTINGS = ("reasoning", "max_tokens", "temperature", "top_p", "top_k", "min_p", "repetition_penalty",
                 "presence_penalty", "frequency_penalty", "seed", "stop")
MOVED = ("reasoning", "max_tokens")  # accepted by /api/config before 0.2.0; now per request
LEVELS = ("", "off", "low", "medium", "high")  # "" stands for None (backend default)


CHATGPT = "chatgpt_plan"
CHATGPT_APP = "modelSpell developer UI"
_PREFERENCE_WARNING = "The connection may not be remembered. A previous selection could return at next launch."
AUTH_ORIGIN = ("https", "auth.openai.com")
class ChatGPTUIError(ModelSpellError):
    """An error whose message is safe to return to the local page."""

    def __init__(self, reason, message=None, status=400, *, diagnostic=None):
        super().__init__(message)
        self.reason = reason
        self.status = status
        self.diagnostic = diagnostic

    def payload(self):
        guidance = account_guidance(error=self)
        result = {"error": str(self) or guidance.message, "reason": self.reason, "actions": guidance.actions}
        if self.diagnostic:
            result["diagnostic"] = self.diagnostic
        return result


def chatgpt_error(exc, *, active=False):
    if isinstance(exc, ChatGPTUIError):
        return exc
    guidance = account_guidance(error=exc, active=active)
    return ChatGPTUIError(guidance.reason, guidance.message, diagnostic=guidance.diagnostic)


def chatgpt_state_dir(path=None):
    if path is not None:
        path = pathlib.Path(path).expanduser()
        if not path.is_absolute():
            raise ValueError("--chatgpt-state-dir must be an absolute path")
        return path
    config = pathlib.Path(os.getenv("XDG_CONFIG_HOME", ""))
    return (config if config.is_absolute() else pathlib.Path.home() / ".config") / "modelspell-ui"


@dataclasses.dataclass
class BrowserSignIn:
    id: str
    profile_id: str | None
    storage: str
    attempt: SignInAttempt | None = dataclasses.field(default=None, repr=False)
    worker: threading.Thread | None = dataclasses.field(default=None, repr=False)
    cancel_requested: bool = False
    outcome: str | None = None
    error: ChatGPTUIError | None = None
    clock_offset_seconds: int | None = None
    time_recheck: str = "not_run"

    @property
    def active(self):
        return self.outcome is None or (self.worker is not None and self.worker.is_alive())

    def snapshot(self):
        state = self.outcome
        if state is None:
            if self.cancel_requested:
                state = "cancelling"
            elif not self.attempt:
                state = "starting"
            else:
                state = "pending" if self.attempt.state == "pending" else "finishing"
        if self.active and self.outcome is not None:
            state = "finishing"
        attempt = self.attempt
        result = {"id": self.id, "profile_id": self.profile_id, "state": state, "storage": self.storage,
                  "clock_offset_seconds": attempt.clock_offset_seconds if attempt else self.clock_offset_seconds,
                  "time_recheck": attempt.time_recheck if attempt else self.time_recheck}
        if self.error:
            result.update(self.error.payload())
        return result


def _account_label(status):
    return status.email or status.name or status.label


class ChatGPTUI:
    """Account and sign-in state owned by one loopback UI server."""

    def __init__(self, lock, state_dir, storage, on_signed_in):
        self.lock = lock
        self.state_dir = state_dir
        self.initial_storage = storage
        self.draft_override = storage
        self.accounts = {}
        self.initializing = {option.id: threading.Lock() for option in storage_options()}
        self.on_signed_in = on_signed_in
        self.closed = False
        self.sign_in: BrowserSignIn | None = None
        self.attempts: dict[str, BrowserSignIn] = {}
        self.signing_out: set[str] = set()
        self.revisions: dict[str, int] = {}

    def account_manager(self, storage):
        with self.initializing[storage]:
            with self.lock:
                if self.closed:
                    raise ChatGPTUIError("closed", "The developer UI is shutting down.", 409)
                if storage in self.accounts:
                    return self.accounts[storage]
            try:
                self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                info = self.state_dir.lstat()
                if (not stat.S_ISDIR(info.st_mode) or info.st_mode & 0o077
                        or (hasattr(os, "getuid") and info.st_uid != os.getuid())):
                    raise ChatGPTUIError("state_directory", "The ChatGPT state directory must be private, "
                                         "owned by you and not a symbolic link.")
                accounts = ChatGPTAccounts(CHATGPT_APP, state_dir=self.state_dir, storage=storage)
            except OSError:
                raise ChatGPTUIError("state_directory", "Cannot use the private ChatGPT state directory.") from None
            with self.lock:
                if not self.closed:
                    self.accounts[storage] = accounts
                    return accounts
            accounts.close()
            raise ChatGPTUIError("closed", "The developer UI is shutting down.", 409)

    def check_revision(self, profile_id, revision=None):
        """Caller holds the UI lock."""
        current = self.revisions.get(profile_id, 0)
        if self.closed or profile_id in self.signing_out or (revision is not None and revision != current):
            raise ChatGPTUIError("account_changed", "The ChatGPT connection changed. Reload the account.", 409)
        return current

    def selected_profile(self, storage, profile_id, *, require_plan=False):
        """Resolve a draft against the manager, then check the local grant if needed."""
        if not isinstance(profile_id, str) or not profile_id:
            raise ChatGPTUIError("unknown_profile")
        with self.lock:
            revision = self.check_revision(profile_id)
        accounts = self.account_manager(storage)
        profile = accounts.resolve_profile(profile_id)
        if require_plan:
            _require_action(accounts.status(profile), "list_models")
        return profile, revision

    def status(self, storage, profile_id, *, model_selected=False, display_identity=False):
        accounts = self.account_manager(storage)
        selected = accounts.resolve_profile(profile_id) if profile_id else None
        try:
            profiles = accounts.list_profiles()
        except ModelSpellError:
            if selected is None:
                raise
            profiles = None
        if profiles and len(profiles) == 1 and not profile_id:
            selected = profiles[0]
        status = accounts.status(selected) if selected else None

        def display_label(profile):
            if not display_identity:
                return profile.label
            if selected and profile.id == selected.id:
                return _account_label(status)
            try:
                return _account_label(accounts.status(profile))
            except (ModelSpellError, OSError):
                return profile.label

        guidance = account_guidance(status=status, profile_count=len(profiles) if profiles is not None else None,
                                    model_selected=model_selected)
        with self.lock:
            operation = self.sign_in
            attempt = operation.snapshot() if operation and operation.storage == storage and operation.active else None
            other_mode_busy = bool(operation and operation.active and operation.storage != storage)
            busy = bool(selected and selected.id in self.signing_out)
        return {
            "profiles": [{"id": profile.id, "label": display_label(profile)}
                         for profile in (profiles if profiles is not None else (selected,))],
            "guidance": dataclasses.asdict(guidance),
            "selected": None if not status else {
                "id": status.profile_id, "label": display_label(selected), "signed_in": status.signed_in,
                "plan_access_granted": status.plan_access_granted,
                "credential_state": status.credential_state, "restart_safe": status.sign_out_restart_safe,
                "signing_out": busy,
            },
            "storage": storage, "attempt": attempt, "other_mode_busy": other_mode_busy,
        }

    def attempt_status(self, attempt_id):
        with self.lock:
            operation = self.attempts.get(attempt_id)
            if operation:
                return operation.snapshot()
            return {"id": attempt_id, "state": "busy" if self.sign_in and self.sign_in.active else "missing"}

    def authorization(self, attempt_id, intent, profile_id=None, storage=None):
        """Claim the attempt before touching storage, or reopen a matching pending one."""
        with self.lock:
            if self.closed:
                raise ChatGPTUIError("closed", "The developer UI is shutting down.", 409)
            current = self.sign_in
            if intent == "open":
                if (not current or current.id != attempt_id or current.outcome or current.cancel_requested
                        or not current.attempt or current.attempt.state != "pending"):
                    raise ChatGPTUIError("sign_in_finished", status=409)
                return current.attempt.authorization_url
            if attempt_id in self.attempts:
                raise ChatGPTUIError("sign_in_finished", status=409)
            if current and current.active:
                raise ChatGPTUIError("sign_in_busy", "A sign-in is already active.", 409)
            if profile_id:
                self.check_revision(profile_id)
            operation = BrowserSignIn(attempt_id, profile_id, storage)
            self.sign_in = operation
            self.attempts[attempt_id] = operation

        try:
            accounts = self.account_manager(storage)
            if profile_id:
                profile, _ = self.selected_profile(storage, profile_id)
                status = accounts.status(profile)
                action = "grant_access" if intent == "consent" else "reauthorize"
                if action not in account_guidance(status=status).actions:
                    raise ChatGPTUIError("invalid_request", "That authorization action is unavailable. Reload the account.", 409)
            else:
                profile = None
                if intent != "sign_in" or "sign_in" not in account_guidance(
                        profile_count=len(accounts.list_profiles())).actions:
                    raise ChatGPTUIError("unknown_profile")
            attempt = accounts.start_sign_in(profile=profile, reconsent=intent == "consent")
            with self.lock:
                operation.attempt = attempt
                if not self.closed and not operation.cancel_requested:
                    location = attempt.authorization_url
                    worker = threading.Thread(target=self.finish_sign_in, args=(operation,), daemon=True)
                    worker.start()
                    operation.worker = worker
                    return location
            attempt.cancel()
            raise ChatGPTUIError("sign_in_cancelled")
        except Exception as exc:
            error = chatgpt_error(exc)
            with self.lock:
                if operation.attempt:
                    attempt = operation.attempt
                    operation.attempt = None
                else:
                    attempt = None
                if operation.cancel_requested:
                    error = ChatGPTUIError("sign_in_cancelled")
                operation.error = error
                operation.outcome = "cancelled" if operation.cancel_requested else "failed"
            if attempt:
                attempt.cancel()
            raise error from None

    def finish_sign_in(self, operation):
        attempt = operation.attempt
        profile, error = None, None
        try:
            profile = attempt.wait()
        except Exception as exc:
            error = chatgpt_error(exc)
        if profile:
            with self.lock:
                operation.profile_id = profile.id
                self.revisions[profile.id] = self.revisions.get(profile.id, 0) + 1
            self.on_signed_in(profile, operation.storage)
        with self.lock:
            if profile:
                operation.outcome = "completed"
            elif attempt.state in ("expired", "cancelled"):
                operation.outcome = attempt.state
                operation.error = ChatGPTUIError("sign_in_expired" if attempt.state == "expired" else "sign_in_cancelled")
            else:
                operation.outcome = "failed"
                operation.error = error
            operation.clock_offset_seconds = attempt.clock_offset_seconds
            operation.time_recheck = attempt.time_recheck
            operation.attempt = None

    def cancel(self, attempt_id):
        with self.lock:
            operation = self.attempts.get(attempt_id)
            if not operation:
                return {"id": attempt_id, "state": "missing"}
            attempt = None
            if operation.outcome is None:
                operation.cancel_requested = True
                attempt = operation.attempt
        if attempt:
            attempt.cancel()
        return self.attempt_status(attempt_id)

    def close(self):
        with self.lock:
            if self.closed:
                return
            self.closed = True
            operation, managers = self.sign_in, tuple(self.accounts.values())
        if operation:
            self.cancel(operation.id)
        for accounts in managers:
            accounts.close()
        if operation and operation.worker:
            operation.worker.join(timeout=1)


class UIServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int = 0, battery_options: dict | None = None, *,
                 chatgpt_dir=None, chatgpt_storage=None):
        directory = chatgpt_state_dir(chatgpt_dir)
        super().__init__(("127.0.0.1", port), Handler)
        self.token = secrets.token_urlsafe(24)
        self.settings = dict(DEFAULT_SETTINGS)
        self.keys: dict[tuple[str, str], str] = {}
        self.index = INDEX.read_bytes()
        self.chatgpt_dir_overridden = chatgpt_dir is not None
        self.lock = threading.Lock()
        self.chatgpt = ChatGPTUI(self.lock, directory, chatgpt_storage, self.restore_after_sign_in)
        self.config_lock = threading.Lock()
        self.connection = self.reference = None
        self.connection_notice = ""
        self.chatgpt_connection_id = None
        self.chatgpt_calls: dict[str, str] = {}
        self.handles: dict[str, CancelHandle] = {}   # running /api/complete requests, by request ID
        self.battery: owner_checks.Battery | None = None
        self.battery_options = dict(battery_options or {})  # test-only: timing, triggers, complete stand-ins
        try:
            info = connection_info(CHATGPT_APP, state_dir=directory)
            if info.saved:
                self.reference = info.saved
                self.settings = {**DEFAULT_SETTINGS, "kind": CHATGPT, "model": info.saved.model}
                self.restore()
            elif info.first_use and chatgpt_storage is None:
                self.chatgpt.initial_storage = next(option.id for option in storage_options() if option.recommended)
        except (ModelSpellError, OSError) as exc:
            self.connection_notice = account_guidance(error=exc).message

    def activate(self, connection):
        """Publish a validated connection while holding the UI lock."""
        self.connection = connection
        self.reference = connection.reference
        self.chatgpt_connection_id = secrets.token_urlsafe(18)
        self.settings = {**DEFAULT_SETTINGS, "kind": CHATGPT, "model": connection.reference.model}
        self.connection_notice = "" if connection.preference_updated else _PREFERENCE_WARNING

    def restore(self, *, profile=None, storage=None):
        with self.lock:
            reference = self.reference
            old_connection = self.connection
            if reference is None:
                return
            if profile is not None and (reference.profile_id != profile.id or reference.storage != storage):
                return
            revision = self.chatgpt.check_revision(reference.profile_id)
        try:
            resolve_storage(CHATGPT_APP, state_dir=self.chatgpt.state_dir, storage=reference.storage,
                            profile_id=reference.profile_id)
            connection = self.chatgpt.account_manager(reference.storage).restore_connection(reference)
        except (ModelSpellError, OSError) as exc:
            with self.lock:
                if self.reference is reference and self.connection is old_connection:
                    self.connection_notice = account_guidance(error=exc).message
            return
        if connection is None or old_connection and connection.profile == old_connection.profile:
            return
        with self.lock:
            if self.reference is reference and self.connection is old_connection:
                self.chatgpt.check_revision(reference.profile_id, revision)
                self.activate(connection)

    def restore_after_sign_in(self, profile, storage):
        try:
            self.restore(profile=profile, storage=storage)
        except ChatGPTUIError:
            pass  # a concurrent change already won

    def drop_refused_model(self, connection):
        with self.config_lock:
            with self.lock:
                if self.connection is not connection:
                    return
                self.connection = self.reference = None
                self.chatgpt_connection_id = None
                self.settings = {**self.settings, "model": ""}
            self.forget(connection.reference)

    def forget(self, match=None):
        if not clear_connection(CHATGPT_APP, state_dir=self.chatgpt.state_dir, match=match):
            with self.lock:
                self.connection_notice = _PREFERENCE_WARNING
            return _PREFERENCE_WARNING
        return ""

    def server_close(self):
        self.chatgpt.close()
        super().server_close()

    def checks_running(self) -> bool:
        """The owner-check slot is occupied until the battery has finished (every worker exited)."""
        b = self.battery
        return b is not None and not b.finished

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/?t={self.token}"

    @staticmethod
    def reject_chatgpt_overrides(body):
        if {"base_url", "api_key", "api_key_env", "headers", "profile"} & body.keys():
            raise ChatGPTUIError("endpoint_override", "ChatGPT uses the selected account and fixed endpoint.")

    def endpoint(self, body: dict, settings=None) -> Endpoint:
        """Endpoint from request overrides (kind/base_url/api_key) falling back to saved settings."""
        settings = self.settings if settings is None else settings
        kind = body.get("kind") or settings["kind"]
        if kind == CHATGPT:
            raise ChatGPTUIError("unknown_profile")
        base_url = body.get("base_url") if "base_url" in body else settings["base_url"]
        probe = Endpoint(kind=kind, base_url=base_url or None)
        key = body.get("api_key") or self.keys.get((probe.kind, probe.base_url))
        return Endpoint(kind=kind, base_url=probe.base_url, api_key=key)


def _jsonable(obj):
    if dataclasses.is_dataclass(obj):
        return dataclasses.asdict(obj)
    if isinstance(obj, Mapping):
        return {key: _jsonable(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(value) for value in obj]
    return obj


def _storage_mode(value):
    if not isinstance(value, str) or value not in tuple(option.id for option in storage_options()):
        raise ChatGPTUIError("storage_required", "Choose a credential storage option. Reload an older page.")
    return value


def _require_action(status, action, *, active=False):
    guidance = account_guidance(status=status, active=active)
    if action not in guidance.actions:
        reason = "plan_permission_missing" if status.credential_state == "identity_only" else guidance.reason
        raise ChatGPTAuthError(reason=reason)


def _profile_selection(value):
    if not isinstance(value, str) or not re.fullmatch(r"prof_[0-9a-f]{32}", value):
        raise ChatGPTUIError("unknown_profile")
    return value


def _attempt_selection(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,80}", value):
        raise ChatGPTUIError("attempt_id", "A sign-in attempt is required.")
    return value


def _unique_request_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ChatGPTUIError("invalid_request", "Request fields must occur once. Reload the page.")
    return result


class Handler(BaseHTTPRequestHandler):
    server: UIServer

    def log_message(self, *a):
        pass

    def _send(self, status: int, payload, ctype="application/json"):
        data = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def _authorised(self) -> bool:
        supplied = self.headers.get("X-Session-Token") or parse_qs(urlparse(self.path).query).get("t", [""])[0]
        return secrets.compare_digest(supplied, self.server.token)

    def _body(self) -> dict:
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = urlparse(self.path).path
        strict = path in ("/api/config", "/api/models", "/api/complete") or path.startswith("/api/chatgpt/")
        body = json.loads(raw or b"{}", object_pairs_hook=_unique_request_fields if strict else None)
        if not isinstance(body, dict):
            raise ValueError("request body must be a JSON object")
        return body

    def do_GET(self):  # noqa: N802
        if not self._authorised():
            return self._send(403, {"error": "missing or invalid session token"})
        path = urlparse(self.path).path
        if path == "/":
            return self._send(200, self.server.index, "text/html; charset=utf-8")
        if path == "/api/state":
            return self._send(200, self._state())
        if path == "/api/chatgpt/secure-availability":
            try:
                check_secure_storage()
            except ChatGPTAuthError as exc:
                return self._chatgpt_error(exc)
            return self._send(200, {"available": True})
        if path == "/api/chatgpt/status":
            query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            query.pop("t", None)
            polling = "attempt_id" in query
            mode = None
            try:
                allowed = {"attempt_id"} if polling else {"profile_id", "storage", "model_selected"}
                if set(query) - allowed or any(len(values) != 1 for values in query.values()):
                    raise ChatGPTUIError("invalid_request", "Conflicting account selection. Reload the page.")
                if polling:
                    return self._send(200, self.server.chatgpt.attempt_status(_attempt_selection(query["attempt_id"][0])))
                mode = _storage_mode(query.get("storage", [None])[0])
                profile = _profile_selection(query["profile_id"][0]) if "profile_id" in query else None
                model_selected = query.get("model_selected", ["0"])[0]
                if model_selected not in ("0", "1") or (model_selected == "1" and profile is None):
                    raise ChatGPTUIError("invalid_request", "Invalid draft model selection.")
                data = self.server.chatgpt.status(
                    mode, profile, model_selected=model_selected == "1",
                    display_identity=self.headers.get("X-Display-Identity") == "1")
                return self._send(200, {**data, "server_time_ms": time.time_ns() // 1_000_000})
            except (ModelSpellError, OSError) as exc:
                return self._chatgpt_error(exc, mode=mode, account_status=not polling)
        self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        if not self._authorised():
            return self._send(403, {"error": "missing or invalid session token"})
        path = urlparse(self.path).path
        if path == "/api/chatgpt/login":
            return self._chatgpt_login()
        routes = {"/api/config": self._config, "/api/models": self._models,
                  "/api/chatgpt/cancel": self._chatgpt_cancel, "/api/chatgpt/sign-out": self._chatgpt_sign_out,
                  "/api/providers": self._providers, "/api/complete": self._complete,
                  "/api/complete/stop": self._complete_stop, "/api/checks": self._checks,
                  "/api/checks/stop": self._checks_stop}
        handler = routes.get(path)
        if handler is None:
            return self._send(404, {"error": "not found"})
        try:
            handler(self._body())
        except ChatGPTUIError as exc:
            self._chatgpt_error(exc)
        except (ModelSpellError, ValueError, TypeError) as exc:
            self._send(400, {"error": f"{type(exc).__name__}: {exc}"})

    def _chatgpt_error(self, exc, *, mode=None, account_status=False):
        error = chatgpt_error(exc)
        payload = error.payload()
        if mode is not None:
            payload["storage"] = mode
        if account_status:
            payload["server_time_ms"] = time.time_ns() // 1_000_000
        return self._send(error.status, payload)

    def _chatgpt_login(self):
        if self.headers.get("Sec-Fetch-Mode") != "navigate":
            return self._send(400, b"Open authorization with the sign-in button in the developer UI.", "text/plain")
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if self.headers.get_content_type() != "application/x-www-form-urlencoded" or not 0 < size <= 2048:
                raise ValueError()
            form = parse_qs(self.rfile.read(size).decode(), strict_parsing=True, keep_blank_values=True)
            if any(len(v) != 1 for v in form.values()):
                raise ValueError()
            intent = form.get("intent", [""])[0]
            fields = {"intent", "attempt_id"}
            if intent in ("sign_in", "consent"):
                fields |= {"profile_id", "storage"}
            if set(form) != fields or intent not in ("sign_in", "consent", "open"):
                raise ValueError()
            attempt_id = _attempt_selection(form["attempt_id"][0])
            mode = _storage_mode(form["storage"][0]) if "storage" in form else None
            profile_id = form.get("profile_id", [""])[0]
            profile_id = _profile_selection(profile_id) if profile_id else None
        except (ValueError, UnicodeError, ChatGPTUIError):
            return self._send(400, b"Invalid sign-in request. Return to the developer UI and reload.", "text/plain")
        try:
            location = self.server.chatgpt.authorization(attempt_id, intent, profile_id, mode)
            destination = urlparse(location)
            if ((destination.scheme, destination.netloc) != AUTH_ORIGIN
                    or destination.path != "/api/accounts/authorize" or destination.fragment
                    or "\r" in location or "\n" in location):
                self.server.chatgpt.cancel(attempt_id)
                raise ChatGPTUIError("chatgpt_error")
        except ChatGPTUIError as exc:
            details = " · ".join(filter(None, (exc.reason, exc.diagnostic)))
            label = next((option.label for option in storage_options() if option.id == mode), "ChatGPT authorization")
            return self._send(exc.status, f"{label}\n{exc.payload()['error']} ({details}) Return to the developer UI.".encode(), "text/plain")
        self.send_response(303)
        self.send_header("Location", location)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _chatgpt_cancel(self, body):
        if set(body) != {"attempt_id"}:
            raise ChatGPTUIError("invalid_request", "A sign-in attempt is required.")
        self._send(200, self.server.chatgpt.cancel(_attempt_selection(body["attempt_id"])))

    def _chatgpt_sign_out(self, body):
        s = self.server
        auth = s.chatgpt
        try:
            if set(body) - {"storage", "profile_id"}:
                raise ChatGPTUIError("invalid_request", "Conflicting account selection. Reload the page.")
            storage = _storage_mode(body.get("storage"))
            profile, revision = auth.selected_profile(storage, _profile_selection(body.get("profile_id")))
            with s.lock:
                auth.check_revision(profile.id, revision)
                attempt = auth.sign_in
                if attempt and attempt.active and attempt.profile_id == profile.id:
                    raise ChatGPTUIError("session_busy", "Cancel the pending sign-in before signing out.", 409)
                auth.signing_out.add(profile.id)
                auth.revisions[profile.id] = revision + 1
                reference = s.reference
                if reference and reference.profile_id == profile.id and reference.storage == storage:
                    s.connection = s.reference = None
                    s.chatgpt_connection_id = None
                    s.settings = {**s.settings, "model": ""}
                    s.connection_notice = ""
                else:
                    reference = None
                handles = [s.handles[request_id] for request_id, profile_id in s.chatgpt_calls.items()
                           if profile_id == profile.id]
            try:
                for handle in handles:
                    handle.cancel()
                result = auth.account_manager(storage).sign_out(profile)
            finally:
                with s.lock:
                    auth.signing_out.discard(profile.id)
            payload = {"local_cleared": result.local_cleared, "restart_safe": result.restart_safe,
                       "remote_confirmed": result.remote_confirmed}
            if reference:
                with s.config_lock:
                    with s.lock:
                        clear = s.reference != reference
                    warning = s.forget(reference) if clear else ""
                if warning:
                    payload["preference_warning"] = warning
            return self._send(200, payload)
        except (ModelSpellError, OSError) as exc:
            return self._chatgpt_error(exc)

    def _state(self, *, reload=True) -> dict:
        s = self.server
        with s.lock:
            settings, connection, reference = s.settings, s.connection, s.reference
            notice = s.connection_notice
            connection_id = s.chatgpt_connection_id
            kind = settings["kind"]
            key_set = False
            if kind != CHATGPT:
                try:
                    key_set = bool(s.endpoint({}, settings)._resolve_key())
                except ModelSpellError:
                    pass
            b = s.battery
            running = s.checks_running()
        chatgpt_ready = False
        account_label = None
        if reload and reference and not connection:
            try:
                s.restore()
            except ChatGPTUIError:
                pass
            return self._state(reload=False)
        if connection and kind == CHATGPT:
            try:
                profile = connection.profile
                status = s.chatgpt.account_manager(reference.storage).status(profile)
                account_label = _account_label(status) if self.headers.get("X-Display-Identity") == "1" else status.label
                chatgpt_ready = "send" in account_guidance(status=status, active=True).actions
                if not chatgpt_ready and reload:
                    # An explicit state reload can see a committed reauthorization from another process.
                    s.restore()
                    return self._state(reload=False)
            except (ModelSpellError, OSError):
                pass
            with s.lock:
                if connection_id != s.chatgpt_connection_id or profile.id in s.chatgpt.signing_out:
                    chatgpt_ready = False
        levels = ("",) if kind == "openai_compat" else LEVELS
        supported = {}
        for level in levels:
            try:
                supported[level] = sorted(modelspell.supported_settings(kind, level or None))
            except modelspell.UnsupportedSetting:
                continue
        return {**settings, "key_set": key_set, "supported": supported, "version": modelspell.__version__,
                "profile_id": reference.profile_id if reference else None,
                "chatgpt_ready": chatgpt_ready, "chatgpt_connection_id": connection_id,
                "chatgpt_initial_storage": s.chatgpt.initial_storage, "chatgpt_draft_override": s.chatgpt.draft_override,
                "chatgpt_saved_storage": reference.storage if reference else None,
                "chatgpt_storage_options": [dataclasses.asdict(option) for option in storage_options()],
                "chatgpt_connection_notice": notice, "chatgpt_account_label": account_label,
                "chatgpt_dir_overridden": s.chatgpt_dir_overridden,
                "presets": {name: owner_checks.preset_info(name) for name in owner_checks.PRESETS},
                "default_preset": owner_checks.DEFAULT_PRESET, "checks_running": running,
                "checks_stuck": bool(running and b is not None and b.ended)}

    def _config(self, body: dict):
        s = self.server
        moved = [k for k in MOVED if k in body]
        if moved:
            return self._send(400, {"error": f"{', '.join(moved)}: moved to the request panel; "
                                             "send it with /api/complete"})
        with s.lock:
            kind = body.get("kind", s.settings["kind"])
        if kind == CHATGPT:
            return self._chatgpt_config(body)
        with s.config_lock:
            with s.lock:
                new = {k: body.get(k, s.settings[k]) for k in DEFAULT_SETTINGS}
                new["kind"] = kind
                if "provider" in body and "provider_mode" not in body:
                    new["provider_mode"] = "manual" if new["provider"] else "managed"
                if new["provider_mode"] not in ("managed", "manual", "automatic"):
                    raise ValueError("invalid OpenRouter provider mode")
                e = Endpoint(kind=kind, base_url=new["base_url"] or None)
                if "api_key" in body and body["api_key"] is not None:
                    if body["api_key"]:
                        s.keys[(e.kind, e.base_url)] = str(body["api_key"])
                    else:
                        s.keys.pop((e.kind, e.base_url), None)
                s.settings = new
                s.connection = s.reference = None
                s.chatgpt_connection_id = None
                s.connection_notice = ""
            s.forget()
        self._send(200, self._state())

    def _chatgpt_config(self, body):
        s = self.server
        try:
            s.reject_chatgpt_overrides(body)
            model = body.get("model")
            if not isinstance(model, str) or not model.strip():
                raise ChatGPTUIError("model_required")
            storage = _storage_mode(body.get("storage"))
            with s.config_lock:
                profile, revision = s.chatgpt.selected_profile(storage, _profile_selection(body.get("profile_id")))
                connection = s.chatgpt.account_manager(storage).save_connection(profile, model)
                try:
                    with s.lock:
                        s.chatgpt.check_revision(profile.id, revision)
                    _require_action(s.chatgpt.account_manager(storage).status(profile), "list_models")
                    with s.lock:
                        s.chatgpt.check_revision(profile.id, revision)
                        s.activate(connection)
                except (ModelSpellError, OSError):
                    if connection.preference_updated:
                        s.forget(connection.reference)
                    raise
        except (ModelSpellError, OSError) as exc:
            return self._chatgpt_error(exc)
        self._send(200, self._state())

    def _models(self, body: dict):
        s = self.server
        with s.lock:
            settings = s.settings
            kind = body.get("kind") or settings["kind"]
        if kind == CHATGPT:
            try:
                s.reject_chatgpt_overrides(body)
                storage = _storage_mode(body.get("storage"))
                profile, revision = s.chatgpt.selected_profile(
                    storage, _profile_selection(body.get("profile_id")), require_plan=True)
                with s.lock:
                    s.chatgpt.check_revision(profile.id, revision)
                models = modelspell.list_models(Endpoint(kind=CHATGPT, profile=profile))
                with s.lock:
                    s.chatgpt.check_revision(profile.id, revision)
            except (ModelSpellError, OSError) as exc:
                return self._chatgpt_error(exc)
        else:
            models = modelspell.list_models(s.endpoint(body, settings))
        self._send(200, {"models": [{k: v for k, v in _jsonable(m).items() if k != "raw"} for m in models]})

    def _providers(self, body: dict):
        model = body.get("model") or self.server.settings["model"]
        providers = modelspell.list_providers(self.server.endpoint(body), model)
        self._send(200, {"providers": [{k: v for k, v in _jsonable(p).items() if k != "raw"} for p in providers]})

    def _complete(self, body: dict):
        srv = self.server
        settings = body.get("settings", {})
        if not isinstance(settings, dict):
            return self._send(400, {"error": "settings must be a JSON object"})
        unknown = sorted(set(settings) - set(PAGE_SETTINGS))
        if unknown:
            return self._send(400, {"error": f"unknown settings: {', '.join(unknown)}"})
        messages = ([{"role": "system", "content": body["system"]}] if body.get("system") else []) + \
            [{"role": "user", "content": str(body.get("prompt") or "")}]
        # Values pass to complete() unchanged; only null/absent are dropped and reasoning "" means None.
        # Never `value or None`: that would drop explicit zeros (U10). modelSpell does all value checks.
        kwargs = {k: v for k, v in settings.items() if v is not None and not (k == "reasoning" and v == "")}
        handle, request_id = CancelHandle(), secrets.token_urlsafe(9)
        with srv.lock:
            saved = srv.settings
            connection = srv.connection
            profile = connection.profile if connection else None
            connection_id = srv.chatgpt_connection_id
            if body.get("chatgpt_connection_id") != connection_id:
                raise ChatGPTUIError("account_changed", "The ChatGPT connection changed. Reload the account.", 409)
            if saved["kind"] == CHATGPT:
                srv.reject_chatgpt_overrides(body)
                if {"kind", "storage", "profile_id", "endpoint", "model"} & body.keys():
                    raise ChatGPTUIError("endpoint_override", "Send uses the saved ChatGPT account and model.")
                if not profile or not saved["model"]:
                    raise ChatGPTUIError("model_required", "Choose and save a ChatGPT account and model first.")
                srv.chatgpt.check_revision(profile.id)
                endpoint = Endpoint(kind=CHATGPT, profile=profile)
                srv.chatgpt_calls[request_id] = profile.id
            else:
                endpoint = srv.endpoint({}, saved)
            srv.handles[request_id] = handle
        try:
            if endpoint.kind == CHATGPT:
                try:
                    status = srv.chatgpt.account_manager(connection.reference.storage).status(profile)
                    _require_action(status, "send", active=True)
                    with srv.lock:
                        if handle.cancelled or connection_id != srv.chatgpt_connection_id:
                            raise ChatGPTUIError("account_changed", "The ChatGPT connection changed. Reload the account.", 409)
                except (ModelSpellError, OSError) as exc:
                    return self._chatgpt_error(exc)
            self._stream_complete(endpoint, saved["model"], messages, kwargs, handle, request_id,
                                  _selection_options(saved) if endpoint.kind == "openrouter" else None, connection)
        finally:
            with srv.lock:
                srv.handles.pop(request_id, None)
                srv.chatgpt_calls.pop(request_id, None)

    def _ndjson_start(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _stream_complete(self, endpoint, model, messages, kwargs, handle, request_id, selection_options, connection=None):
        self._ndjson_start()
        lock = threading.Lock()

        def emit(event: dict):
            try:
                with lock:
                    self.wfile.write(json.dumps(event).encode() + b"\n")
                    self.wfile.flush()
            except OSError:
                raise Cancelled("browser disconnected") from None  # closes the upstream request

        try:
            emit({"type": "started", "id": request_id})
            if selection_options is not None:
                selection = modelspell.choose_provider(endpoint, model, settings=kwargs, cancel=handle,
                                                       output_tokens=kwargs.get("max_tokens") or 200,
                                                       **selection_options)
                if selection.policy is not None:
                    kwargs["provider"] = selection.policy
            result = modelspell.complete(endpoint, model, messages,
                                         on_text=lambda t: emit({"type": "text", "text": t}),
                                         on_reasoning=lambda t: emit({"type": "reasoning", "text": t}),
                                         cancel=handle, **kwargs)
            # settings_sent: what was passed to complete() and sent, not a statement of what was applied
            emit({"type": "result", "result": _jsonable(result), "settings_sent": _jsonable(kwargs)})
        except Cancelled as exc:
            if not handle.cancelled:
                return  # the browser disconnected: nothing to tell it
            try:
                emit({"type": "cancelled", "sent": exc.sent, "partial": _jsonable(exc.partial)})
            except Cancelled:
                pass
        except ModelSpellError as exc:
            try:
                if endpoint.kind == CHATGPT:
                    guidance = account_guidance(error=exc, active=connection is not None)
                    if "clear_selection" in guidance.actions:
                        self.server.drop_refused_model(connection)
                    emit({"type": "error", "error": guidance.message, "reason": guidance.reason,
                          "actions": guidance.actions})
                else:
                    emit({"type": "error", "error": f"{type(exc).__name__}: {exc}"})
            except Cancelled:
                pass

    def _complete_stop(self, body: dict):
        request_id = body.get("id")
        if not isinstance(request_id, str) or not request_id:
            return self._send(400, {"error": "id is required"})
        with self.server.lock:
            handle = self.server.handles.get(request_id)
        if handle is None:
            return self._send(200, {"already_finished": True})
        handle.cancel()
        self._send(200, {"stopping": True})

    # --- owner checks (techspec 0.3.0 §10.2) ---------------------------------------------------

    def _checks(self, body: dict):
        srv = self.server
        preset = body.get("preset") or owner_checks.DEFAULT_PRESET
        route = body.get("route") or "default"
        if preset not in owner_checks.PRESETS:
            return self._send(400, {"error": f"unknown preset {preset!r}"})
        if route not in owner_checks.ROUTES:
            return self._send(400, {"error": f"unknown route {route!r}"})
        with srv.lock:
            if srv.settings["kind"] == CHATGPT:
                raise ChatGPTUIError("owner_checks", "Generic owner checks are unavailable for ChatGPT.")
            endpoint = srv.endpoint({})
            if route == "native" and endpoint.kind != "lmstudio":
                return self._send(400, {"error": "the native route exists only for LM Studio"})
            if not srv.settings["model"]:
                return self._send(400, {"error": "choose a model in Model settings first"})
            if srv.checks_running():
                b = srv.battery
                msg = ("a request from an earlier run is still shutting down; a new run can start once it has"
                       if b is not None and b.ended else "owner checks are already running")
                return self._send(409, {"error": msg})
            battery = owner_checks.Battery(endpoint, srv.settings["model"], preset, route=route,
                                           selection_options=_selection_options(srv.settings)
                                           if endpoint.kind == "openrouter" else None, **srv.battery_options)
            srv.battery = battery
            battery.start()
        self._ndjson_start()
        try:
            while True:
                ev = battery.next_event(1.0)
                if ev is None:
                    cur = battery.current
                    if cur is None or battery.ended:
                        continue
                    ev = {"type": "progress", "check": cur["check"],
                          "elapsed_s": round(time.monotonic() - cur["started"], 1)}
                self.wfile.write(json.dumps(ev).encode() + b"\n")
                self.wfile.flush()
                if ev["type"] == "done":
                    return
        except OSError:
            battery.stop()  # the browser went away: noticed at the next write, about once a second

    def _checks_stop(self, body: dict):
        b = self.server.battery
        if b is None or not b.stop():
            return self._send(200, {"already_finished": True})
        self._send(200, {"stopping": True})


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="modelSpell developer test UI (127.0.0.1 only)")
    parser.add_argument("--port", type=int, default=0, help="port to bind (default: any free port)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser")
    parser.add_argument("--chatgpt-state-dir", metavar="PATH", help="absolute path to private ChatGPT state")
    parser.add_argument("--chatgpt-storage", choices=tuple(option.id for option in storage_options()),
                        help="initial ChatGPT credential storage choice")
    args = parser.parse_args(argv)
    try:
        directory = chatgpt_state_dir(args.chatgpt_state_dir)
    except ValueError as exc:
        parser.error(str(exc))
    server = UIServer(args.port, chatgpt_dir=directory if args.chatgpt_state_dir else None,
                      chatgpt_storage=args.chatgpt_storage)
    initial = next((option.label for option in storage_options() if option.id == server.chatgpt.initial_storage),
                   "Choose credential storage in Model settings")
    print(f"[modelSpell ui] ChatGPT storage · {initial}", flush=True)
    print(f"[modelSpell ui] {server.url}")
    print("[modelSpell ui] this machine only; the address carries a one-time session token. Ctrl-C to stop.")
    if not args.no_browser:
        threading.Timer(0.3, lambda: webbrowser.open(server.url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
