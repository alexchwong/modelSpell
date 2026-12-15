"""ChatGPT plan route: profile handle, errors and fixed destinations (0.4.2 spec v1.1 §4, §5.1).

Standard library only, so the base package can validate a `chatgpt_plan` Endpoint without the
optional `chatgpt` extra. The account manager that issues profiles lives in `modelspell.chatgpt`.
Nothing here touches files, keyrings, browsers or the network at import.
"""
from __future__ import annotations

from typing import Any

from .errors import AuthError, BackendError

API_BASE = "https://api.openai.com/v1"
ISSUER = "https://auth.openai.com"
RESPONSES_URL = f"{API_BASE}/responses"
MODELS_URL = f"{API_BASE}/models"
USAGE_SETTINGS_URL = "https://chatgpt.com/settings/usage"

_SEAL = object()  # only ChatGPTAccounts creates a dispatchable profile


def _resolve_url(url: str) -> str:
    """Private test seam: the URL actually opened for a fixed destination. Identity in production."""
    return url


class ChatGPTProfile:
    """An opaque, immutable handle to one ChatGPT registration and session generation.

    Created only by `modelspell.chatgpt.ChatGPTAccounts`. `id` is a stable local identifier that a
    caller may keep in its private settings and match against `list_profiles()` after a restart; it is
    neither a credential nor proof of authorization. The handle holds no token and cannot be pickled.
    """

    __slots__ = ("_id", "_label", "_manager", "_generation", "_binding", "_seal")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        raise TypeError("ChatGPTProfile is created only by ChatGPTAccounts")

    @classmethod
    def _make(cls, manager: Any, profile_id: str, label: str, generation: int, binding: str) -> "ChatGPTProfile":
        self = object.__new__(cls)
        for name, value in (("_id", profile_id), ("_label", label), ("_manager", manager),
                            ("_generation", generation), ("_binding", binding), ("_seal", _SEAL)):
            object.__setattr__(self, name, value)
        return self

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError("ChatGPTProfile is read-only")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("ChatGPTProfile is read-only")

    @property
    def id(self) -> str:
        return self._id

    @property
    def label(self) -> str:
        return self._label

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ChatGPTProfile):
            return NotImplemented
        return (self._manager is other._manager and self._id == other._id
                and self._generation == other._generation)

    def __hash__(self) -> int:
        return hash((id(self._manager), self._id, self._generation))

    def __copy__(self) -> "ChatGPTProfile":
        return self

    def __deepcopy__(self, memo) -> "ChatGPTProfile":
        return self

    def __reduce_ex__(self, protocol):
        raise TypeError("ChatGPTProfile cannot be pickled; keep its id and match it with list_profiles()")

    def __repr__(self) -> str:
        return f"ChatGPTProfile(id='…{self._id[-6:]}')"


ChatGPTProfile.__module__ = "modelspell.chatgpt"


def is_profile(value: Any) -> bool:
    return type(value) is ChatGPTProfile and getattr(value, "_seal", None) is _SEAL


class ChatGPTAuthError(AuthError):
    """A ChatGPT sign-in, permission, session or credential-storage failure.

    reason is a stable machine-readable string. code, param and request_id are safe provider
    values when available; none of them contains a token. diagnostic is optional advisory detail.
    """

    def __init__(self, message: str = "", status: int | None = None, *, reason: str = "auth_failed",
                 code: str | None = None, param: str | None = None, request_id: str | None = None,
                 diagnostic: str | None = None):
        super().__init__(message, status)
        self.reason, self.code, self.param, self.request_id = reason, code, param, request_id
        self.diagnostic = diagnostic


class ChatGPTRequestError(BackendError):
    """A ChatGPT plan inference failure: quota, refusal, policy, incomplete or interrupted response.

    partial, when present, is a Result for display only. It is never replayable and never carries
    executable tool calls.
    """

    def __init__(self, message: str = "", status: int | None = None, body: str = "", *, reason: str = "failed",
                 code: str | None = None, param: str | None = None, request_id: str | None = None,
                 partial: Any = None):
        super().__init__(message, status, body)
        self.reason, self.code, self.param, self.request_id = reason, code, param, request_id
        self.partial = partial


ChatGPTAuthError.__module__ = ChatGPTRequestError.__module__ = "modelspell.chatgpt"


def manager_of(profile: ChatGPTProfile) -> Any:
    return profile._manager


def credentials(profile: ChatGPTProfile, cancel: Any) -> str:
    """The bearer for one dispatch, renewed under the registration lock if needed."""
    return profile._manager._credentials(profile, cancel)


def register_inflight(profile: ChatGPTProfile, handle: Any) -> None:
    profile._manager._register_inflight(profile, handle)


def unregister_inflight(profile: ChatGPTProfile, handle: Any) -> None:
    profile._manager._unregister_inflight(profile, handle)


def note_turn(profile: ChatGPTProfile, model: str | None) -> None:
    profile._manager._note_turn(profile, model)
