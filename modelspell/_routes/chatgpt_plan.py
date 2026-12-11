"""ChatGPT plan Responses route (0.4.2 spec v1.1 §6.3–§6.5).

Dedicated request construction and strict completion: every request streams on the wire with
store false; only `reasoning` and namespaced function tools are optional. Success needs a matching
`response.completed` event in the completed state. Every other ending is an error, and only a
completed response yields a replayable tool turn. Parsing helpers are reused from the
LM Studio Responses route where their meaning is identical.
"""
from __future__ import annotations

import json
from typing import Any, Mapping

from . import Acc, id_or_none, str_or_none
from .responses import _check_calls, _index, _reconcile, _replay_items, _track, _usage_fields
from .._plan import ChatGPTAuthError, ChatGPTRequestError
from .._reasoning import _text_fragment
from ..errors import BackendError, ModelSpellError, RequestTimeout, ResponseFormatError

TRANSPORT = "responses"
FIELDS: dict = {}   # no sampling or token-cap control is offered by the plan preview (spec §6.2)
RANGES: dict = {}
LABEL = "the ChatGPT plan route"
HINT = "chatgpt_plan"
NAMESPACE = "modelspell"
_NAMESPACE_DESCRIPTION = "Functions provided by the calling application."
_TERMINAL = ("response.completed", "response.incomplete", "response.failed", "response.cancelled")


# --- request bodies (§6.3, §6.4) ------------------------------------------------------------------

def _wire_message(message: Mapping[str, str]) -> dict:
    """Public system messages become developer messages; the preview rejects system input items."""
    role = "developer" if message["role"] == "system" else message["role"]
    return {"role": role, "content": message["content"]}


def _base(items: list, model: str, reasoning: str | None) -> dict:
    body: dict[str, Any] = {"model": model, "input": items, "store": False, "stream": True}
    if reasoning is not None:
        body["reasoning"] = {"effort": reasoning}
    return body


def build_body(messages: list[dict], model: str, *, reasoning: str | None) -> dict:
    return _base([_wire_message(m) for m in messages], model, reasoning)


def build_tool_body(entries, model: str, *, reasoning: str | None, tools) -> dict:
    items: list = []
    for tag, value in entries:
        if tag == "message":
            items.append(_wire_message(value))
        elif tag == "turn":
            items.extend(value.replay)  # complete native items, in order, as returned
        else:
            items.append({"type": "function_call_output", "call_id": value.call_id, "output": value.content})
    body = _base(items, model, reasoning)
    body["tools"] = [{"type": "namespace", "name": NAMESPACE, "description": _NAMESPACE_DESCRIPTION,
                      "tools": [{"type": "function", "name": t.name, "description": t.description,
                                 "parameters": t.parameters, "strict": False} for t in tools]}]
    return body


# --- errors (§6.5) ----------------------------------------------------------------------------------

_CODE_REASON = {
    "subscription_sharing_usage_limit_exceeded": "usage_limit",
    "subscription_sharing_usage_unavailable": "temporarily_unavailable",
    "subscription_sharing_user_unavailable": "temporarily_unavailable",
    "subscription_sharing_user_not_eligible": "not_eligible",
    "subscription_sharing_unsupported_capability": "unsupported_capability",
    "subscription_sharing_route_not_supported": "route_not_supported",
    "model_not_found": "model_unavailable",
}
_AUTH_CODES = {
    "subscription_sharing_invalid_user": "invalid_user",
    "chatpass_v2_scope_not_authorized": "authorization_context",
    "chatpass_v2_invalid_authorization_context": "authorization_context",
}
_SAFE = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-:[]")


def _safe(value: Any, limit: int = 120) -> str | None:
    """A provider code, parameter or request id, kept only if it is a short plain identifier."""
    if isinstance(value, str) and value and len(value) <= limit and set(value) <= _SAFE:
        return value
    return None


def _status_reason(status: int | None) -> str:
    if status == 401:
        return "unauthorized"
    if status == 403:
        return "policy_restricted"
    if status == 404:
        return "model_unavailable"
    if status == 429:
        return "rate_limited"
    if status in (502, 503, 504):
        return "temporarily_unavailable"
    if status is not None and status >= 500:
        return "service_error"
    if status in (400, 422):
        return "invalid_request"
    return "request_failed"


