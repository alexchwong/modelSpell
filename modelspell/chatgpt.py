"""Sign in with ChatGPT for the `chatgpt_plan` endpoint (0.4.2 spec v1.1 §4.2, §5).

A caller-owned `ChatGPTAccounts` manager registers this application with the owner's ChatGPT
account, keeps each registration's credentials in protected storage (Linux Secret Service) or in
memory only, renews them under a cross-process lock, and signs out. It hands out opaque
`ChatGPTProfile` handles for `Endpoint(kind="chatgpt_plan", profile=...)`; tokens never leave it.

Importing this module touches no file, keyring, browser or network. The optional dependencies
(`pip install 'modelSpell[chatgpt]'`) load only when an operation that needs them is invoked.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import stat
import sys
import threading
import time
import urllib.parse
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.utils import format_datetime, parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Iterator

from . import _http, _plan
from ._cancel import CancelHandle, _Stop, _Watch, _call_until
from ._plan import ISSUER, USAGE_SETTINGS_URL, ChatGPTAuthError, ChatGPTProfile, ChatGPTRequestError
from .errors import Cancelled, ConfigError, ConnectError, ModelSpellError, RequestTimeout, ResponseFormatError

__all__ = ["ChatGPTAccounts", "ChatGPTProfile", "ChatGPTStatus", "SignInAttempt", "SignOutResult",
           "ChatGPTAuthError", "ChatGPTRequestError", "CREDENTIAL_STATES", "USAGE_SETTINGS_URL"]

# --- fixed protocol values (§5.1, §5.2; OpenAI SIWC open-source flow) -------------------------------
DISCOVERY_URL = f"{ISSUER}/.well-known/openid-configuration"
AUTHORIZE_URL = f"{ISSUER}/api/accounts/authorize"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
RESOURCE = _plan.API_BASE
SCOPES = ("openid", "profile", "email", "offline_access", "resource.invoke", "chatgpt.tokens.use.direct")
PLAN_SCOPE = "chatgpt.tokens.use.direct"
DYNAMIC_CLIENT = "dynamic_agent_client"
CALLBACK_PATH = "/auth/callback"
ATTEMPT_LIFETIME = 300.0
CREDENTIAL_STATES = ("signed_out", "identity_only", "ready", "renewal_needed", "renewal_uncertain",
                     "reauthorization_required", "secure_storage_unavailable", "incomplete_sign_out")
_TERMINAL_REFRESH = frozenset({"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
                               "refresh_token_invalidated", "refresh_token_reused"})
_SCHEMA = 1
_REFRESH_MARGIN = 120.0  # renew this long before access-token expiry
_LOCK_WAIT = 60.0
_AUTH_TIMEOUT = 30.0
_LEEWAY = 5
_TIME_RECHECK_DELAY = 5.0
_PROFILE_ID = re.compile(r"prof_[0-9a-f]{32}")
_CLIENT_ID = re.compile(r"[A-Za-z0-9_.\-]{1,200}")
_CRITICAL = ("code", "state", "error", "client_id", "scope")
_INSTALL = "ChatGPT sign-in needs the optional dependencies: pip install 'modelSpell[chatgpt]'"


# --- optional dependencies and private test seams --------------------------------------------------

def _deps():
    """(jwt, WebApplicationClient), or an actionable installation error. Never installs anything."""
    try:
        import jwt
        from jwt.algorithms import has_crypto
        from oauthlib.oauth2 import WebApplicationClient
    except ImportError:
        raise ConfigError(_INSTALL) from None
    if not has_crypto:
        raise ConfigError(_INSTALL + " (PyJWT is missing its 'crypto' extra)")
    return jwt, WebApplicationClient


def _open_secret_service() -> Any:
    """Select only the Linux Secret Service backend."""
    connected = False
    try:
        from keyring.backends import SecretService
        import secretstorage
        with _secret_connection(time.monotonic() + 2) as connection:
            connected = True
            if secretstorage.check_service_availability(connection):
                return SecretService.Keyring()
            raise _StorageError(diagnostic="secret_service_unavailable")
    except ImportError:
        raise _StorageError(diagnostic="storage_dependencies_missing") from None
    except _StorageError:
        raise
    except (OSError, KeyError, ValueError):
        raise _StorageError(diagnostic="storage_unavailable" if connected else "session_bus_unavailable") from None
    except Exception:
        raise _StorageError() from None


def _qualified(backend: Any) -> bool:
    from keyring.backends import SecretService
    return type(backend) is SecretService.Keyring


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("operation deadline exceeded")
    return remaining


@contextmanager
def _secret_connection(deadline: float):
    from jeepney.io.blocking import DBusConnection, get_bus, prep_socket

    class BoundedConnection(DBusConnection):
        def send_and_get_reply(self, message, *, timeout=None):
            budget = _remaining(deadline)
            self.sock.settimeout(budget)
            return super().send_and_get_reply(message, timeout=budget)

    with prep_socket(get_bus("SESSION"), timeout=_remaining(deadline)) as sock:
        with BoundedConnection(sock) as connection:
            yield connection


def _secret_service_locked(backend: Any) -> bool:
    try:
        import secretstorage
        with _secret_connection(time.monotonic() + 2) as connection:
            return secretstorage.Collection(connection).is_locked()
    except Exception:
        raise _StorageError() from None


def _matches_ascii(value: Any, expected: str) -> bool:
    return isinstance(value, str) and value.isascii() and hmac.compare_digest(value, expected)


class _ExchangeConnectError(ChatGPTAuthError, ConnectError):
    """An exchange failure with a known connection cause."""


class _ExchangeTimeout(ChatGPTAuthError, RequestTimeout):
    """An exchange failure with a known timeout cause."""


def _auth_error(message: str, reason: str, **kw: Any) -> ChatGPTAuthError:
    return ChatGPTAuthError(message, reason=reason, **kw)


# --- authorization-server HTTP (no redirects, TLS verified, redacted) --------------------------------

def _invalid_identity(diagnostic: str) -> ChatGPTAuthError:
    return _auth_error("ID token validation failed", "identity_invalid", diagnostic=diagnostic)


def _auth_call(url: str, timeout: float, secret_values=()) -> _http.Call:
    values = tuple(s for s in secret_values if isinstance(s, str) and s)
    encoded = tuple(urllib.parse.quote_plus(s) for s in values)
    return _http.Call(url=_plan._resolve_url(url), key=None, timeout=timeout, route="chatgpt_auth",
                      secrets=values + encoded)


@dataclass
class _ExchangeTiming:
    wall: float = 0.0
    monotonic: float = 0.0
    clock_offset: int | None = None
    measure_service_clock: bool = False


def _service_clock_offset(headers, start, end) -> int | None:
    """Bound service UTC minus local UTC using only the immediate response headers."""
    try:
        s, m0 = start
        e, m1 = end
        elapsed = m1 - m0
        if (not all(math.isfinite(x) for x in (s, m0, e, m1))
                or not 0 <= elapsed <= 2 or e < s or abs(e - s - elapsed) > 1):
            return None
        dates = headers.get_all("Date", [])
        if (len(dates) != 1 or any(name in headers for name in ("Age", "Cache-Status", "X-Cache", "CF-Cache-Status"))
                or not re.fullmatch(r"[A-Za-z]{3}, [0-9]{2} [A-Za-z]{3} [0-9]{4} [0-9:]{8} GMT",
                                    dates[0])):
            return None
        date = parsedate_to_datetime(dates[0])
        if format_datetime(date, usegmt=True) != dates[0]:
            return None
        d = date.timestamp()
        lo, hi = d - e - 1, d - s + 1
        return int(max(-3600, min(3600, lo if lo > 0 else min(0, hi))))
    except (AttributeError, TypeError, ValueError, OverflowError, OSError):
        return None


def _clock_sample():
    try:
        return time.time(), time.monotonic()
    except (OSError, ValueError, OverflowError):
        return None


def _post_form(url: str, fields: dict, timeout: float, secret_values=(), expect_json: bool = True,
               *, deadline: float | None = None, timing: _ExchangeTiming | None = None) -> Any:
    """POST a form. Errors carry `_auth_sent`: False only when no byte of the request was written."""
    sensitive_fields = ("code", "code_verifier", "id_token_hint", "refresh_token", "token")
    call = _auth_call(url, timeout, (*secret_values, *(fields.get(name) for name in sensitive_fields)))
    data = urllib.parse.urlencode(fields).encode("ascii")
    with _auth_watch(deadline) as watch:
        return _send_form(call, data, watch, expect_json, timing)


def _send_form(call, data, watch, expect_json, timing):
    try:
        with watch:
            start = _clock_sample() if timing and timing.measure_service_clock else None
            response = _http._request(call, {"Content-Type": "application/x-www-form-urlencoded",
                                             "Accept": "application/json"}, data, None, watch)
            try:
                if timing is not None:
                    end = _clock_sample()
                    timing.wall, timing.monotonic = end if end is not None else (time.time(), time.monotonic())
                    if start is not None and end is not None:
                        timing.clock_offset = _service_clock_offset(response.headers, start, end)
                if expect_json:
                    return _http.read_json(call, response, watch=watch)
                watch.commit()
                return response.status
            finally:
                response.close()
    except ModelSpellError as exc:
        exc._auth_sent = watch.sent
        raise


@contextmanager
def _auth_watch(deadline: float | None):
    if deadline is None:
        yield _Watch(None)
        return
    cancel = CancelHandle()
    timer = threading.Timer(_remaining(deadline), cancel.cancel)
    timer.daemon = True
    timer.start()
    try:
        yield _Watch(cancel, deadline=deadline)
    except _Stop:
        raise TimeoutError("authorization deadline exceeded") from None
    finally:
        timer.cancel()


def _get_json(url: str, timeout: float, deadline: float | None = None) -> Any:
    call = _auth_call(url, timeout)
    if deadline is None:
        return _http.get_json(call, None)
    with _auth_watch(deadline) as watch, watch:
        response = _http._request(call, {"Accept": "application/json"}, None, None, watch)
        try:
            return _http.read_json(call, response, dict_only=False, watch=watch)
        finally:
            response.close()


def _same_origin(url: Any) -> bool:
    if not isinstance(url, str):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return (parts.scheme == "https" and parts.netloc == urllib.parse.urlsplit(ISSUER).netloc
            and not parts.fragment and parts.username is None)


# --- token responses ------------------------------------------------------------------------------

def _positive_time(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= sys.float_info.max


def _epoch(value: Any) -> float | None:
    """A provider time as Unix seconds, or None when absent or unusable."""
    if _positive_time(value):
        return float(value)
    if isinstance(value, str) and value.strip():
        from datetime import datetime, timezone
        text = value.strip()
        try:
            parsed = float(text) if text.replace(".", "", 1).isdigit() else (
                datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp())
        except (ValueError, OverflowError, OSError):
            return None
        return parsed if _positive_time(parsed) else None
    return None


@dataclass(frozen=True)
class _Tokens:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(repr=False)
    id_token: str | None = field(repr=False)
    scope: tuple[str, ...] | None
    expires_at: float
    earliest_refresh_at: float | None


def _tokens(doc: Any, *, require_id: bool, now: float) -> _Tokens:
    if not isinstance(doc, dict):
        raise ValueError("token response is not an object")
    access = doc.get("access_token")
    if not isinstance(access, str) or not access:
        raise ValueError("token response has no access_token")
    if not isinstance(doc.get("token_type"), str) or doc["token_type"].lower() != "bearer":
        raise ValueError("token response is not a bearer token")
    expires_in = doc.get("expires_in")
    if not (isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool)
            and 0 < expires_in <= 10 ** 8):
        raise ValueError("token response has no usable expires_in")
    refresh = doc.get("refresh_token")
    if refresh is not None and (not isinstance(refresh, str) or not refresh):
        raise ValueError("token response has an invalid refresh_token")
    id_token = doc.get("id_token")
    if id_token is not None and (not isinstance(id_token, str) or not id_token):
        raise ValueError("token response has an invalid id_token")
    if require_id and id_token is None:
        raise ValueError("token response has no id_token")
    scope = doc.get("scope")
    if isinstance(scope, str):
        scope = tuple(s for s in scope.split(" ") if s)
    elif isinstance(scope, list) and all(isinstance(s, str) for s in scope):
        scope = tuple(scope)
    elif scope is not None:
        raise ValueError("token response has an invalid scope")
    earliest = doc.get("earliest_refresh_at")
    parsed_earliest = _epoch(earliest)
    if earliest is not None and parsed_earliest is None:
        raise ValueError("token response has an invalid earliest_refresh_at")
    return _Tokens(access, refresh, id_token, scope, now + float(expires_in), parsed_earliest)


def _access_expiry(tokens: _Tokens, receipt: _ExchangeTiming) -> float:
    now = time.time()
    remaining = tokens.expires_at - receipt.wall - (time.monotonic() - receipt.monotonic)
    if remaining <= 0 or tokens.expires_at <= now:
        raise ValueError("access token expired before credentials could be stored")
    return min(tokens.expires_at, now + remaining)


# --- public value types -----------------------------------------------------------------------------

@dataclass(frozen=True)
class ChatGPTStatus:
    """A local snapshot. Not proof of current remote eligibility; email and name are personal data."""
    profile_id: str
    label: str
    signed_in: bool
    plan_access_granted: bool
    credential_state: str
    storage: str
    email: str | None = field(default=None, repr=False)
    name: str | None = field(default=None, repr=False)
    sign_out_restart_safe: bool | None = None
    last_turn_at: float | None = None
    last_turn_model: str | None = None
    renewable: bool = False


@dataclass(frozen=True)
class SignOutResult:
    """Independent sign-out outcomes (§5.5). reason is None only when all three are True."""
    local_cleared: bool
    restart_safe: bool
    remote_confirmed: bool
    reason: str | None


class _StorageError(Exception):
    def __init__(self, message="secure storage is unavailable", *, diagnostic="storage_unavailable"):
        super().__init__(message)
        self.diagnostic = diagnostic


def _storage_error(exc: _StorageError) -> ChatGPTAuthError:
    return _auth_error("secure credential storage (Linux Secret Service) is unavailable",
                       "secure_storage_unavailable", diagnostic=exc.diagnostic)


class _LockTimeout(Exception):
    pass


class _SessionStore:
    """Credentials in memory only (storage="session"): nothing is written, a restart forgets them."""
    mode = "session"

    def __init__(self) -> None:
        self._records: dict[str, dict] = {}

    def check(self) -> None:
        pass

    def get(self, pid: str, *, deadline: float | None = None) -> dict | None:
        record = self._records.get(pid)
        return dict(record) if record is not None else None

    def put(self, pid: str, record: dict) -> None:
        self._records[pid] = dict(record)

    def delete(self, pid: str, *, deadline: float | None = None) -> None:
        self._records.pop(pid, None)

    def clear(self) -> None:
        self._records.clear()


class _SecureStore:
    """One protected Secret Service item per registration, holding the complete secret record."""
    mode = "secure"

    def __init__(self, backend: Any, service: str) -> None:
        self._backend, self._service = backend, service

    def check(self) -> None:
        if _secret_service_locked(self._backend):
            raise _StorageError(diagnostic="collection_locked")

    def _operation(self, action: str, pid: str, *, value: str | None = None,
                   deadline: float | None = None):
        # Test backends implement the keyring interface. The qualified real backend uses
        # the same item attributes through SecretStorage without the keyring unlock prompt.
        from keyring.backends import SecretService
        from keyring.errors import PasswordDeleteError

        deadline = deadline if deadline is not None else time.monotonic() + _AUTH_TIMEOUT
        try:
            _remaining(deadline)
            if type(self._backend) is SecretService.Keyring:
                return self._secret_item(action, pid, value, deadline)
            self.check()
            if action == "get":
                return self._backend.get_password(self._service, pid)
            if action == "put":
                return self._backend.set_password(self._service, pid, value)
            return self._backend.delete_password(self._service, pid)
        except _StorageError:
            raise
        except PasswordDeleteError:
            if action != "delete":
                raise _StorageError("secure storage operation failed") from None
        except Exception:
            raise _StorageError("secure storage operation failed") from None

    def _secret_item(self, action: str, pid: str, value: str | None, deadline: float):
        from secretstorage import Collection
        from secretstorage.defines import SS_PREFIX
        from secretstorage.util import format_secret, open_session

        query = self._backend._query(self._service, pid)
        with _secret_connection(deadline) as connection:
            collection = Collection(connection)
            if collection.is_locked():
                raise _StorageError(diagnostic="collection_locked")
            item = next(collection.search_items(query), None)
            if action == "get":
                return item.get_secret().decode("utf-8") if item is not None else None
            if item is not None:
                item.ensure_not_locked()
                if action == "put":
                    item.set_secret(value.encode("utf-8"))
                else:
                    prompt, = item._item.call("Delete", "")
                    if prompt != "/":
                        raise _StorageError("credential deletion requires interaction")
            elif action == "put":
                attributes = self._backend._query(self._service, pid, application=self._backend.appid)
                properties = {
                    SS_PREFIX + "Item.Label": ("s", f"modelSpell ChatGPT credential for {pid}"),
                    SS_PREFIX + "Item.Attributes": ("a{ss}", attributes),
                }
                secret = format_secret(open_session(connection), value.encode("utf-8"), "text/plain")
                path, prompt = collection._collection.call("CreateItem", "a{sv}(oayays)b",
                                                           properties, secret, True)
                if path == "/" or prompt != "/":
                    raise _StorageError("credential creation requires interaction")

    def get(self, pid: str, *, deadline: float | None = None) -> dict | None:
        raw = self._operation("get", pid, deadline=deadline)
        if raw is None:
            return None
        try:
            record = json.loads(raw)
        except ValueError:
            return {"schema": None}
        return record if isinstance(record, dict) else {"schema": None}

    def put(self, pid: str, record: dict) -> None:
        self._operation("put", pid, value=json.dumps(record))

    def delete(self, pid: str, *, deadline: float | None = None) -> None:
        self._operation("delete", pid, deadline=deadline)

    def clear(self) -> None:
        pass


# --- private state directory ---------------------------------------------------------------------------

def _check_private_dir(path: Path) -> None:
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise ConfigError(f"{path} must be a directory, not a link or file")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise ConfigError(f"{path} must be owned by the current user")
    if info.st_mode & 0o077:
        raise ConfigError(f"{path} must be private to its owner (mode 0700)")


def _private_dir(path: Path) -> None:
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    _check_private_dir(path)


def _read_json_file(path: Path) -> Any:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                or (hasattr(os, "getuid") and info.st_uid != os.getuid())):
            raise ConfigError(f"{path} is not a private regular file")
        return json.load(handle)


def _atomic_write(path: Path, value: Any, *, deadline: float | None = None) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        if deadline is not None:
            _remaining(deadline)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


# --- sign-in attempt ----------------------------------------------------------------------------------

class SignInAttempt:
    """One pending authorization: a bound loopback listener and its one-use transaction.

    `authorization_url` is sensitive transaction data: do not log it or put it in reports.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise TypeError("SignInAttempt is created only by ChatGPTAccounts.start_sign_in()")

    @classmethod
    def _make(cls, manager: "ChatGPTAccounts", profile_id: str | None, label: str, client_id: str,
              reconsent: bool, id_token_hint: str | None, *, baseline: tuple[int, int] = (0, 0),
              had_secure_record: bool = False,
              was_fenced: bool = False) -> "SignInAttempt":
        _, WebApplicationClient = _deps()
        self = object.__new__(cls)
        self._manager, self._profile_id, self._label, self._client_id = manager, profile_id, label, client_id
        self._new = profile_id is None
        self._baseline = baseline
        self._had_secure_record = had_secure_record
        self._was_fenced = was_fenced
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._state = "pending"
        self._clock_offset_seconds: int | None = None
        self._time_recheck = "not_run"
        self._result: tuple | None = None
        self._waiting = False
        self._created = time.monotonic()
        self._expires = self._created + ATTEMPT_LIFETIME
        self._state_token = secrets.token_urlsafe(32)
        self._nonce = secrets.token_urlsafe(32)
        oauth = WebApplicationClient(client_id)
        self._verifier = oauth.create_code_verifier(64)
        challenge = oauth.create_code_challenge(self._verifier, "S256")
        self._server = HTTPServer(("127.0.0.1", 0), _callback_handler(self))  # bound before the URL exists
        self._port = self._server.server_address[1]
        self._redirect_uri = f"http://127.0.0.1:{self._port}{CALLBACK_PATH}"
        extra: dict[str, str] = {"nonce": self._nonce, "resource": RESOURCE, "ext_agent_host_id": manager._host_id}
        if self._new:
            extra["agent_name_hint"] = manager._app_name
        elif id_token_hint:
            extra["id_token_hint"] = id_token_hint
        if reconsent:
            extra["prompt"] = "consent"
        self._url = oauth.prepare_request_uri(AUTHORIZE_URL, redirect_uri=self._redirect_uri, scope=list(SCOPES),
                                              state=self._state_token, code_challenge=challenge,
                                              code_challenge_method="S256", **extra)
        self._thread = threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True,
                                        name="modelspell-chatgpt-callback")
        self._thread.start()
        self._timer = threading.Timer(ATTEMPT_LIFETIME, self._expire)
        self._timer.daemon = True
        self._timer.start()
        return self

    @property
    def authorization_url(self) -> str:
        return self._url

    @property
    def expires_in(self) -> float:
        return max(0.0, self._expires - time.monotonic())

    @property
    def state(self) -> str:
        """pending, received, completed, failed, cancelled or expired."""
        return self._state

    @property
    def clock_offset_seconds(self) -> int | None:
        """Conservative service UTC minus local UTC, when available."""
        with self._lock:
            return self._clock_offset_seconds

    @property
    def time_recheck(self) -> str:
        """Local time recheck progress for this attempt."""
        with self._lock:
            return self._time_recheck

    def _check_recheck_budget(self, caller_deadline, lock_deadline, cancel):
        # The caller holds the attempt lock.
        self._manager._check_open()
        now = time.monotonic()
        if self._state == "expired" or now >= self._expires:
            raise _auth_error("the sign-in attempt expired after five minutes", "sign_in_expired")
        if cancel is not None and cancel.cancelled:
            exc = Cancelled("sign-in cancelled")
            exc.sent = True
            raise exc
        if self._state != "received":
            raise _auth_error("the sign-in attempt was cancelled", "sign_in_cancelled")
        if now >= caller_deadline:
            raise _auth_error("sign-in was not completed before the timeout", "sign_in_timeout")
        if now >= lock_deadline:
            raise _auth_error("the registration is busy in another process", "session_busy")
        return now

    def _pause_for_recheck(self, caller_deadline, lock_deadline, cancel):
        with self._lock:
            start = self._check_recheck_budget(caller_deadline, lock_deadline, cancel)
            wake = start + _TIME_RECHECK_DELAY
            if wake >= min(caller_deadline, lock_deadline, self._expires):
                return False
            before = _clock_sample()
            self._time_recheck = "waiting"
        recheck = False
        try:
            while True:
                with self._lock:
                    now = self._check_recheck_budget(caller_deadline, lock_deadline, cancel)
                    if now >= wake:
                        recheck = True
                        return True
                time.sleep(min(0.05, wake - now))
        finally:
            after = _clock_sample()
            with self._lock:
                if (before is None or after is None or not all(map(math.isfinite, (*before, *after)))
                        or abs((after[0] - before[0]) - (after[1] - before[1])) > 1):
                    self._clock_offset_seconds = None
                self._time_recheck = "rechecked" if recheck else "interrupted"

    def __repr__(self) -> str:
        return f"SignInAttempt(state={self._state!r}, expires_in={self.expires_in:.0f})"

    def __reduce_ex__(self, protocol):
        raise TypeError("SignInAttempt cannot be pickled")

    def open_browser(self) -> bool:
        """Open the authorization URL in the system browser. False leaves the URL for manual opening."""
        if self._state != "pending":
            return False
        try:
            import webbrowser
            return bool(webbrowser.open(self._url))
        except Exception:
            return False

    def cancel(self) -> None:
        """Stop waiting, close the listener and invalidate the transaction. Idempotent."""
        self._finish("cancelled")

    def _expire(self) -> None:
        self._finish("expired")

    def _finish(self, state: str) -> None:
        with self._lock:
            if self._state in ("pending", "received"):
                self._state = state
            self._event.set()
        self._close()

    def _close(self) -> None:
        self._timer.cancel()
        self._close_listener()
        if not self._waiting:
            self._clear_secrets()
        with self._manager._lock:
            self._manager._attempts.discard(self)

    def _close_listener(self) -> None:
        with self._lock:
            server, self._server = self._server, None
        if server is not None:
            threading.Thread(target=_shutdown, args=(server,), daemon=True).start()

    def _clear_secrets(self) -> None:
        self._verifier = self._nonce = self._state_token = None
        self._url = ""
        self._result = None

    def _on_callback(self, path: str, host: str | None) -> tuple[int, str]:
        """Untrusted input. Only a callback with the live state consumes the transaction."""
        parts = urllib.parse.urlsplit(path)
        if parts.path != CALLBACK_PATH:
            return 404, "Not found."
        if host != f"127.0.0.1:{self._port}":
            return 400, "Unexpected callback host."
        try:
            pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True, strict_parsing=True)
        except ValueError:
            return 400, "Malformed callback."
        names = [k for k, _ in pairs]
        if any(names.count(k) > 1 for k in _CRITICAL):
            return 400, "Ambiguous callback."
        params = dict(pairs)
        with self._lock:
            if self._state != "pending" or time.monotonic() >= self._expires:
                return 400, "This sign-in attempt is no longer active."
            token = self._state_token
            if not _matches_ascii(params.get("state"), token):
                return 400, "Callback not recognized."
            self._state = "received"  # one use: later callbacks cannot activate it
            code, error, client = params.get("code"), params.get("error"), params.get("client_id")
            if error is not None and code is not None:
                self._result = ("invalid", "callback carries both an error and a code")
            elif error is not None:
                self._result = ("denied", error)
            elif not code:
                self._result = ("invalid", "callback carries no code")
            elif self._new and (not client or client == DYNAMIC_CLIENT or not _CLIENT_ID.fullmatch(client)):
                self._result = ("invalid", "new registration callback carries no issued client_id")
            elif not self._new and client is not None and client != self._client_id:
                self._result = ("invalid", "callback client_id differs from the selected registration")
            else:
                self._result = ("code", code, client or self._client_id)
            self._event.set()
            ok = self._result[0] == "code"
        self._close_listener()
        if ok:
            return 200, "Sign-in received. You can close this window and return to the application."
        return 200, "Sign-in was not completed. You can close this window."

    def wait(self, *, timeout: float = ATTEMPT_LIFETIME, cancel: CancelHandle | None = None) -> ChatGPTProfile:
        """Finish the attempt: wait for the callback, exchange the code, validate identity and grant.

        Returns the registration's new profile handle. Never activates a different account.
        """
        if not (isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and 0 < timeout <= 3600):
            raise ConfigError("timeout must be a number > 0 and <= 3600 seconds")
        if cancel is not None and not isinstance(cancel, CancelHandle):
            raise ConfigError("cancel must be None or a CancelHandle")
        with self._lock:
            if self._waiting or self._state not in ("pending", "received"):
                raise _auth_error(f"this sign-in attempt is {self._state}", "sign_in_finished")
            self._waiting = True
        try:
            deadline = time.monotonic() + timeout
            while not self._event.wait(0.05):
                if cancel is not None and cancel.cancelled:
                    self.cancel()
                    exc = Cancelled("sign-in cancelled")
                    exc.sent = False
                    raise exc
                now = time.monotonic()
                if now >= self._expires:
                    self._expire()
                elif now >= deadline:
                    self._finish("cancelled")
                    raise _auth_error("sign-in was not completed before the timeout", "sign_in_timeout")
            with self._lock:
                state, result = self._state, self._result
            if state == "expired" or time.monotonic() >= self._expires:
                raise _auth_error("the sign-in attempt expired after five minutes", "sign_in_expired")
            if state == "cancelled" or result is None:
                if cancel is not None and cancel.cancelled:
                    exc = Cancelled("sign-in cancelled")
                    exc.sent = False
                    raise exc
                raise _auth_error("the sign-in attempt was cancelled", "sign_in_cancelled")
            if result[0] == "denied":
                self._set("failed")
                code = result[1] if result[1] in ("access_denied", "login_required", "consent_required",
                                                  "temporarily_unavailable", "server_error") else None
                raise _auth_error("ChatGPT sign-in was declined or refused", "consent_denied", code=code)
            if result[0] == "invalid":
                self._set("failed")
                raise _auth_error(f"rejected sign-in callback: {result[1]}", "invalid_callback")
            try:
                profile = self._manager._complete_sign_in(self, result[1], result[2], cancel, deadline)
            except BaseException:
                self._set("failed")
                raise
            self._set("completed")
            return profile
        finally:
            self._clear_secrets()
            self._close()

    def _set(self, state: str) -> None:
        with self._lock:
            if self._state in ("received", "committing"):
                self._state = state


