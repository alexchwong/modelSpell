"""Sign in with ChatGPT for the `chatgpt_plan` endpoint (0.4.2 spec v1.1 §4.2, §5).

A caller-owned `ChatGPTAccounts` manager registers this application with the owner's ChatGPT
account, keeps credentials in Linux Secret Service, in private files or in memory, renews them
under a cross-process lock, and signs out. It hands out opaque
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
from .errors import Cancelled, ConfigError, ConnectError, ModelSpellError, RequestTimeout, ResponseFormatError, UnsupportedSetting

__all__ = ["ChatGPTAccounts", "ChatGPTProfile", "ChatGPTStatus", "SignInAttempt", "SignOutResult",
           "ChatGPTAuthError", "ChatGPTRequestError", "CREDENTIAL_STATES", "USAGE_SETTINGS_URL",
           "StorageOption", "ConnectionRef", "ConnectionInfo", "ChatGPTConnection", "AccountGuidance",
           "storage_options", "connection_info", "clear_connection", "account_guidance",
           "resolve_storage", "check_secure_storage"]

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
                     "reauthorization_required", "secure_storage_unavailable", "incomplete_sign_out",
                     "file_storage_unavailable")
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
    except TimeoutError:
        raise _StorageError() from None
    except (OSError, KeyError, ValueError):
        raise _StorageError(diagnostic="storage_unavailable" if connected else "session_bus_unavailable") from None
    except Exception:
        raise _StorageError() from None


def _qualified(backend: Any) -> bool:
    from keyring.backends import SecretService
    return type(backend) is SecretService.Keyring


def _secure_backend() -> Any:
    backend = _open_secret_service()
    if backend is None or not _qualified(backend):
        raise _StorageError()
    return backend


def check_secure_storage() -> None:
    """Check the Linux Secret Service and its unlocked default collection without reading credentials."""
    try:
        if _secret_service_locked(_secure_backend()):
            raise _StorageError(diagnostic="collection_locked")
    except _StorageError as exc:
        raise _storage_error(exc) from None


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
            try:
                return secretstorage.Collection(connection).is_locked()
            except (secretstorage.ItemNotFoundException, secretstorage.SecretServiceNotAvailableException):
                raise _StorageError(diagnostic="secret_service_unavailable") from None
    except _StorageError:
        raise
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


@dataclass(frozen=True)
class StorageOption:
    id: str
    label: str
    persistent: bool
    recommended: bool
    disclosure: str
    prerequisites: str
    available: bool | None


@dataclass(frozen=True)
class ConnectionRef:
    storage: str
    profile_id: str = field(repr=False)
    generation: int = field(repr=False)
    model: str


@dataclass(frozen=True)
class ConnectionInfo:
    first_use: bool
    saved: ConnectionRef | None


@dataclass(frozen=True)
class ChatGPTConnection:
    profile: ChatGPTProfile = field(repr=False)
    reference: ConnectionRef
    preference_updated: bool


@dataclass(frozen=True)
class AccountGuidance:
    actions: tuple[str, ...]
    reason: str | None
    diagnostic: str | None
    message: str


_STORAGE_OPTIONS = (
    StorageOption("file", "Remember me on this device", True, True,
                  "This device stores your login credentials in an unencrypted file. Programs running as you "
                  "can read it, and backups may copy it. On WSL2, Windows apps using \\\\wsl$ have the Linux "
                  "distribution’s default-user permissions and can read that user’s credentials.",
                  "Use a private local filesystem. On WSL2, use the Linux home filesystem.", None),
    StorageOption("secure", "Remember me (Linux Secret Service required)", True, False, "Credentials are kept in the system keyring.",
                  "Requires an available, unlocked Linux Secret Service and its Python clients.", None),
    StorageOption("session", "This session", False, False, "Credentials are cleared when this process exits.",
                  "Uses process memory.", None),
)


def storage_options() -> tuple[StorageOption, ...]:
    """Describe storage without probing services or selecting a mode."""
    return _STORAGE_OPTIONS


class _StorageError(Exception):
    def __init__(self, message="secure storage is unavailable", *, diagnostic="storage_unavailable"):
        super().__init__(message)
        self.diagnostic = diagnostic


class _FileStorageError(_StorageError):
    pass


def _storage_error(exc: _StorageError) -> ChatGPTAuthError:
    if isinstance(exc, _FileStorageError):
        return _auth_error("Private credential files are unavailable.", "file_storage_unavailable",
                           diagnostic=exc.diagnostic)
    return _auth_error("secure credential storage (Linux Secret Service) is unavailable",
                       "secure_storage_unavailable", diagnostic=exc.diagnostic)


class _LockTimeout(Exception):
    pass


class _SessionStore:
    """Credentials in memory only (storage="session"): nothing is written, a restart forgets them."""
    mode = "session"
    persistent = False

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
    persistent = True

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
        except (ValueError, RecursionError):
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


def _read_json_file(path: Path, *, directory: int | None = None) -> Any:
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, dir_fd=directory)
    with os.fdopen(fd, "r", encoding="utf-8") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                or (directory is not None and (stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1))
                or (hasattr(os, "getuid") and info.st_uid != os.getuid())):
            raise ConfigError(f"{path} is not a private regular file")
        return json.load(handle)


def _atomic_write(path: Path, value: Any, *, deadline: float | None = None,
                  directory: int | None = None) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        if deadline is not None:
            _remaining(deadline)
        if directory is None:
            os.replace(tmp, path)
        else:
            os.replace(tmp, path, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        try:
            os.unlink(tmp, dir_fd=directory)
        except OSError:
            pass
        raise
    if directory is not None:
        os.fsync(directory)
        return
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


@contextmanager
def _private_directory(path: Path, *, create: bool = False) -> Iterator[int]:
    """Open each path component without following links, then check the private leaf."""
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open(path.anchor, flags)
    try:
        for name in path.parts[1:]:
            if name == "..":
                raise ConfigError("Parent traversal in a private state path")
            try:
                child = os.open(name, flags, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(name, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                os.fsync(fd)
                child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
                raise ConfigError("A state directory ancestor is writable by other users")
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ConfigError("The state directory must be private and owned by the current user")
        yield fd
    finally:
        os.close(fd)


def _private_entry(directory: int, name: str) -> bool:
    try:
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid() or info.st_nlink != 1):
        raise ConfigError("Unsafe entry in private state")
    return True


def _checked_unlink(directory: int, name: str, deadline: float | None = None) -> None:
    if not _private_entry(directory, name):
        return
    if deadline is not None:
        _remaining(deadline)
    os.unlink(name, dir_fd=directory)


class _FileStore:
    mode = "file"
    persistent = True

    def __init__(self, root: Path, host_id: str):
        self._root = root
        self._host_id = host_id

    @contextmanager
    def _directory(self, *, create: bool = False) -> Iterator[int | None]:
        try:
            with _private_directory(self._root) as parent:
                if create:
                    try:
                        os.mkdir("credentials", 0o700, dir_fd=parent)
                    except FileExistsError:
                        pass
                    else:
                        os.fsync(parent)
                if "credentials" not in os.listdir(parent):
                    yield None
                else:
                    fd = os.open("credentials", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                                 dir_fd=parent)
                    try:
                        info = os.fstat(fd)
                        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
                            raise ConfigError("The credential directory must be private")
                        yield fd
                    finally:
                        os.close(fd)
        except (ConfigError, NotADirectoryError):
            raise _FileStorageError(diagnostic="unsafe_path") from None
        except OSError:
            raise _FileStorageError(diagnostic="storage_unavailable") from None

    def check(self) -> None:
        with self._directory():
            pass

    def _read_owned(self, fd: int, pid: str, deadline: float | None = None) -> dict | None:
        try:
            if deadline is not None:
                _remaining(deadline)
            record = _read_json_file(Path(f"{pid}.json"), directory=fd)
        except FileNotFoundError:
            return None
        except ValueError:
            raise _FileStorageError(diagnostic="unreadable_record") from None
        if (not isinstance(record, dict) or type(record.get("schema")) is not int or record["schema"] != _SCHEMA
                or record.get("host_id") != self._host_id or record.get("profile_id") != pid
                or record.get("storage") != "file"
                or type(record.get("generation")) is not int or record["generation"] < 1
                or not isinstance(record.get("client_id"), str) or not record["client_id"]
                or not isinstance(record.get("subject"), str) or not record["subject"]):
            raise _FileStorageError(diagnostic="unreadable_record")
        return record

    def get(self, pid: str, *, deadline: float | None = None) -> dict | None:
        with self._directory() as fd:
            record = self._read_owned(fd, pid, deadline) if fd is not None else None
            if record is None:
                return None
            if not _valid_credential_record(record) or record["access_token"] is None:
                raise _FileStorageError(diagnostic="unreadable_record")
            # Confirm any replacement whose writer could not finish syncing the directory.
            os.fsync(fd)
            return record

    @staticmethod
    def _temporary_names(fd: int, pid: str) -> list[str]:
        pattern = re.compile(rf"\.{pid}\.json\.[0-9a-f]{{16}}\.tmp")
        return [name for name in os.listdir(fd) if pattern.fullmatch(name)]

    def put(self, pid: str, record: dict) -> None:
        try:
            with self._directory(create=True) as fd:
                existing = self._read_owned(fd, pid)
                if existing is not None and (existing["generation"] > record["generation"]
                        or existing["client_id"] != record["client_id"] or existing["subject"] != record["subject"]):
                    raise _FileStorageError(diagnostic="unreadable_record")
                for name in self._temporary_names(fd, pid):
                    _checked_unlink(fd, name)
                _atomic_write(Path(f"{pid}.json"), dict(record, host_id=self._host_id,
                                                      profile_id=pid, storage="file"), directory=fd)
        except _FileStorageError as exc:
            if exc.diagnostic == "unsafe_path":
                raise
            raise _FileStorageError(diagnostic="persistence_failed") from None

    def delete(self, pid: str, *, registration: dict, deadline: float | None = None) -> None:
        # Caller holds the registration lock and has checked the committed generation.
        name = f"{pid}.json"
        with self._directory() as fd:
            if fd is None:
                with _private_directory(self._root) as parent:
                    os.fsync(parent)
                return
            record = self._read_owned(fd, pid, deadline)
            generation = registration["generation"]
            # Replacement can reach disk before the matching metadata commit.
            successor = max(generation, registration["invalidated_through"]) + 1
            if record is not None and (record["client_id"] != registration.get("client_id")
                    or (generation > 0 and record["subject"] != registration.get("subject"))
                    or record["generation"] not in (generation, generation + 1, successor)):
                raise _FileStorageError(diagnostic="unreadable_record")
            for residue in self._temporary_names(fd, pid):
                _checked_unlink(fd, residue, deadline)
            _checked_unlink(fd, name, deadline)
            os.fsync(fd)
            if name in os.listdir(fd) or self._temporary_names(fd, pid):
                raise _FileStorageError(diagnostic="persistence_failed")

    def clear(self) -> None:
        pass


def _state_path(app_name: str, state_dir: str | os.PathLike) -> Path:
    if not isinstance(app_name, str) or not 1 <= len(app_name) <= 64 or not app_name.isprintable() \
            or app_name != app_name.strip():
        raise ConfigError("app_name must be a printable, trimmed str of 1-64 characters")
    try:
        path = Path(os.fspath(state_dir))
    except TypeError:
        raise ConfigError("state_dir must be a path") from None
    if not path.is_absolute() or ".." in path.parts:
        raise ConfigError("state_dir must be an absolute path to the application's private config directory")
    return path


_PREFERENCE = Path("connection.json")


def _read_reference(fd: int) -> ConnectionRef | None:
    try:
        doc = _read_json_file(_PREFERENCE, directory=fd)
    except FileNotFoundError:
        return None
    except (ConfigError, OSError, ValueError):
        raise _auth_error("The saved connection is unreadable.", "connection_unavailable") from None
    if (not isinstance(doc, dict) or doc.keys() != {
            "schema", "kind", "storage", "profile_id", "generation", "model"}
            or type(doc["schema"]) is not int or doc["schema"] != 1 or doc["kind"] != "chatgpt_plan"
            or doc["storage"] not in tuple(option.id for option in storage_options() if option.persistent)
            or not isinstance(doc["profile_id"], str) or not _PROFILE_ID.fullmatch(doc["profile_id"])
            or type(doc["generation"]) is not int or doc["generation"] <= 0
            or not isinstance(doc["model"], str) or not doc["model"].strip()):
        raise _auth_error("The saved connection is invalid.", "connection_unavailable")
    return ConnectionRef(doc["storage"], doc["profile_id"], doc["generation"], doc["model"])


def _validate_manifest(doc: Any, app_name: str) -> str:
    if not isinstance(doc, dict) or type(doc.get("schema")) is not int or doc["schema"] != _SCHEMA:
        raise ConfigError("unknown modelSpell ChatGPT state schema; refusing to change it")
    if doc.get("app_name") != app_name:
        raise ConfigError("state_dir belongs to application with a different name")
    host = doc.get("host_id")
    if not isinstance(host, str) or not re.fullmatch(r"urn:uuid:[0-9a-f-]{36}", host):
        raise ConfigError("state_dir has an invalid host identifier")
    return host


def _check_preference_owner(path: Path, app_name: str) -> None:
    with _private_directory(path / "modelspell-chatgpt") as root:
        manifest = _read_json_file(Path("manifest.json"), directory=root)
    _validate_manifest(manifest, app_name)


def connection_info(app_name: str, *, state_dir: str | os.PathLike) -> ConnectionInfo:
    """Read preference and first-use information without opening a credential store."""
    path = _state_path(app_name, state_dir)
    try:
        with _private_directory(path) as fd:
            saved = _read_reference(fd)
            established = "modelspell-chatgpt" in os.listdir(fd)
            if established or saved is not None:
                try:
                    _check_preference_owner(path, app_name)
                except (ValueError, OSError):
                    raise _auth_error("Profile state is unavailable.", "connection_unavailable") from None
            return ConnectionInfo(not established and saved is None, saved)
    except FileNotFoundError:
        return ConnectionInfo(True, None)
    except OSError:
        raise ConfigError("Cannot open the private state directory") from None


@contextmanager
def _file_lock(path: Path, deadline: float, cancel: CancelHandle | None = None,
               *, private: bool, bound_open: bool = False) -> Iterator[int]:
    import fcntl

    def open_lock():
        # The file object also closes the descriptor if open returns after the caller's deadline.
        flags = os.O_RDWR | os.O_CREAT | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
        if not private:
            return open(path, "rb", buffering=0, opener=lambda name, _: os.open(name, flags, 0o600))
        with _private_directory(path.parent) as fd:
            lock = os.open(path.name, flags, 0o600, dir_fd=fd)
            info = os.fstat(lock)
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid() or info.st_nlink != 1):
                os.close(lock)
                raise ConfigError("Unsafe registration lock")
            return os.fdopen(lock, "rb", buffering=0)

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

def _read_registration(root: Path, pid: str, *, private: bool) -> dict:
    if not isinstance(pid, str) or not _PROFILE_ID.fullmatch(pid):
        raise ConfigError("invalid profile identifier")
    path = root / "registrations" / f"{pid}.json"
    try:
        if private:
            with _private_directory(path.parent) as fd:
                meta = _read_json_file(Path(path.name), directory=fd)
        else:
            meta = _read_json_file(path)
    except FileNotFoundError:
        raise _auth_error("unknown ChatGPT registration", "unknown_profile") from None
    except (ConfigError, OSError, ValueError):
        raise _auth_error("unreadable ChatGPT registration record", "unusable_record") from None
    if (not isinstance(meta, dict) or type(meta.get("schema")) is not int or meta["schema"] != _SCHEMA
            or meta.get("profile_id") != pid or meta.get("storage") not in ("file", "secure", "session")
            or type(meta.get("generation")) is not int or meta["generation"] < 0
            or type(meta.get("invalidated_through")) is not int or meta["invalidated_through"] < 0
            or ("created_at" in meta and not _positive_time(meta["created_at"]))
            or not isinstance(meta.get("label"), str)):
        raise _auth_error("invalid ChatGPT registration record", "unusable_record")
    return meta

def _registration_ids(names: list[str]) -> Iterator[str]:
    for name in sorted(names):
        pid = name.removesuffix(".json")
        if pid != name and _PROFILE_ID.fullmatch(pid):
            yield pid


def resolve_storage(app_name: str, *, state_dir: str | os.PathLike, storage: str | None = None,
                    profile_id: str | None = None) -> str:
    """Select a store using app-owned metadata, without opening a credential backend."""
    path = _state_path(app_name, state_dir)
    if storage is not None and storage not in tuple(option.id for option in storage_options()):
        raise ConfigError("storage must be 'file', 'secure' or 'session'")
    root = path / "modelspell-chatgpt"
    try:
        if profile_id is not None:
            if not isinstance(profile_id, str) or not _PROFILE_ID.fullmatch(profile_id):
                raise ConfigError("invalid profile identifier")
            with _private_directory(path) as fd:
                if "modelspell-chatgpt" not in os.listdir(fd):
                    raise _state_error("unknown_profile")
            _check_preference_owner(path, app_name)
            with _file_lock(root / "locks" / f"{profile_id}.lock", time.monotonic() + _LOCK_WAIT,
                            private=True):
                mode = _read_registration(root, profile_id, private=True)["storage"]
            if storage is not None and storage != mode:
                raise _state_error("unknown_profile")
            return mode
        if storage is not None:
            # An explicit choice is independent of preferences and unrelated registrations.
            try:
                with _private_directory(path) as fd:
                    established = "modelspell-chatgpt" in os.listdir(fd)
            except FileNotFoundError:
                return storage
            if established:
                _check_preference_owner(path, app_name)
            return storage
        if connection_info(app_name, state_dir=path).first_use:
            return next(option.id for option in storage_options() if option.recommended)
        with _private_directory(root / "registrations") as fd:
            modes = {_read_registration(root, pid, private=True)["storage"]
                     for pid in _registration_ids(os.listdir(fd))}
    except FileNotFoundError:
        if profile_id is not None and not path.exists():
            raise _state_error("unknown_profile") from None
        raise _state_error("unusable_record") from None
    except (OSError, ValueError):
        raise _state_error("unusable_record") from None
    except _LockTimeout:
        raise _state_error("session_busy") from None
    if modes == {"file"} or modes == {"secure"}:
        return modes.pop()
    raise _state_error("storage_choice_required")


@contextmanager
def _preference_lock(path: Path) -> Iterator[int]:
    import fcntl

    with _private_directory(path) as directory:
        fd = os.open(".connection.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                     0o600, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid() or info.st_nlink != 1):
                raise ConfigError("Unsafe connection lock")
            deadline = time.monotonic() + _LOCK_WAIT
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    _wait_step(deadline, None)
            yield directory
        finally:
            os.close(fd)


def clear_connection(app_name: str, *, state_dir: str | os.PathLike,
                     match: ConnectionRef | None = None) -> bool:
    """Remove this application's preference without touching credentials."""
    path = _state_path(app_name, state_dir)
    if match is not None and not isinstance(match, ConnectionRef):
        raise ConfigError("match must be a ConnectionRef")
    try:
        with _private_directory(path) as fd:
            if _PREFERENCE.name not in os.listdir(fd):
                # A manager that has not yet created the app state cannot own a preference.
                if "modelspell-chatgpt" not in os.listdir(fd):
                    return True
        _check_preference_owner(path, app_name)
        with _preference_lock(path) as fd:
            if match is not None and _read_reference(fd) != match:
                return True
            _checked_unlink(fd, _PREFERENCE.name)
            os.fsync(fd)
            return _PREFERENCE.name not in os.listdir(fd)
    except FileNotFoundError:
        return not path.exists()
    except (ConfigError, ChatGPTAuthError, OSError, ValueError, _LockTimeout):
        return False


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
              had_persistent_record: bool = False, selection_since: int | None = None,
              was_fenced: bool = False, stranded_successor: bytes | None = None) -> "SignInAttempt":
        _, WebApplicationClient = _deps()
        self = object.__new__(cls)
        self._manager, self._profile_id, self._label, self._client_id = manager, profile_id, label, client_id
        self._new = profile_id is None
        self._baseline = baseline
        self._had_persistent_record = had_persistent_record
        self._stranded_successor = stranded_successor
        self._selection_since = selection_since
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
    Fresh state defaults to owner-only plaintext files. Secure mode uses Linux Secret Service.
    Session mode keeps credentials in memory until close. Each caller owns its account manager.
    """

    def __init__(self, app_name: str, *, state_dir: str | os.PathLike, storage: str | None = None) -> None:
        path = _state_path(app_name, state_dir)
        if storage is None:
            storage = resolve_storage(app_name, state_dir=path)
        if storage not in tuple(option.id for option in storage_options()):
            raise ConfigError("storage must be 'file', 'secure' or 'session'")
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
        self._root = path / "modelspell-chatgpt"
        try:
            if storage == "file":
                for directory in (path, self._root, self._root / "registrations", self._root / "locks"):
                    try:
                        with _private_directory(directory, create=True):
                            pass
                    except (ConfigError, OSError):
                        raise _storage_error(_FileStorageError(diagnostic="unsafe_path")) from None
            else:
                os.makedirs(path, mode=0o700, exist_ok=True)
                _private_dir(self._root)
                _private_dir(self._root / "registrations")
                _private_dir(self._root / "locks")
            self._host_id = self._manifest()
        except OSError as exc:
            if storage == "file":
                raise _storage_error(_FileStorageError(diagnostic="storage_unavailable")) from None
            raise ConfigError(f"cannot use state_dir: {exc.strerror or exc}") from None
        if storage == "file":
            self._store: Any = _FileStore(self._root, self._host_id)
            try:
                self._store.check()
            except _StorageError as exc:
                raise _storage_error(exc) from None
        elif storage == "secure":
            try:
                backend = _secure_backend()
            except _StorageError as exc:
                raise _storage_error(exc) from None
            self._store = _SecureStore(backend, f"modelspell-chatgpt:{app_name}:{self._host_id}")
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
        with _file_lock(self._root / "locks" / "manifest.lock", time.monotonic() + _LOCK_WAIT,
                        private=self._storage == "file"):
            if self._storage == "file":
                with _private_directory(self._root) as fd:
                    return self._read_or_create_manifest(Path("manifest.json"), directory=fd)
            return self._read_or_create_manifest(self._root / "manifest.json")

    def _read_or_create_manifest(self, path: Path, *, directory: int | None = None) -> str:
        try:
            doc = _read_json_file(path, directory=directory)
        except FileNotFoundError:
            host = f"urn:uuid:{uuid.uuid4()}"
            _atomic_write(path, {"schema": _SCHEMA, "app_name": self._app_name, "host_id": host},
                          directory=directory)
            return host
        return _validate_manifest(doc, self._app_name)

    def _meta_path(self, pid: str) -> Path:
        if not _PROFILE_ID.fullmatch(pid):
            raise ConfigError("invalid profile identifier")
        return self._root / "registrations" / f"{pid}.json"

    def _load_meta(self, pid: str, *, any_storage: bool = False) -> dict:
        meta = _read_registration(self._root, pid, private=self._storage == "file")
        if not any_storage and meta["storage"] != self._storage:
            raise _state_error("unknown_profile")
        return meta

    def _write_meta(self, meta: dict, *, deadline: float | None = None) -> None:
        path = self._meta_path(meta["profile_id"])
        if self._storage == "file":
            with _private_directory(path.parent) as fd:
                _private_entry(fd, path.name)
                _atomic_write(Path(path.name), meta, deadline=deadline, directory=fd)
        else:
            _atomic_write(path, meta, deadline=deadline)

    @staticmethod
    def _metadata_io(until: float, lock_fd: int, operation, *args):
        """Bound the wait for I/O while keeping the same flock until it exits."""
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
    def _locked(self, pid: str, deadline: float, cancel: CancelHandle | None = None,
                *, bound_open: bool = False) -> Iterator[int]:
        with self._thread_locked(pid, deadline, cancel):
            with _file_lock(self._root / "locks" / f"{pid}.lock", deadline, cancel,
                            private=self._storage == "file", bound_open=bound_open) as fd:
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
        directory = self._root / "registrations"
        # A failed scan must never count as an empty set authorizing a new login.
        try:
            if self._storage == "file":
                with _private_directory(directory) as fd:
                    names = os.listdir(fd)
            else:
                names = os.listdir(directory)
        except (ConfigError, OSError):
            raise _auth_error("cannot list ChatGPT registrations", "unusable_record") from None
        for pid in _registration_ids(names):
            meta = self._load_meta(pid, any_storage=True)
            if meta.get("storage") == self._storage:
                metas.append(meta)
        metas.sort(key=lambda m: (m.get("created_at", 0), m["profile_id"]))
        return tuple(self._handle(m) for m in metas)

    def resolve_profile(self, profile_id: str) -> ChatGPTProfile:
        """Resolve one registration independently of enumeration."""
        self._check_open()
        if not isinstance(profile_id, str) or not _PROFILE_ID.fullmatch(profile_id):
            raise ConfigError("invalid profile identifier")
        try:
            with self._locked(profile_id, time.monotonic() + _LOCK_WAIT):
                meta = self._load_meta(profile_id)
                return self._handle(meta)
        except _LockTimeout:
            raise _state_error("session_busy") from None

    def save_connection(self, profile: ChatGPTProfile, model: str) -> ChatGPTConnection:
        """Validate a local connection and remember it if its storage is persistent."""
        if not isinstance(model, str) or not model.strip():
            raise ConfigError("Choose a ChatGPT model before saving.")
        status = self.status(profile)
        if not status.plan_access_granted:
            raise _state_error(status.credential_state)
        path = self._root.parent
        reference = ConnectionRef(self._storage, profile.id, profile._generation, model.strip())
        if not self._store.persistent:
            updated = clear_connection(self._app_name, state_dir=path)
        else:
            try:
                _check_preference_owner(path, self._app_name)
                with _preference_lock(path) as fd:
                    _private_entry(fd, _PREFERENCE.name)
                    _atomic_write(_PREFERENCE, {"schema": 1, "kind": "chatgpt_plan",
                                  "storage": reference.storage, "profile_id": reference.profile_id,
                                  "generation": reference.generation, "model": reference.model}, directory=fd)
                updated = True
            except (ConfigError, OSError, ValueError, _LockTimeout):
                updated = False
        try:
            status = self.status(profile)
            if not status.plan_access_granted:
                raise _state_error(status.credential_state)
        except (ModelSpellError, OSError):
            # A sign-out may have won while the preference lock was held.
            if self._store.persistent:
                clear_connection(self._app_name, state_dir=path, match=reference)
            raise
        return ChatGPTConnection(profile, reference, updated)

    def restore_connection(self, expected: ConnectionRef) -> ChatGPTConnection | None:
        """Resolve the exact remembered connection locally, including verified reauthorization."""
        self._check_open()
        if not isinstance(expected, ConnectionRef):
            raise ConfigError("expected must be a ConnectionRef")
        saved = connection_info(self._app_name, state_dir=self._root.parent).saved
        if saved is None:
            return None
        if saved != expected or saved.storage != self._storage:
            raise _state_error("connection_changed")
        pid = saved.profile_id
        profile = self.resolve_profile(pid)
        try:
            with self._locked(pid, time.monotonic() + _LOCK_WAIT):
                meta = self._load_meta(pid)
                status = self._status_locked(profile, meta)
                if not status.plan_access_granted:
                    raise _state_error(status.credential_state)
                record = self._read_record(pid)
                if (_state(meta, record, profile._generation, time.time()) not in ("ready", "renewal_needed")
                        or not meta["invalidated_through"] < saved.generation <= profile._generation
                        or saved.generation < _selection_since(record)):
                    raise _state_error("connection_changed")
                return ChatGPTConnection(profile, saved, True)
        except _LockTimeout:
            raise _state_error("session_busy") from None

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
                    if not isinstance(meta.get("client_id"), str):
                        raise _auth_error("registration has no issued client; sign in as a new registration",
                                          "unusable_record")
                    generation = meta["generation"]
                    with self._lock:
                        fenced = (profile._id, generation) in self._fenced
                    record = None
                    if generation > meta["invalidated_through"] and (self._store.persistent or not fenced):
                        record = self._read_record(profile._id)
            except _LockTimeout:
                raise _auth_error("the registration is busy in another process", "session_busy") from None
            hint = None
            selection_since = None
            if (not fenced and record is not None and _valid_credential_record(record)
                    and record["generation"] == generation
                    and record.get("subject") == meta.get("subject") and record.get("client_id") == meta["client_id"]
                    and isinstance(record.get("id_token"), str)):
                hint = record["id_token"]
                selection_since = _selection_since(record)
            stranded_successor = None
            if self._store.persistent and record is not None:
                stranded_successor = _stranded_successor_digest(meta, record)
            attempt = SignInAttempt._make(self, profile._id, meta["label"], meta["client_id"], reconsent, hint,
                                          baseline=(generation, meta["invalidated_through"]), was_fenced=fenced,
                                          had_persistent_record=self._store.persistent and record is not None,
                                          selection_since=selection_since, stranded_successor=stranded_successor)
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
            except _StorageError as exc:
                state = _storage_error(exc).reason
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
        session_only = not self._store.persistent
        if session_only:
            # A volatile rotation can hold the profile flock while waiting on the network.
            # Metadata is replaced atomically and session cleanup mutates only this manager.
            try:
                _call_until(deadline, lambda: self._load_meta(pid))
            except (ChatGPTAuthError, OSError, TimeoutError):
                return SignOutResult(False, False, False, "local_cleanup_incomplete")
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
                if not replaced and (generation > 0 or self._storage == "file"):
                    try:
                        meta = dict(meta, invalidated_through=max(meta["invalidated_through"], generation, 1),
                                    pending_cleanup=True)
                        self._metadata_io(deadline, lock_fd, lambda: self._write_meta(meta, deadline=deadline))
                        invalidated = True
                    except TimeoutError:
                        raise
                    except OSError:
                        pass
                try:
                    record = self._metadata_io(deadline, lock_fd,
                                               lambda: self._store.get(pid, deadline=deadline))
                except _StorageError:
                    record = None
                had_record = (not replaced and record is not None and type(record.get("generation")) is int
                              and record["generation"] == generation
                              and record.get("client_id") == client_id
                              and record.get("subject") == meta.get("subject"))
                token_ref = (record.get("refresh_token")
                             if had_record and _valid_credential_record(record)
                             and not record["renewal_in_progress"] else None)
                deleted = self._metadata_io(deadline, lock_fd,
                                            lambda: self._delete_generation(meta, generation, deadline=deadline))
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

    def _delete_generation(self, meta: dict, generation: int, *, deadline: float | None = None) -> bool:
        """Delete the secret record unless it belongs to a newer generation; True when verified absent."""
        pid = meta["profile_id"]
        try:
            if meta["generation"] > generation:
                return True  # a newer committed registration owns the record and residue
            if self._storage == "file":
                self._store.delete(pid, registration=meta, deadline=deadline)
                return True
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
        if not isinstance(token, str) or not token or not isinstance(client_id, str):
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
            try:
                with self._locked(pid, deadline, cancel=cancel):
                    meta = self._load_meta(pid)
                    if meta.get("client_id") != client_id:
                        raise _auth_error("callback client differs from the selected registration", "invalid_callback")
            except _LockTimeout:
                raise _state_error("session_busy") from None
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
                if meta.get("client_id") != client_id:
                    raise _auth_error("callback client differs from the selected registration", "invalid_callback")
                previous = (pid, meta["generation"])
                with self._lock:
                    self._check_open()
                    incomplete = previous in self._incomplete
                    fenced = previous in self._fenced
                if (meta["generation"], meta["invalidated_through"]) != attempt._baseline or (
                    fenced and not attempt._was_fenced
                ):
                    raise _auth_error("the registration changed during sign-in", "sign_in_finished")
                current_record = None
                if attempt._had_persistent_record:
                    current_record = self._read_record(pid)
                    # A corrupt item still fences this attempt if another manager removes it.
                    if current_record is None:
                        raise _auth_error("credentials were removed during sign-in", "sign_in_finished")
                    observed = current_record.get("generation")
                    if attempt._stranded_successor is not None:
                        changed = _stranded_successor_digest(meta, current_record) != attempt._stranded_successor
                    else:
                        changed = ((attempt._selection_since is not None or (type(observed) is int and observed > 0))
                                   and observed != meta["generation"])
                    if changed:
                        raise _auth_error("credentials changed during sign-in", "sign_in_finished")
                if meta.get("subject") not in (None, claims["sub"]):
                    raise _auth_error("the signed-in account differs from the selected registration",
                                      "identity_mismatch")
                if incomplete or meta.get("pending_cleanup"):
                    try:
                        _access_expiry(tokens, receipt)
                    except ValueError:
                        raise _auth_error("access token expired before sign-in completed",
                                          "token_response_invalid") from None
                    if not self._delete_generation(meta, meta["generation"]):
                        raise _auth_error("an earlier sign-out left credentials behind; retry sign_out() for this "
                                          "registration first", "incomplete_sign_out")
                generation = max(int(meta.get("generation") or 0), int(meta.get("invalidated_through") or 0)) + 1
                since = generation
                if (current_record and attempt._selection_since is not None
                        and not fenced and not incomplete and not meta.get("pending_cleanup")
                        and meta["generation"] > meta["invalidated_through"]
                        and _valid_credential_record(current_record)
                        and current_record.get("subject") == meta.get("subject") == claims["sub"]
                        and current_record.get("client_id") == meta.get("client_id") == client_id):
                    since = max(attempt._selection_since, _selection_since(current_record))
                record = {"schema": _SCHEMA, "generation": generation, "version": 1, "subject": claims["sub"],
                          "client_id": client_id, "access_token": tokens.access_token,
                          "refresh_token": tokens.refresh_token, "id_token": tokens.id_token,
                          "scope": list(tokens.scope or ()),
                          "earliest_refresh_at": tokens.earliest_refresh_at, "renewal_in_progress": False,
                          "unusable": False, "selection_since": since}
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
                        if not self._store.persistent:
                            self._store.put(pid, record)
                    if self._store.persistent:
                        self._store.put(pid, record)
                except _StorageError as exc:
                    raise _storage_error(exc) from None
                updated = dict(meta, subject=claims["sub"], email=email, name=name, generation=generation,
                               pending_cleanup=False, client_id=client_id)
                try:
                    self._write_meta(updated)
                except OSError:
                    if self._storage == "file":
                        self._delete_generation(meta, meta["generation"])
                    else:
                        try:
                            self._store.delete(pid)
                        except _StorageError:
                            pass
                    raise _auth_error("could not save the registration state", "state_write_failed") from None
                meta = updated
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
            if not self._store.persistent:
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
        successor = dict(record, version=record["version"] + 1, access_token=tokens.access_token,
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
        with self._lock:
            quarantined = self._quarantine.get(pid)
            if quarantined is not None and quarantined[0] == profile._generation:
                self._quarantine.pop(pid)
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


def _selection_since(record: dict) -> int:
    generation = record.get("generation")
    since = record.get("selection_since", generation)
    return since if type(generation) is int and type(since) is int and 1 <= since <= generation else 0


def _valid_credential_record(record: dict) -> bool:
    """Validate stored credential fields shared by file, secure and session storage."""
    earliest = record.get("earliest_refresh_at")
    scope = record.get("scope")
    refresh = record.get("refresh_token")
    access = record.get("access_token")
    # Terminal renewal failure clears both tokens but leaves a record for recovery.
    terminal = record.get("unusable") is True and access is None and refresh is None
    return (type(record.get("schema")) is int and record["schema"] == _SCHEMA
            and type(record.get("version")) is int and record["version"] >= 1
            and bool(_selection_since(record))
            and isinstance(record.get("client_id"), str) and bool(record["client_id"])
            and isinstance(record.get("subject"), str) and bool(record["subject"])
            and type(record.get("unusable")) is bool and type(record.get("renewal_in_progress")) is bool
            and _positive_time(record.get("expires_at"))
            and (earliest is None or _positive_time(earliest))
            and (terminal or isinstance(access, str) and bool(access))
            and isinstance(record.get("id_token"), str) and bool(record["id_token"])
            and (refresh is None or isinstance(refresh, str) and bool(refresh))
            and isinstance(scope, list) and all(isinstance(value, str) for value in scope))


def _stranded_successor_digest(meta: dict, record: dict) -> bytes | None:
    """Identify an owned uncommitted successor without retaining its credentials in the attempt."""
    if (record.get("generation") == meta["generation"] + 1
            and record.get("subject") == meta.get("subject") and record.get("client_id") == meta.get("client_id")
            and _valid_credential_record(record)):
        try:
            return hashlib.sha256(json.dumps(record, sort_keys=True).encode()).digest()
        except RecursionError:
            return None
    return None


def _state(meta: dict, record: dict | None, generation: int, now: float) -> str:
    """The credential state of one profile generation from committed metadata and its secret record."""
    invalidated = int(meta.get("invalidated_through") or 0)
    if meta.get("pending_cleanup") and invalidated >= generation >= 0:
        return "incomplete_sign_out"
    if generation <= 0 or generation != meta.get("generation") or generation <= invalidated:
        return "signed_out"
    if record is None:
        return "signed_out"
    if (not _valid_credential_record(record) or record["subject"] != meta.get("subject")
            or record["client_id"] != meta.get("client_id")):
        return "reauthorization_required"  # fail closed; the record is left unchanged
    if record.get("generation") != generation:
        return "signed_out"
    if record["unusable"]:
        return "reauthorization_required"
    if record.get("renewal_in_progress"):
        return "renewal_uncertain"
    expires = record["expires_at"]
    earliest = record.get("earliest_refresh_at")
    if PLAN_SCOPE not in record["scope"]:
        return "identity_only" if now < expires else "reauthorization_required"
    can_renew = (bool(record.get("refresh_token"))
                 and (earliest is None or now >= earliest))
    if can_renew and now >= expires - _REFRESH_MARGIN:
        return "renewal_needed"
    return "ready" if now < expires else "reauthorization_required"


_STATE_ERRORS = {
    "storage_choice_required": "Choose storage explicitly with storage='file', 'secure' or 'session'.",
    "connection_changed": "The saved ChatGPT connection changed. Reload or save a new selection.",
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


_GUIDANCE_MESSAGES = {
    "storage_choice_required": _STATE_ERRORS["storage_choice_required"],
    "secure_storage_unavailable": (
        "Secure storage is unavailable. Install modelSpell[chatgpt], start and unlock Linux Secret Service, "
        "or choose Use this session to keep credentials in memory."
    ),
    "dependencies_missing": "Install modelSpell[chatgpt] to enable ChatGPT sign-in.",
    "configuration": "Check the private ChatGPT state directory and the local platform setup.",
    "unknown_profile": "Choose a listed ChatGPT account.",
    "plan_permission_missing": "Grant ChatGPT plan access to this account.",
    "signed_out": "Sign in to this ChatGPT account.",
    "reauthorization_required": "Sign in again to this ChatGPT account.",
    "renewal_uncertain": "The last renewal had an uncertain result. Sign in again.",
    "renewal_persist_failed": "The renewed session could not be saved. Check storage and sign in again.",
    "renewal_temporarily_unavailable": "ChatGPT session renewal is temporarily unavailable.",
    "session_busy": "This ChatGPT account is busy. Wait for the current action to finish.",
    "identity_mismatch": "The signed-in account differs from the selected account.",
    "identity_invalid": "ChatGPT sign-in identity could not be verified.",
    "incomplete_sign_out": "Retry sign-out to finish local cleanup.",
    "consent_denied": "ChatGPT sign-in was declined or refused.",
    "sign_in_expired": "ChatGPT sign-in expired. Start again.",
    "sign_in_cancelled": "ChatGPT sign-in was cancelled.",
    "sign_in_finished": "This ChatGPT sign-in is no longer active.",
    "unusable_record": "This registration cannot be reused. Check the app's ChatGPT state.",
    "not_eligible": "This account or workspace is ineligible for ChatGPT plan usage.",
    "unsupported_capability": "ChatGPT refused this model or request capability.",
    "route_not_supported": "ChatGPT refused this request on the plan route.",
    "invalid_user": "ChatGPT refused this account. Check the selected account and sign-in status.",
    "authorization_context": "ChatGPT refused the authorization context. Check the plan grant.",
    "unauthorized": "The ChatGPT authorization was refused. Check the account and sign-in status.",
    "auth_http_error": "The ChatGPT authorization service refused the request.",
    "policy_restricted": "ChatGPT refused this request under its usage policy.",
    "rate_limited": "ChatGPT is rate limiting requests. Try again later.",
    "model_unavailable": "This ChatGPT model is unavailable. Choose a listed model.",
    "temporarily_unavailable": "ChatGPT is temporarily unavailable. Try again later.",
    "usage_limit": "The ChatGPT subscription usage limit was reached.",
    "incomplete": "ChatGPT did not finish the response.",
    "interrupted": "The ChatGPT response was interrupted.",
    "unsupported_setting": "Remove the unsupported ChatGPT generation setting.",
    "chatgpt_error": "The ChatGPT operation failed. Check the account or try again.",
}


_IDENTITY_DIAGNOSTICS = {
    "signing_keys_unavailable": "Check connectivity to the sign-in service.",
    "signing_key_or_signature_rejected": "Report the signing check to the maintainer.",
    "issuer_mismatch": "Report the issuer check to the maintainer.",
    "audience_mismatch": "Report whether this was a new or returning registration.",
    "authorized_party_mismatch": "Report the authorized-party check to the maintainer.",
    "nonce_invalid": "Start a fresh sign-in on this registration.",
    "token_expired": "Compare UTC clocks before retrying.",
    "token_not_yet_valid": "The token appears early relative to Linux. The cause is uncertain. "
    "Check time synchronization and compare Windows and Linux UTC if using WSL2.",
    "token_invalid": "Report the validation failure to the maintainer.",
}
_STORAGE_DIAGNOSTICS = {
    "storage_dependencies_missing": "Install modelSpell[chatgpt] in the active environment.",
    "session_bus_unavailable": "Check the Linux user session and D-Bus.",
    "secret_service_unavailable": "Check that Linux Secret Service is running.",
    "collection_locked": "Unlock your Linux Secret Service collection.",
    "storage_unavailable": "Check Linux Secret Service access.",
}
_DIAGNOSTICS = {"identity_invalid": _IDENTITY_DIAGNOSTICS, "secure_storage_unavailable": _STORAGE_DIAGNOSTICS}
_GUIDANCE_MESSAGES.update({
    "discovery_invalid": "The sign-in service metadata failed validation.",
    "transport_unavailable": "The sign-in service could not be reached. Check connectivity and retry.",
    "token_exchange_failed": "The sign-in exchange failed. Start a fresh attempt.",
    "invalid_grant": "The sign-in exchange was refused. Start a fresh attempt.",
    "token_response_invalid": "The sign-in service returned an unusable response.",
    "invalid_callback": "The local sign-in response was invalid.",
    "sign_in_timeout": "Sign-in timed out. Start again.",
})


_GUIDANCE_MESSAGES.update({
    "identity_only": "Signed in. Grant ChatGPT plan access to load models.",
    "ready": "ChatGPT plan access is ready.",
    "renewal_needed": "ChatGPT authorization will renew when needed.",
    "file_storage_unavailable": "Private credential files are unavailable. Check ownership and permissions.",
    "connection_unavailable": "The saved connection could not be read.",
    "connection_changed": "The saved connection changed. Reload or save a new selection.",
    "account_changed": "The ChatGPT connection changed. Reload the account.",
    "model_required": "Choose and save a ChatGPT account and model.",
    "state_directory": "Check the private ChatGPT state directory.",
    "state_write_failed": "The registration could not be saved.",
})
_DIAGNOSTICS["file_storage_unavailable"] = {
    "unsafe_path": "Choose a private, owner-only local directory.",
    "unreadable_record": "The credential record could not be read.",
    "storage_unavailable": "Check local storage access.",
    "persistence_failed": "The credential write could not be confirmed.",
}
_STORAGE_FAILURES = frozenset({"secure_storage_unavailable", "file_storage_unavailable"})


def account_guidance(*, status: ChatGPTStatus | None = None, profile_count: int | None = None,
                     model_selected: bool = False, active: bool = False,
                     error: Exception | None = None) -> AccountGuidance:
    """Return display guidance from local observations and allowlisted failure categories."""
    actions = ["choose_storage"]
    state = status.credential_state if status else None
    reason = state
    diagnostic = None
    if error is not None:
        candidate = getattr(error, "reason", None)
        if isinstance(candidate, str) and candidate in _GUIDANCE_MESSAGES:
            reason = candidate
        elif isinstance(error, (ConnectError, RequestTimeout)):
            reason = "transport_unavailable"
        elif isinstance(error, UnsupportedSetting):
            reason = "unsupported_setting"
        elif isinstance(error, ConfigError):
            reason = "dependencies_missing" if str(error).startswith(_INSTALL) else "configuration"
        else:
            reason = "chatgpt_error"
        diagnostic = getattr(error, "diagnostic", None)
        if not isinstance(diagnostic, str) or diagnostic not in _DIAGNOSTICS.get(reason, {}):
            diagnostic = None
    if reason in _STORAGE_FAILURES:
        actions.append("retry_storage")
    elif error is not None or status is None and profile_count is None:
        actions.append("retry_status")
    if profile_count and error is None:
        actions.append("select_profile")
    if error is None:
        if status is None and profile_count == 0:
            actions.append("sign_in")
        elif state in ("signed_out", "reauthorization_required", "renewal_uncertain"):
            actions.append("reauthorize")
        elif state == "identity_only":
            actions.append("grant_access")
        if status and status.plan_access_granted and state in ("ready", "renewal_needed"):
            actions.append("list_models")
            if model_selected:
                actions.append("save")
            if active:
                actions.append("send")
        if status:
            actions.append("retry_cleanup" if state == "incomplete_sign_out" else "sign_out")
    if error is not None and reason == "model_unavailable" and active:
        actions.append("clear_selection")
    message = _GUIDANCE_MESSAGES.get(reason, "Choose a ChatGPT account." if profile_count else
                                     "Sign in to use ChatGPT subscription.")
    if diagnostic:
        message += " " + _DIAGNOSTICS[reason][diagnostic]
    if status and state == "incomplete_sign_out" and status.sign_out_restart_safe is False:
        message += " Restart safety is unconfirmed. Revoke access in ChatGPT usage settings and retry sign-out."
    return AccountGuidance(tuple(actions), reason, diagnostic, message)