def _parse_error_body(body: str) -> tuple[str | None, str | None, str | None]:
    """(code, param, diagnostic text). `detail` bodies are diagnostic text only, never a code."""
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError):
        return None, None, None
    if not isinstance(doc, dict):
        return None, None, None
    error = doc.get("error")
    if isinstance(error, dict):
        message = error.get("message") if isinstance(error.get("message"), str) else None
        return _safe(error.get("code")), _safe(error.get("param")), message
    detail = doc.get("detail")
    return None, None, detail if isinstance(detail, str) else None


def request_error(call, message: str, *, status: int | None, code: str | None, param: str | None,
                  request_id: str | None, body: Any = None, partial: Any = None, reason: str | None = None):
    """The classified error for a refused or failed plan request, built through Call.error (redacted)."""
    if code in _AUTH_CODES or (reason is None and status == 401):
        reason = _AUTH_CODES.get(code, reason or "unauthorized")
        return call.error(ChatGPTAuthError, message, status=status, reason=reason, code=code, param=param,
                          request_id=request_id)
    reason = reason or _CODE_REASON.get(code) or _status_reason(status)
    return call.error(ChatGPTRequestError, message, status=status, reason=reason, code=code, param=param,
                      request_id=request_id, partial=partial, body=body if body is not None else "")


def http_error(call, status: int, body: str, headers) -> ModelSpellError:
    """HTTP admission and request errors on the plan route (called from _http._http_error)."""
    request_id = _safe((headers.get("x-request-id") or headers.get("request-id")) if headers else None)
    code, param, text = _parse_error_body(body)
    if call.route == "chatgpt_auth":  # OAuth endpoints: `error` is the OAuth error code string
        try:
            doc = json.loads(body)
            oauth = _safe(doc.get("error")) if isinstance(doc, dict) else None
        except (ValueError, RecursionError):
            oauth = None
        return call.error(ChatGPTAuthError, f"authorization server returned HTTP {status}"
                          + (f" ({oauth})" if oauth else ""), status=status, reason="auth_http_error",
                          code=oauth, request_id=request_id)
    reason_hint = (_AUTH_CODES.get(code) if code in _AUTH_CODES else _CODE_REASON.get(code)) or _status_reason(status)
    detail = f": {call.redact(text)[:300]}" if text else ""
    message = (f"ChatGPT plan request refused (HTTP {status}, {reason_hint}"
               f"{', code ' + code if code else ''}) for {call.model!r}{detail}")
    return request_error(call, message, status=status, code=code, param=param, request_id=request_id, body=body)


def _request_id(response) -> str | None:
    headers = getattr(response, "headers", None)
    return _safe((headers.get("x-request-id") or headers.get("request-id")) if headers else None)


def _stream_failure(call, doc: Mapping, etype: str, acc: Acc, request_id: str | None) -> ModelSpellError:
    error = doc.get("error") if isinstance(doc.get("error"), dict) else (doc if etype == "error" else {})
    code, param = _safe(error.get("code")), _safe(error.get("param"))
    if etype == "response.incomplete":
        details = doc.get("incomplete_details")
        why = _safe(details.get("reason")) if isinstance(details, dict) else None
        message = f"ChatGPT plan response ended incomplete ({why or 'no reason given'}) for {call.model!r}"
        return request_error(call, message, status=200, code=code, param=param, request_id=request_id,
                             partial=_partial(acc, "incomplete"), reason="incomplete")
    reason = None if code in _CODE_REASON or code in _AUTH_CODES else "failed"  # unknown codes kept, not guessed
    status_name = "error event" if etype == "error" else etype
    message = (f"ChatGPT plan response failed ({status_name}"
               f"{', code ' + code if code else ''}) for {call.model!r}")
    return request_error(call, message, status=200, code=code, param=param, request_id=request_id,
                         partial=_partial(acc, "failed"), reason=reason)


def _partial(acc: Acc, finish: str):
    """Streamed text so far, for display only (never replayable)."""
    return acc.result(finish_reason=finish, truncated=False, usage=None, raw_usage=None)


# --- streamed text reconciliation (§6.5) -------------------------------------------------------------