def _shutdown(server: HTTPServer) -> None:
    try:
        server.shutdown()
    finally:
        server.server_close()


def _callback_handler(attempt: SignInAttempt) -> type:
    class Handler(BaseHTTPRequestHandler):
        timeout = 1.0
        server_version = "modelSpell"
        sys_version = ""

        def log_message(self, *args: Any) -> None:  # never log callback query strings
            pass

        def do_GET(self) -> None:
            try:
                status, text = attempt._on_callback(self.path, self.headers.get("Host"))
            except Exception:
                status, text = 500, "Callback failed."
            body = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            self.send_error(405)

    return Handler


# --- the account manager ---------------------------------------------------------------------------

class ChatGPTAccounts:
    """Caller-owned manager for ChatGPT registrations of one application (§4.2).

    app_name is the visible calling application; state_dir is its private configuration directory.
    storage="secure" keeps credentials in the Linux Secret Service; storage="session" keeps them in
    memory only, so closing or restarting requires a new sign-in. There is no global active account.
    """

    def __init__(self, app_name: str, *, state_dir: str | os.PathLike, storage: str = "secure") -> None:
        if not isinstance(app_name, str) or not 1 <= len(app_name) <= 64 or not app_name.isprintable() \
                or app_name != app_name.strip():
            raise ConfigError("app_name must be a printable, trimmed str of 1-64 characters")
        if storage not in ("secure", "session"):
            raise ConfigError("storage must be 'secure' or 'session'")
        try:
            path = Path(os.fspath(state_dir))
        except TypeError:
            raise ConfigError("state_dir must be a path") from None
        if not path.is_absolute():
            raise ConfigError("state_dir must be an absolute path to the application's private config directory")
        try:
            import fcntl  # noqa: F401  (POSIX locking: Linux and WSL2)
        except ImportError:
            raise ConfigError("ChatGPT accounts need POSIX file locking (Linux or WSL2)") from None
        self._app_name, self._storage = app_name, storage
        self._lock = threading.Lock()
        self._thread_locks: dict[str, threading.Lock] = {}
        self._closed = False
        self._binding_key = secrets.token_bytes(32)
        self._fenced: set[tuple[str, int]] = set()
        self._incomplete: dict[tuple[str, int], bool] = {}
        self._inflight: dict[tuple[str, int], set[CancelHandle]] = {}
        self._last_turn: dict[tuple[str, int], tuple[float, str | None]] = {}
        self._quarantine: dict[str, tuple[int, str | None]] = {}
        self._session_revocations: dict[tuple[str, int], tuple[str | None, bool]] = {}
        self._attempts: set[SignInAttempt] = set()
        self._oidc: dict | None = None
        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
            self._root = path / "modelspell-chatgpt"
            _private_dir(self._root)
            _private_dir(self._root / "registrations")
            _private_dir(self._root / "locks")
            self._host_id = self._manifest()
        except OSError as exc:
            raise ConfigError(f"cannot use state_dir: {exc.strerror or exc}") from None
        if storage == "secure":
            try:
                backend = _open_secret_service()
                if backend is None or not _qualified(backend):
                    raise _StorageError()
            except _StorageError as exc:
                raise _storage_error(exc) from None
            self._store: Any = _SecureStore(backend, f"modelspell-chatgpt:{app_name}:{self._host_id}")
        else:
            self._store = _SessionStore()

    # -- context management --
    def __enter__(self) -> "ChatGPTAccounts":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"ChatGPTAccounts(app_name={self._app_name!r}, storage={self._storage!r}, closed={self._closed})"

    def __reduce_ex__(self, protocol):
        raise TypeError("ChatGPTAccounts cannot be pickled")

    def close(self) -> None:
        """Close listeners and clear session-only secrets. Does not revoke a persistent registration."""
        with self._lock:
            self._closed = True
            attempts, self._attempts = list(self._attempts), set()
            self._quarantine.clear()
            self._session_revocations.clear()
            handles = [handle for group in self._inflight.values() for handle in group]
            self._store.clear()
        for attempt in attempts:
            attempt.cancel()
        for handle in handles:
            handle.cancel()

    # -- state files --
    def _manifest(self) -> str:
        path = self._root / "manifest.json"
        with self._file_lock(self._root / "locks" / "manifest.lock", time.monotonic() + _LOCK_WAIT):
            if path.exists():
                doc = _read_json_file(path)
                if not isinstance(doc, dict) or doc.get("schema") != _SCHEMA:
                    raise ConfigError("unknown modelSpell ChatGPT state schema; refusing to change it")
                if doc.get("app_name") != self._app_name:
                    raise ConfigError(f"state_dir belongs to application {doc.get('app_name')!r}; "
                                      "use that app_name or a different state_dir")
                host = doc.get("host_id")
                if not isinstance(host, str) or not re.fullmatch(r"urn:uuid:[0-9a-f-]{36}", host):
                    raise ConfigError("state_dir has an invalid host identifier")
                return host
            host = f"urn:uuid:{uuid.uuid4()}"
            _atomic_write(path, {"schema": _SCHEMA, "app_name": self._app_name, "host_id": host})
            return host

    def _meta_path(self, pid: str) -> Path:
        if not _PROFILE_ID.fullmatch(pid):
            raise ConfigError("invalid profile identifier")
        return self._root / "registrations" / f"{pid}.json"

    def _load_meta(self, pid: str) -> dict:
        try:
            meta = _read_json_file(self._meta_path(pid))
        except FileNotFoundError:
            raise _auth_error("unknown ChatGPT registration", "unknown_profile") from None
        except (OSError, ValueError):
            raise _auth_error("unreadable ChatGPT registration record", "unusable_record") from None
        if not isinstance(meta, dict) or meta.get("schema") != _SCHEMA or meta.get("profile_id") != pid:
            raise _auth_error("unknown ChatGPT registration schema; the record was left unchanged", "unusable_record")
        return meta

    def _write_meta(self, meta: dict, *, deadline: float | None = None) -> None:
        _atomic_write(self._meta_path(meta["profile_id"]), meta, deadline=deadline)

    @staticmethod
    def _metadata_io(until: float, lock_fd: int, operation, *args):
        """Bound the wait for non-secret metadata I/O while keeping the same flock until it exits."""
        _remaining(until)
        fd = os.dup(lock_fd)
        return _call_until(until, lambda: operation(*args), cleanup=lambda: os.close(fd))

    def _handle(self, meta: dict) -> ChatGPTProfile:
        pid, generation = meta["profile_id"], int(meta.get("generation") or 0)
        message = f"{pid}\0{meta.get('subject') or ''}\0{generation}".encode()
        binding = hmac.new(self._binding_key, message, hashlib.sha256).hexdigest()
        return ChatGPTProfile._make(self, pid, meta["label"], generation, binding)

    # -- locking (§5.4): one in-process lock and one cross-process lock per registration --
    @contextmanager
    def _file_lock(self, path: Path, deadline: float, cancel: CancelHandle | None = None,
                   *, bound_open: bool = False) -> Iterator[int]:
        import fcntl

        def open_lock():
            # The file object also closes the descriptor if open returns after the caller's deadline.
            flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            return open(path, "rb", buffering=0, opener=lambda name, _: os.open(name, flags, 0o600))

        with (_call_until(deadline, open_lock) if bound_open else open_lock()) as handle:
            fd = handle.fileno()
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    _wait_step(deadline, cancel)
            # Closing releases the flock after any deadline-bound metadata I/O drops its duplicate.
            yield fd

    @contextmanager
    def _locked(self, pid: str, deadline: float, cancel: CancelHandle | None = None,
                *, bound_open: bool = False) -> Iterator[int]:
        with self._thread_locked(pid, deadline, cancel):
            with self._file_lock(self._root / "locks" / f"{pid}.lock", deadline, cancel, bound_open=bound_open) as fd:
                yield fd

    @contextmanager
    def _thread_locked(self, pid: str, deadline: float, cancel: CancelHandle | None = None) -> Iterator[None]:
        with self._lock:
            lock = self._thread_locks.setdefault(pid, threading.Lock())
        if time.monotonic() >= deadline or (cancel is not None and cancel.cancelled):
            _wait_step(deadline, cancel)
        while not lock.acquire(timeout=max(0, min(0.05, deadline - time.monotonic()))):
            _wait_step(deadline, cancel)
        try:
            yield
        finally:
            lock.release()

    # -- validation helpers --
    def _check_open(self) -> None:
        if self._closed:
            raise _auth_error("this ChatGPTAccounts manager is closed", "manager_closed")

    def _check_profile(self, profile: Any) -> None:
        if not _plan.is_profile(profile) or profile._manager is not self:
            raise ConfigError("profile must be a ChatGPTProfile from this ChatGPTAccounts manager")
        self._check_open()

    def _read_record(self, pid: str) -> dict | None:
        try:
            return self._store.get(pid)
        except _StorageError as exc:
            raise _storage_error(exc) from None

    # -- public operations --
    def list_profiles(self) -> tuple[ChatGPTProfile, ...]:
        """Handles for this manager's registrations, oldest first. No network or inferred selection."""
        self._check_open()
        metas = []
        for path in sorted((self._root / "registrations").glob("prof_*.json")):
            pid = path.stem
            if not _PROFILE_ID.fullmatch(pid):
                continue
            meta = self._load_meta(pid)
            if meta.get("storage") == self._storage:
                metas.append(meta)
        metas.sort(key=lambda m: (m.get("created_at") or 0, m["profile_id"]))
        return tuple(self._handle(m) for m in metas)

    def start_sign_in(self, *, profile: ChatGPTProfile | None = None, label: str | None = None,
                      reconsent: bool = False) -> SignInAttempt:
        """Start a new registration, or reauthorize `profile`'s registration. Binds the loopback first."""
        self._check_open()
        if not isinstance(reconsent, bool):
            raise ConfigError("reconsent must be a bool")
        _deps()
        try:
            self._store.check()
        except _StorageError as exc:
            raise _storage_error(exc) from None
        if profile is None:
            if label is None:
                label = f"ChatGPT account {len(self.list_profiles()) + 1}"
            if not isinstance(label, str) or not 1 <= len(label) <= 100 or not label.isprintable():
                raise ConfigError("label must be a printable str of 1-100 characters")
            attempt = SignInAttempt._make(self, None, label.strip() or "ChatGPT account", DYNAMIC_CLIENT,
                                          reconsent, None)
        else:
            self._check_profile(profile)
            if label is not None:
                raise ConfigError("label applies only to a new registration")
            try:
                with self._locked(profile._id, time.monotonic() + _LOCK_WAIT):
                    meta = self._load_meta(profile._id)
                    if meta.get("storage") != self._storage:
                        raise ConfigError("that registration belongs to a different storage mode")
                    if not isinstance(meta.get("client_id"), str):
                        raise _auth_error("registration has no issued client; sign in as a new registration",
                                          "unusable_record")
                    generation = meta["generation"]
                    with self._lock:
                        fenced = (profile._id, generation) in self._fenced
                    record = None
                    if generation > meta["invalidated_through"] and (self._storage == "secure" or not fenced):
                        record = self._read_record(profile._id)
            except _LockTimeout:
                raise _auth_error("the registration is busy in another process", "session_busy") from None
            hint = None
            if (not fenced and record and record.get("schema") == _SCHEMA and record.get("generation") == generation
                    and record.get("subject") == meta.get("subject") and record.get("client_id") == meta["client_id"]
                    and isinstance(record.get("id_token"), str)):
                hint = record["id_token"]
            attempt = SignInAttempt._make(self, profile._id, meta["label"], meta["client_id"], reconsent, hint,
                                          baseline=(generation, meta["invalidated_through"]), was_fenced=fenced,
                                          had_secure_record=(self._storage == "secure" and record is not None
                                                             and record.get("generation") == generation))
        with self._lock:
            closed = self._closed
            if not closed:
                self._attempts.add(attempt)
        if closed:  # closed while the listener was being bound: never hand out a live attempt
            attempt.cancel()
            self._check_open()
        return attempt

    def status(self, profile: ChatGPTProfile) -> ChatGPTStatus:
        """A local snapshot: no refresh, model discovery or inference."""
        self._check_profile(profile)
        try:
            with self._locked(profile._id, time.monotonic() + _LOCK_WAIT):
                return self._status_locked(profile, self._load_meta(profile._id))
        except _LockTimeout:
            raise _auth_error("the registration is busy in another process", "session_busy") from None

    def _status_locked(self, profile: ChatGPTProfile, meta: dict) -> ChatGPTStatus:
        key = (profile._id, profile._generation)
        restart_safe = None
        with self._lock:
            fenced = key in self._fenced
            if key in self._incomplete:
                restart_safe = self._incomplete[key]
            turn = self._last_turn.get(key)
        state, record = None, None
        if fenced:
            state = "incomplete_sign_out" if key in self._incomplete else "signed_out"
        elif meta["generation"] != profile._generation or meta["invalidated_through"] >= profile._generation:
            state = _state(meta, None, profile._generation, time.time())
        else:
            try:
                record = self._store.get(profile._id)
            except _StorageError:
                state = "secure_storage_unavailable"
            if state is None:
                state = _state(meta, record, profile._generation, time.time())
        if state == "incomplete_sign_out" and restart_safe is None:
            restart_safe = int(meta.get("invalidated_through") or 0) >= profile._generation
        signed_in = state in ("identity_only", "ready", "renewal_needed")
        scope = record.get("scope") if isinstance(record, dict) else None
        plan = signed_in and isinstance(scope, list) and PLAN_SCOPE in scope
        current = state not in ("signed_out", "incomplete_sign_out")
        return ChatGPTStatus(profile_id=profile._id, label=meta["label"], signed_in=signed_in,
                             plan_access_granted=plan, credential_state=state, storage=self._storage,
                             email=meta.get("email") if current else None,
                             name=meta.get("name") if current else None,
                             sign_out_restart_safe=restart_safe,
                             last_turn_at=turn[0] if turn and signed_in else None,
                             last_turn_model=turn[1] if turn and signed_in else None,
                             renewable=bool(record and record.get("refresh_token") and signed_in))

    def sign_out(self, profile: ChatGPTProfile, *, timeout: float = 15.0) -> SignOutResult:
        """Stop local use now, then try revocation and credential deletion within `timeout` (§5.5)."""
        self._check_profile(profile)
        if not (isinstance(timeout, (int, float)) and not isinstance(timeout, bool) and 0 < timeout <= 300):
            raise ConfigError("timeout must be a number > 0 and <= 300 seconds")
        deadline = time.monotonic() + timeout
        pid, generation = profile._id, profile._generation
        key = (pid, generation)
        session_only = isinstance(self._store, _SessionStore)
        session_revocation = None
        with self._lock:
            self._fenced.add(key)
            handles = self._inflight.pop(key, set())
            self._last_turn.pop(key, None)
            if session_only:
                record = self._store.get(pid)
                if record is not None and record.get("generation") == generation:
                    token, client_id = record.get("refresh_token"), record.get("client_id")
                    rotating = bool(record.get("renewal_in_progress"))
                    session_revocation = (token, client_id, rotating)
                    self._store.delete(pid)
                    if rotating:
                        self._session_revocations[key] = (token, True)
                del record
            else:
                self._incomplete.setdefault(key, False)
        for handle in handles:
            handle.cancel()
        if session_only:
            remote = self._revoke_session(key, session_revocation, deadline)
            return SignOutResult(True, True, remote, None if remote else "remote_revocation_unconfirmed")

        invalidated = deleted = had_record = remote = False
        try:
            with self._locked(pid, deadline, bound_open=True) as lock_fd:
                meta = self._metadata_io(deadline, lock_fd, self._load_meta, pid)
                client_id = meta.get("client_id")
                replaced = generation < meta["generation"]
                invalidated = replaced
                if not replaced and generation > 0:
                    try:
                        meta = dict(meta, invalidated_through=generation, pending_cleanup=True)
                        self._metadata_io(deadline, lock_fd, lambda: self._write_meta(meta, deadline=deadline))
                        invalidated = True
                    except TimeoutError:
                        raise
                    except OSError:
                        pass
                try:
                    record = self._store.get(pid, deadline=deadline)
                except _StorageError:
                    record = None
                had_record = record is not None and record.get("generation") == generation
                token_ref = (record.get("refresh_token")
                             if had_record and not record.get("renewal_in_progress") else None)
                deleted = self._delete_generation(pid, generation, deadline=deadline)
                with self._lock:
                    quarantined = self._quarantine.get(pid)
                    if quarantined is not None and quarantined[0] == generation:
                        self._quarantine.pop(pid)
                        token_ref = quarantined[1] if not replaced else None
                remote = self._revoke(token_ref, client_id, deadline)
                if deleted and invalidated and not replaced and meta.get("pending_cleanup"):
                    self._metadata_io(deadline, lock_fd, lambda: self._write_meta(
                        dict(meta, pending_cleanup=False), deadline=deadline))
        except (_LockTimeout, Cancelled, ConfigError, OSError):
            pass
        except ChatGPTAuthError as exc:
            if exc.reason not in ("unusable_record", "unknown_profile"):
                raise
        # When the metadata write fails, verified removal fences any attempt that saw this record.
        # An already absent record provides no such change for a pending writer to observe.
        restart_safe = invalidated or (deleted and had_record)
        with self._lock:
            if deleted and restart_safe:
                self._incomplete.pop(key, None)
            else:
                self._incomplete[key] = restart_safe
        if not deleted or not restart_safe:
            reason = "local_cleanup_incomplete"
        elif not remote:
            reason = "remote_revocation_unconfirmed"
        else:
            reason = None
        return SignOutResult(deleted, restart_safe, remote, reason)

    def _revoke_session(self, key: tuple[str, int], revocation: tuple[str | None, str | None, bool] | None,
                        deadline: float) -> bool:
        if revocation is None:
            return False
        token, client_id, uncertain = revocation
        if uncertain:
            try:
                with self._thread_locked(key[0], deadline), self._lock:
                    token, uncertain = self._session_revocations.get(key, (token, True))
            except _LockTimeout:
                return False
            finally:
                with self._lock:
                    self._session_revocations.pop(key, None)
        return not uncertain and self._revoke(token, client_id, deadline)

    def _delete_generation(self, pid: str, generation: int, *, deadline: float | None = None) -> bool:
        """Delete the secret record unless it belongs to a newer generation; True when verified absent."""
        try:
            record = self._store.get(pid, deadline=deadline)
            if isinstance(record, dict) and isinstance(record.get("generation"), int) \
                    and record["generation"] > generation:
                return True  # a newer session owns the record; ours is gone
            if record is not None:
                self._store.delete(pid, deadline=deadline)
            return self._store.get(pid, deadline=deadline) is None
        except _StorageError:
            return False

    def _revoke(self, token: str | None, client_id: str | None, deadline: float) -> bool:
        """Remote revocation at the validated discovery endpoint; one idempotent retry within the bound."""
        if not token or not isinstance(client_id, str):
            return False
        try:
            _, WebApplicationClient = _deps()
            config = self._oidc_config(min(_AUTH_TIMEOUT, _remaining(deadline)), deadline=deadline)
            _, _, body = WebApplicationClient(client_id).prepare_token_revocation_request(
                config["revocation_endpoint"], token, token_type_hint="refresh_token", client_id=client_id)
        except (ModelSpellError, ValueError, OSError):
            return False
        fields = dict(urllib.parse.parse_qsl(body))
        for _ in range(2):
            remaining = deadline - time.monotonic()
            if remaining <= 0.1:
                return False
            try:
                return _post_form(config["revocation_endpoint"], fields, min(_AUTH_TIMEOUT, remaining),
                                  (token,), expect_json=False, deadline=deadline) == 200
            except ChatGPTAuthError as exc:
                if exc.status is None or exc.status < 500:
                    return False
            except (ModelSpellError, OSError):
                pass
        return False

    # -- OpenID configuration and identity validation (§5.1, §5.2) --
    def _oidc_config(self, timeout: float, *, deadline: float | None = None) -> dict:
        with self._lock:
            if self._oidc is not None:
                return self._oidc
        doc = _get_json(DISCOVERY_URL, timeout, deadline)
        if not isinstance(doc, dict) or doc.get("issuer") != ISSUER:
            raise _auth_error("OpenID discovery issuer is not OpenAI's", "discovery_invalid")
        config = {}
        for name in ("jwks_uri", "revocation_endpoint"):
            if not _same_origin(doc.get(name)):
                raise _auth_error(f"OpenID discovery {name} is not on {ISSUER}", "discovery_invalid")
            config[name] = doc[name]
        with self._lock:
            self._oidc = config
        return config

    def _validate_id_token(self, token: str, client_id: str, *, nonce: str | None, subject: str | None,
                           pause) -> dict:
        jwt, _ = _deps()
        config = self._oidc_config(_AUTH_TIMEOUT)

        try:
            header = jwt.get_unverified_header(token)  # only to select a trusted key by kid
        except (jwt.PyJWTError, ValueError, TypeError):
            raise _invalid_identity("token_invalid") from None
        rejected_key = "signing_key_or_signature_rejected"
        if header.get("alg") != "RS256":
            raise _invalid_identity(rejected_key)
        try:
            keys = _get_json(config["jwks_uri"], _AUTH_TIMEOUT)
        except ResponseFormatError:
            raise _invalid_identity(rejected_key) from None
        except ModelSpellError:
            raise _invalid_identity("signing_keys_unavailable") from None
        try:
            if not isinstance(keys, dict) or not isinstance(keys.get("keys"), list):
                raise ValueError()
            raw = next((k for k in keys["keys"] if isinstance(k, dict) and k.get("kid") == header.get("kid")), None)
            if raw is None or raw.get("kty") != "RSA" or raw.get("use") not in (None, "sig") \
                    or raw.get("alg") not in (None, "RS256"):
                raise ValueError()
            key = jwt.PyJWK.from_dict(raw, algorithm="RS256").key
            if key.key_size < 2048:
                raise ValueError()
        except Exception:
            raise _invalid_identity(rejected_key) from None
        try:
            return self._verify_id_token(jwt, key, token, client_id, nonce, subject)
        except ChatGPTAuthError as exc:
            if (exc.reason, exc.diagnostic) != ("identity_invalid", "token_not_yet_valid") or not pause():
                raise
        return self._verify_id_token(jwt, key, token, client_id, nonce, subject)

    @staticmethod
    def _verify_id_token(jwt, key, token, client_id, nonce, subject):
        rejected_key = "signing_key_or_signature_rejected"
        required = ["iss", "aud", "sub", "exp", "iat"] + (["nonce"] if nonce is not None else [])
        try:
            claims = jwt.decode(token, key, algorithms=["RS256"], audience=client_id, issuer=ISSUER,
                                leeway=_LEEWAY, options={"require": required})
        except jwt.InvalidSignatureError:
            raise _invalid_identity(rejected_key) from None
        except jwt.InvalidIssuerError:
            raise _invalid_identity("issuer_mismatch") from None
        except jwt.InvalidAudienceError:
            raise _invalid_identity("audience_mismatch") from None
        except jwt.ExpiredSignatureError:
            raise _invalid_identity("token_expired") from None
        except jwt.ImmatureSignatureError:
            raise _invalid_identity("token_not_yet_valid") from None
        except jwt.MissingRequiredClaimError as exc:
            raise _invalid_identity("nonce_invalid" if nonce is not None and exc.claim == "nonce" else "token_invalid") from None
        except Exception:
            raise _invalid_identity("token_invalid") from None
        if nonce is not None and not _matches_ascii(claims.get("nonce"), nonce):
            raise _invalid_identity("nonce_invalid")
        if not isinstance(claims.get("sub"), str) or not claims["sub"]:
            raise _invalid_identity("token_invalid")
        if isinstance(claims.get("aud"), list) and len(claims["aud"]) > 1 and claims.get("azp") != client_id:
            raise _invalid_identity("authorized_party_mismatch")
        if "sid" in claims and (not isinstance(claims["sid"], str) or not claims["sid"]):
            raise _invalid_identity("token_invalid")
        if isinstance(claims.get("iat"), (int, float)) and claims["iat"] > time.time() + _LEEWAY:
            raise _invalid_identity("token_not_yet_valid")
        if subject is not None and claims["sub"] != subject:
            raise _auth_error("the signed-in account differs from the selected registration", "identity_mismatch")
        return claims

    # -- sign-in completion --
    def _complete_sign_in(self, attempt: SignInAttempt, code: str, client_id: str,
                          cancel: CancelHandle | None, caller_deadline: float) -> ChatGPTProfile:
        _, WebApplicationClient = _deps()
        self._check_open()
        if cancel is not None and cancel.cancelled:
            exc = Cancelled("sign-in cancelled")
            exc.sent = False
            raise exc
        deadline = time.monotonic() + _LOCK_WAIT
        if attempt._new:  # persist the issued client before exchange, provisionally (§5.2)
            pid = f"prof_{uuid.uuid4().hex}"
            meta = {"schema": _SCHEMA, "profile_id": pid, "label": attempt._label, "storage": self._storage,
                    "client_id": client_id, "subject": None, "email": None, "name": None, "generation": 0,
                    "invalidated_through": 0, "pending_cleanup": False, "created_at": time.time()}
            try:
                with self._locked(pid, deadline):
                    self._write_meta(meta)
            except (OSError, _LockTimeout):
                raise _auth_error("could not save the new registration", "state_write_failed") from None
            attempt._profile_id, attempt._new = pid, False
        else:
            pid = attempt._profile_id
            meta = self._load_meta(pid)
            if meta.get("client_id") != client_id:
                raise _auth_error("callback client differs from the selected registration", "invalid_callback")
        subject = meta.get("subject")
        body = WebApplicationClient(client_id).prepare_request_body(
            code=code, redirect_uri=attempt._redirect_uri, include_client_id=True,
            code_verifier=attempt._verifier, resource=RESOURCE)
        receipt = _ExchangeTiming(measure_service_clock=True)
        try:
            doc = _post_form(TOKEN_URL, dict(urllib.parse.parse_qsl(body)), _AUTH_TIMEOUT,
                             (code, attempt._verifier, attempt._url), timing=receipt)
        except ChatGPTAuthError as exc:
            if exc.code == "invalid_grant":
                raise _auth_error("the authorization code was refused; start sign-in again", "invalid_grant",
                                  status=exc.status, code=exc.code) from None
            raise _auth_error(f"token exchange failed: {exc}", "token_exchange_failed", status=exc.status,
                              code=exc.code) from None
        except (ConnectError, RequestTimeout) as exc:
            error_type = _ExchangeTimeout if isinstance(exc, RequestTimeout) else _ExchangeConnectError
            raise error_type("the sign-in service could not be reached during exchange",
                             reason="token_exchange_failed") from None
        except ModelSpellError as exc:
            raise _auth_error(f"token exchange failed: {type(exc).__name__}", "token_exchange_failed") from None
        with attempt._lock:
            attempt._clock_offset_seconds = receipt.clock_offset
        try:
            tokens = _tokens(doc, require_id=True, now=receipt.wall)
        except ValueError as exc:
            raise _auth_error(f"unusable token response: {exc}", "token_response_invalid") from None
        claims = self._validate_id_token(
            tokens.id_token, client_id, nonce=attempt._nonce, subject=subject,
            pause=lambda: attempt._pause_for_recheck(caller_deadline, deadline, cancel))
        rechecked = attempt.time_recheck == "rechecked"
        commit_deadline = min(deadline, caller_deadline, attempt._expires) if rechecked else deadline
        with attempt._lock:
            if attempt._state != "received":
                raise _auth_error("the sign-in attempt was cancelled", "sign_in_cancelled")
        email = claims.get("email") if claims.get("email_verified") is True and isinstance(claims.get("email"), str) \
            and claims["email"] else None
        name = claims.get("name") if isinstance(claims.get("name"), str) and claims["name"] else None
        try:
            with self._locked(pid, commit_deadline, cancel=cancel if rechecked else None):
                with attempt._lock:
                    if rechecked:
                        attempt._check_recheck_budget(caller_deadline, deadline, cancel)
                meta = self._load_meta(pid)
                previous = (pid, meta["generation"])
                with self._lock:
                    self._check_open()
                    incomplete = previous in self._incomplete
                    fenced = previous in self._fenced
                if (meta["generation"], meta["invalidated_through"]) != attempt._baseline or (
                    fenced and not attempt._was_fenced
                ):
                    raise _auth_error("the registration changed during sign-in", "sign_in_finished")
                if attempt._had_secure_record:
                    current_record = self._read_record(pid)
                    if current_record is None or current_record.get("generation") != meta["generation"]:
                        raise _auth_error("credentials were removed during sign-in", "sign_in_finished")
                if meta.get("subject") not in (None, claims["sub"]):
                    raise _auth_error("the signed-in account differs from the selected registration",
                                      "identity_mismatch")
                if incomplete or meta.get("pending_cleanup"):
                    try:
                        _access_expiry(tokens, receipt)
                    except ValueError:
                        raise _auth_error("access token expired before sign-in completed",
                                          "token_response_invalid") from None
                    if not self._delete_generation(pid, meta["generation"]):
                        raise _auth_error("an earlier sign-out left credentials behind; retry sign_out() for this "
                                          "registration first", "incomplete_sign_out")
                generation = max(int(meta.get("generation") or 0), int(meta.get("invalidated_through") or 0)) + 1
                record = {"schema": _SCHEMA, "generation": generation, "version": 1, "subject": claims["sub"],
                          "client_id": client_id, "access_token": tokens.access_token,
                          "refresh_token": tokens.refresh_token, "id_token": tokens.id_token,
                          "scope": list(tokens.scope or ()),
                          "earliest_refresh_at": tokens.earliest_refresh_at, "renewal_in_progress": False,
                          "unusable": False}
                try:
                    with attempt._lock, self._lock:
                        self._check_open()
                        key = (pid, meta["generation"])
                        if rechecked:
                            attempt._check_recheck_budget(caller_deadline, deadline, cancel)
                        try:
                            record["expires_at"] = _access_expiry(tokens, receipt)
                        except ValueError:
                            raise _auth_error("access token expired before sign-in completed",
                                              "token_response_invalid") from None
                        if (attempt._state != "received" or time.monotonic() >= attempt._expires
                                or (cancel is not None and cancel.cancelled)
                                or (key in self._fenced and not attempt._was_fenced)):
                            raise _auth_error("the sign-in attempt is no longer active", "sign_in_finished")
                        attempt._state = "committing"
                        if isinstance(self._store, _SessionStore):
                            self._store.put(pid, record)
                    if not isinstance(self._store, _SessionStore):
                        self._store.put(pid, record)
                except _StorageError as exc:
                    raise _storage_error(exc) from None
                meta.update(subject=claims["sub"], email=email, name=name, generation=generation,
                            pending_cleanup=False, client_id=client_id)
                try:
                    self._write_meta(meta)
                except OSError:
                    try:
                        self._store.delete(pid)
                    except _StorageError:
                        pass
                    raise _auth_error("could not save the registration state", "state_write_failed") from None
        except _LockTimeout:
            if rechecked:
                with attempt._lock:
                    attempt._check_recheck_budget(caller_deadline, deadline, cancel)
            raise _auth_error("the registration is busy in another process", "session_busy") from None
        with self._lock:
            self._attempts.discard(attempt)
            quarantined = self._quarantine.get(pid)
            if quarantined is not None and quarantined[0] < generation:
                self._quarantine.pop(pid)
            self._incomplete.pop(previous, None)
            self._last_turn.pop(previous, None)
        return self._handle(meta)

    # -- dispatch credentials (§5.4) --
    def _credentials(self, profile: ChatGPTProfile, cancel: CancelHandle | None) -> str:
        self._check_profile(profile)
        key = (profile._id, profile._generation)
        self._check_fence(key)
        try:
            with self._locked(profile._id, time.monotonic() + _LOCK_WAIT, cancel):
                meta = self._load_meta(profile._id)
                self._check_fence(key)
                if profile._generation <= meta["invalidated_through"]:
                    state = "incomplete_sign_out" if meta.get("pending_cleanup") else "signed_out"
                    raise _state_error(state)
                record = self._read_record(profile._id)
                state = _state(meta, record, profile._generation, time.time())
                if state == "ready":
                    return record["access_token"]
                if state != "renewal_needed":
                    raise _state_error(state)
                token = self._renew(profile, meta, record)
        except _LockTimeout:
            raise _auth_error("the registration is busy in another process", "session_busy") from None
        self._check_open()
        if cancel is not None and cancel.cancelled:  # renewal was finished and persisted first
            raise Cancelled("cancelled before sending")
        self._check_fence(key)
        return token

    def _check_fence(self, key: tuple[str, int]) -> None:
        with self._lock:
            fenced, incomplete = key in self._fenced, key in self._incomplete
        if fenced:
            raise _state_error("incomplete_sign_out" if incomplete else "signed_out")

    def _renew(self, profile: ChatGPTProfile, meta: dict, record: dict) -> str:
        """Crash-safe rotation: mark in progress, exchange once, commit the validated successor."""
        _, WebApplicationClient = _deps()
        pid = profile._id
        def save(value: dict) -> None:
            if isinstance(self._store, _SessionStore):
                with self._lock:
                    self._check_open()
                    key = (pid, profile._generation)
                    if key in self._fenced:
                        if key in self._session_revocations:
                            self._session_revocations[key] = (value.get("refresh_token"),
                                                              bool(value.get("renewal_in_progress")))
                        raise _state_error("signed_out")
                    self._store.put(pid, value)
            else:
                self._store.put(pid, value)

        try:
            save(dict(record, renewal_in_progress=True))
        except _StorageError as exc:
            raise _storage_error(exc) from None
        secret_values = (record.get("refresh_token"), record.get("access_token"), record.get("id_token"))
        body = WebApplicationClient(meta["client_id"]).prepare_refresh_body(
            refresh_token=record["refresh_token"], resource=RESOURCE, client_id=meta["client_id"])
        fields = dict(urllib.parse.parse_qsl(body))

        def restore(reason: str, message: str, **kw: Any) -> ChatGPTAuthError:
            try:
                save(record)
            except _StorageError:
                return _auth_error("renewal outcome is uncertain; sign in again", "renewal_uncertain")
            return _auth_error(message, reason, **kw)

        receipt = _ExchangeTiming()
        try:
            doc = _post_form(TOKEN_URL, fields, _AUTH_TIMEOUT, secret_values, timing=receipt)
        except ChatGPTAuthError as exc:
            if exc.code in _TERMINAL_REFRESH:
                unusable = dict(record, renewal_in_progress=False, unusable=True, access_token=None,
                                refresh_token=None)
                try:
                    save(unusable)
                except _StorageError:
                    pass
                raise _auth_error("the ChatGPT session can no longer be renewed; sign in again",
                                  "reauthorization_required", status=exc.status, code=exc.code) from None
            raise _auth_error("renewal outcome is uncertain; sign in again", "renewal_uncertain",
                              status=exc.status, code=exc.code) from None
        except ModelSpellError as exc:
            if getattr(exc, "_auth_sent", True) is False:
                raise restore("renewal_temporarily_unavailable",
                              f"token renewal is temporarily unavailable ({type(exc).__name__})") from None
            raise _auth_error("renewal outcome is uncertain; sign in again", "renewal_uncertain") from None

        def pause():
            wake = time.monotonic() + _TIME_RECHECK_DELAY
            while (remaining := wake - time.monotonic()) > 0:
                self._check_open()
                time.sleep(min(0.05, remaining))
            self._check_open()
            return True

        try:
            tokens = _tokens(doc, require_id=False, now=receipt.wall)
            if tokens.id_token is not None:
                self._validate_id_token(tokens.id_token, meta["client_id"], nonce=None,
                                        subject=meta.get("subject"), pause=pause)
            expires_at = _access_expiry(tokens, receipt)
        except (ValueError, ModelSpellError):
            raise _auth_error("renewal returned an unusable response; sign in again", "renewal_uncertain") from None
        scope = list(tokens.scope) if tokens.scope is not None else list(record.get("scope") or ())
        successor = dict(record, version=int(record.get("version") or 0) + 1, access_token=tokens.access_token,
                         refresh_token=tokens.refresh_token, id_token=tokens.id_token or record.get("id_token"),
                         scope=scope, expires_at=expires_at, earliest_refresh_at=tokens.earliest_refresh_at,
                         renewal_in_progress=False)
        try:
            save(successor)
        except _StorageError:
            with self._lock:
                if not self._closed:
                    self._quarantine[pid] = (profile._generation, tokens.refresh_token)
            raise _auth_error("renewed credentials could not be stored securely; sign in again",
                              "renewal_persist_failed") from None
        if PLAN_SCOPE not in scope:
            raise _state_error("identity_only")
        return successor["access_token"]

    # -- dispatch bookkeeping --
    def _register_inflight(self, profile: ChatGPTProfile, handle: CancelHandle) -> None:
        self._check_profile(profile)
        key = (profile._id, profile._generation)
        with self._lock:
            if self._closed or key in self._fenced:
                handle.cancel()
            self._inflight.setdefault(key, set()).add(handle)

    def _unregister_inflight(self, profile: ChatGPTProfile, handle: CancelHandle) -> None:
        with self._lock:
            handles = self._inflight.get((profile._id, profile._generation))
            if handles is not None:
                handles.discard(handle)

    def _note_turn(self, profile: ChatGPTProfile, model: str | None) -> None:
        key = (profile._id, profile._generation)
        with self._lock:
            if key not in self._fenced and not self._closed:
                self._last_turn[key] = (time.time(), model)