class _Parts:
    """Streamed text and reasoning fragments, keyed by native output/content position."""

    def __init__(self) -> None:
        self.streamed: dict[tuple, list[str]] = {}
        self.order: list[tuple] = []

    def add(self, acc: Acc, kind: str, doc: Mapping, sub_key: str) -> None:
        fragment = _text_fragment(doc.get("delta"))
        if not fragment:
            return
        oi, si = doc.get("output_index"), doc.get(sub_key)
        key = (kind, oi if _idx(oi) else None, si if _idx(si) else None)
        if key not in self.streamed:
            self.streamed[key] = []
            self.order.append(key)
        self.streamed[key].append(fragment)
        (acc.add_text if kind == "text" else acc.add_reasoning)(fragment)

    def finish(self, call, acc: Acc, kind: str, terminal: list[tuple[tuple, str]]) -> str:
        """The complete ordered text; emits terminal-only text so every fragment reaches callbacks once."""
        emit = acc.add_text if kind == "text" else acc.add_reasoning
        keys = [k for k in self.order if k[0] == kind]
        streamed = {k: "".join(self.streamed[k]) for k in keys}
        if not terminal:
            return "".join(streamed[k] for k in keys)
        if any(k[1] is None or k[2] is None for k in keys):  # unpositioned deltas: compare the whole text
            got, want = "".join(streamed[k] for k in keys), "".join(t for _, t in terminal)
            if not want.startswith(got):
                raise _bad(call, f"streamed {kind} differs from the terminal output")
            emit(want[len(got):])
            return want
        positions = {k for k, _ in terminal}
        for key in keys:
            if key not in positions:
                raise _bad(call, f"streamed {kind} part {key[1:]} is not in the terminal output")
        for key, text in terminal:
            got = streamed.get(key, "")
            if not text.startswith(got):
                raise _bad(call, f"streamed {kind} part {key[1:]} differs from the terminal output")
            emit(text[len(got):])
        return "".join(t for _, t in terminal)