def _wait_step(deadline: float, cancel: CancelHandle | None) -> None:
    if cancel is not None and cancel.cancelled:
        exc = Cancelled("cancelled before sending")
        exc.sent = False
        raise exc
    if time.monotonic() >= deadline:
        raise _LockTimeout()
    time.sleep(max(0, min(0.02, deadline - time.monotonic())))


def _state(meta: dict, record: dict | None, generation: int, now: float) -> str:
    """The credential state of one profile generation from committed metadata and its secret record."""
    invalidated = int(meta.get("invalidated_through") or 0)
    if meta.get("pending_cleanup") and invalidated >= generation > 0:
        return "incomplete_sign_out"
    if generation <= 0 or generation != meta.get("generation") or generation <= invalidated:
        return "signed_out"
    if record is None:
        return "signed_out"
    if (record.get("schema") != _SCHEMA or record.get("subject") != meta.get("subject")
            or record.get("client_id") != meta.get("client_id")):
        return "reauthorization_required"  # fail closed; the record is left unchanged
    if record.get("generation") != generation:
        return "signed_out"
    if record.get("unusable"):
        return "reauthorization_required"
    if record.get("renewal_in_progress"):
        return "renewal_uncertain"
    expires = record.get("expires_at")
    earliest = record.get("earliest_refresh_at")
    if (not _positive_time(expires) or (earliest is not None and not _positive_time(earliest))
            or not isinstance(record.get("access_token"), str) or not record["access_token"]):
        return "reauthorization_required"
    scope = record.get("scope")
    if not isinstance(scope, list) or PLAN_SCOPE not in scope:
        return "identity_only" if now < expires else "reauthorization_required"
    can_renew = (bool(record.get("refresh_token"))
                 and (earliest is None or now >= earliest))
    if can_renew and now >= expires - _REFRESH_MARGIN:
        return "renewal_needed"
    return "ready" if now < expires else "reauthorization_required"


_STATE_ERRORS = {
    "signed_out": "this ChatGPT profile is signed out",
    "identity_only": "signed in, but ChatGPT plan usage was not granted; reauthorize with reconsent=True "
                     "only after the user asks",
    "reauthorization_required": "the ChatGPT session must be reauthorized with start_sign_in(profile=...)",
    "renewal_uncertain": "an earlier renewal did not finish cleanly; reauthorize with start_sign_in(profile=...)",
    "incomplete_sign_out": "this profile was signed out but its local cleanup is incomplete; retry sign_out()",
}
_STATE_REASONS = {"identity_only": "plan_permission_missing"}


def _state_error(state: str) -> ChatGPTAuthError:
    return _auth_error(_STATE_ERRORS.get(state, f"profile is not usable ({state})"),
                       _STATE_REASONS.get(state, state))