def _idx(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _terminal_parts(final: Mapping) -> tuple[list, list]:
    text, reasoning = [], []
    output = final.get("output")
    for oi, item in enumerate(output if isinstance(output, list) else ()):
        if not isinstance(item, dict):
            continue
        if item.get("type") == "message" and isinstance(item.get("content"), list):
            for ci, part in enumerate(item["content"]):
                if (isinstance(part, dict) and part.get("type") in ("output_text", "text")
                        and isinstance(part.get("text"), str)):
                    text.append((("text", oi, ci), part["text"]))
        elif item.get("type") == "reasoning" and isinstance(item.get("summary"), list):
            for si, part in enumerate(item["summary"]):
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    reasoning.append((("reasoning", oi, si), part["text"]))
    return text, reasoning


def _bad(call, message: str) -> Exception:
    return call.error(ResponseFormatError, f"unexpected ChatGPT plan response: {message}", status=200)


# --- stream parsing ----------------------------------------------------------------------------------

def _read(events, acc: Acc, call, response, on_item=None) -> tuple[Mapping, _Parts, Any]:
    """Read through the terminal event. Raises for every ending except a matching completed response."""
    parts = _Parts()
    saw_event = False
    raw_usage = None
    request_id = _request_id(response)
    try:
        for doc in events:
            if doc == "[DONE]":
                continue
            saw_event = True
            etype = str(doc.get("type") or "")
            low = etype.lower()
            if etype == "response.output_text.delta":
                parts.add(acc, "text", doc, "content_index")
            elif "reasoning" in low and low.endswith(".delta"):
                parts.add(acc, "reasoning", doc, "summary_index" if "summary" in low else "content_index")
            elif etype == "error":
                raise _stream_failure(call, doc, etype, acc, request_id)
            elif on_item is not None:
                on_item(etype, doc)
            nested = doc.get("response")
            if etype in _TERMINAL and not isinstance(nested, dict):
                raise _bad(call, "terminal event has no response object")
            if isinstance(nested, dict):
                if id_or_none(nested.get("id")):
                    acc.meta["response_id"] = nested["id"]
                if str_or_none(nested.get("model")):
                    acc.meta["model"] = nested["model"]
                if isinstance(nested.get("usage"), dict):
                    raw_usage = nested["usage"]
                if etype in _TERMINAL:
                    acc.terminal()  # stop reading at the terminal event; dispatch closes the response
                    if etype != "response.completed":
                        raise _stream_failure(call, nested, etype, acc, request_id)
                    if str(nested.get("status") or "").strip().lower() != "completed":
                        raise _bad(call, f"{etype} carries status {nested.get('status')!r}")
                    output = nested.get("output")
                    if not isinstance(output, list) or any(not isinstance(item, dict) for item in output):
                        raise _bad(call, "completed response has an invalid output list")
                    return nested, parts, raw_usage
    except (RequestTimeout, ResponseFormatError, ChatGPTRequestError, ChatGPTAuthError):
        raise
    except BackendError as exc:  # transport failure mid-stream: an interrupted generation
        if exc is acc.callback_error:
            raise
        raise request_error(call, f"ChatGPT plan stream interrupted for {call.model!r}: {exc}", status=None,
                            code=None, param=None, request_id=request_id, partial=_partial(acc, "interrupted"),
                            reason="interrupted") from None
    if not saw_event:
        raise request_error(call, "ChatGPT plan stream carried no response events", status=200, code=None,
                            param=None, request_id=request_id, partial=None, reason="interrupted")
    raise request_error(call, f"ChatGPT plan stream ended before response.completed for {call.model!r}",
                        status=200, code=None, param=None, request_id=request_id,
                        partial=_partial(acc, "interrupted"), reason="interrupted")


def _result(call, acc: Acc, final: Mapping, parts: _Parts, raw_usage):
    terminal_text, terminal_reasoning = _terminal_parts(final)
    text = parts.finish(call, acc, "text", terminal_text)
    reasoning = parts.finish(call, acc, "reasoning", terminal_reasoning)
    reasoning_items = [i for i in final.get("output") or () if isinstance(i, dict) and i.get("type") == "reasoning"]
    acc.text, acc.reasoning = [text], [reasoning]
    return acc.result(finish_reason="stop", truncated=False, reasoning_details=reasoning_items or None,
                      **_usage_fields(raw_usage))


def parse_stream(events, acc: Acc, call, response):
    final, parts, raw_usage = _read(events, acc, call, response)
    return _result(call, acc, final, parts, raw_usage)


def parse_tool_stream(events, acc: Acc, call, response, tool_names: frozenset[str]):
    """A completed tool turn: (Result, replay items). Never returns a diagnostic turn."""
    streamed: dict[int, dict] = {}
    added_items: dict[int, dict] = {}
    done_items: dict[int, dict] = {}

    def on_item(etype: str, doc: Mapping) -> None:
        if etype in ("response.output_item.added", "response.output_item.done"):
            item = doc.get("item")
            if not isinstance(item, dict):
                raise _bad(call, f"{etype} without an item")
            index = _index(call, doc)
            finished = etype.endswith(".done")
            items = done_items if finished else added_items
            previous = items.get(index)
            if (previous is not None and previous != item
                    and (previous.get("type") == "function_call" or item.get("type") == "function_call")):
                raise _bad(call, f"conflicting {etype} events for output item {index}")
            items[index] = item
            if item.get("type") == "function_call":
                if "namespace" in item and item["namespace"] != NAMESPACE:
                    raise _bad(call, "streamed call has an unexpected namespace")
                acc.admit()
                entry = _track(call, streamed, index, item.get("id"))
                entry["done" if finished else "added"] = item
        elif etype in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
            acc.admit()
            entry = _track(call, streamed, _index(call, doc), doc.get("item_id"))
            if etype.endswith(".delta"):
                if not isinstance(doc.get("delta"), str):
                    raise _bad(call, "argument fragment is not a string")
                entry["deltas"].append(doc["delta"])
            else:
                arguments = doc.get("arguments")
                if not isinstance(arguments, str):
                    raise _bad(call, "argument string is not a string")
                if entry["args_done"] is not None and entry["args_done"] != arguments:
                    raise _bad(call, "conflicting completed argument strings")
                entry["args_done"] = arguments

    final, parts, raw_usage = _read(events, acc, call, response, on_item)
    output = _reconcile(call, streamed, done_items, final)
    _check_calls(call, output, True)
    for i, item in enumerate(output):
        if not isinstance(item, dict) or item.get("type") != "function_call":
            continue
        namespace = item.get("namespace")
        if "namespace" in item and namespace != NAMESPACE:
            raise _bad(call, f"output[{i}] names namespace {_safe(namespace)!r}, not {NAMESPACE!r}")
        if item["name"] not in tool_names:
            raise _bad(call, f"output[{i}] calls a function that was not offered")
    result = _result(call, acc, final, parts, raw_usage)
    return result, _replay_items(output)
