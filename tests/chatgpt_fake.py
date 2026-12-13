"""Synthetic OpenAI sign-in, model-catalog and Responses server plus a fake Secret Service.

Everything here is synthetic: generated RSA signing keys, invented identities and client IDs, and
scripted events. Nothing was captured from a live account. Used by the offline ChatGPT tests and by
the installed-extra smoke script (loaded by path, so it imports only modelspell and the extra).
"""
from __future__ import annotations

import base64
import hashlib
import itertools
import json
import secrets
import threading
import time
import urllib.parse
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

import modelspell._plan as plan
import modelspell.chatgpt as chatgpt

ISSUER = "https://auth.openai.com"
API = "https://api.openai.com"
FULL_SCOPE = ("openid", "profile", "email", "offline_access", "resource.invoke", "chatgpt.tokens.use.direct")
IDENTITY_SCOPE = ("openid", "profile", "email", "offline_access")


class FakeKeyring:
    """Fake Secret Service backend: in memory, or in a JSON file shared by processes (under the caller's lock)."""

    def __init__(self, path=None):
        self.path, self.data = path, {}
        self.locked = self.fail_get = self.fail_set = self.fail_delete = False
        self.calls = []

    def _load(self):
        if self.path is not None:
            try:
                with open(self.path) as handle:
                    self.data = json.load(handle)
            except FileNotFoundError:
                self.data = {}

    def _save(self):
        if self.path is not None:
            with open(self.path, "w") as handle:
                json.dump(self.data, handle)

    def get_password(self, service, user):
        self.calls.append(("get", user))
        if self.fail_get:
            raise RuntimeError("synthetic read failure")
        self._load()
        return self.data.get(f"{service}|{user}")

    def set_password(self, service, user, value):
        self.calls.append(("set", user))
        if self.fail_set:
            raise RuntimeError("synthetic write failure")
        self._load()
        self.data[f"{service}|{user}"] = value
        self._save()

    def delete_password(self, service, user):
        from keyring.errors import PasswordDeleteError
        self.calls.append(("delete", user))
        if self.fail_delete:
            raise RuntimeError("synthetic delete failure")
        self._load()
        if f"{service}|{user}" not in self.data:
            raise PasswordDeleteError("absent")
        del self.data[f"{service}|{user}"]
        self._save()

    def records(self):
        self._load()
        return {k: json.loads(v) for k, v in self.data.items()}


def install_keyring(monkeypatch_or_none, backend):
    """Route secure storage to `backend` through the private seams (setattr when no monkeypatch)."""
    pairs = [("_open_secret_service", lambda: backend),
             ("_qualified", lambda b: isinstance(b, FakeKeyring)),
             ("_secret_service_locked", lambda b: bool(getattr(b, "locked", True)))]
    for name, value in pairs:
        if monkeypatch_or_none is None:
            setattr(chatgpt, name, value)
        else:
            monkeypatch_or_none.setattr(chatgpt, name, value)


def sse(*events) -> bytes:
    return b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events)


def text_events(text="Hello.", model="gpt-test", *, usage=None, stream=True):
    item = {"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}
    events = [{"type": "response.created", "response": {"id": "resp_1", "model": model, "status": "in_progress"}}]
    if stream:
        half = len(text) // 2
        for piece in (text[:half], text[half:]):
            if piece:
                events.append({"type": "response.output_text.delta", "output_index": 0, "content_index": 0,
                               "item_id": "msg_1", "delta": piece})
    events.append({"type": "response.completed", "response": {
        "id": "resp_1", "model": model, "status": "completed", "output": [item],
        "usage": usage or {"input_tokens": 5, "output_tokens": 2, "total_tokens": 7}}})
    return events


def call_events(name="read_evidence", arguments='{"key":"007"}', *, call_id="call_1", namespace="modelspell",
                encrypted="opaque-reasoning-blob", phase="commentary"):
    reasoning = {"type": "reasoning", "id": "rs_1", "summary": [], "encrypted_content": encrypted}
    message = {"type": "message", "id": "msg_0", "role": "assistant", "status": "completed", "phase": phase,
               "content": [{"type": "output_text", "text": "Checking.", "annotations": []}]}
    item = {"type": "function_call", "id": "fc_1", "call_id": call_id, "name": name, "arguments": arguments,
            "status": "completed"}
    if namespace is not None:
        item["namespace"] = namespace
    return [
        {"type": "response.created", "response": {"id": "resp_2", "model": "gpt-test", "status": "in_progress"}},
        {"type": "response.output_item.added", "output_index": 2, "item": dict(item, arguments="", status="in_progress")},
        {"type": "response.function_call_arguments.delta", "output_index": 2, "item_id": "fc_1", "delta": arguments},
        {"type": "response.function_call_arguments.done", "output_index": 2, "item_id": "fc_1", "arguments": arguments},
        {"type": "response.output_item.done", "output_index": 2, "item": item},
        {"type": "response.completed", "response": {"id": "resp_2", "model": "gpt-test", "status": "completed",
                                                    "output": [reasoning, message, item]}},
    ]


class FakeOpenAI:
    """One loopback server standing in for auth.openai.com and api.openai.com."""

    def __init__(self):
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        public = self.private_key.public_key().public_numbers()
        self.kid = "synthetic-key-1"
        self.jwks = {"keys": [{"kty": "RSA", "kid": self.kid, "use": "sig", "alg": "RS256",
                               "n": _b64(public.n), "e": _b64(public.e)}]}
        self.lock = threading.Lock()
        self.requests: list[dict] = []
        self.destinations: list[str] = []
        self.codes: dict[str, dict] = {}
        self.challenges: dict[str, dict] = {}
        self.refresh: dict[str, dict] = {}
        self.access: dict[str, dict] = {}
        self.revoked: list[str] = []
        self.refresh_count = 0
        self.refresh_override = None      # callable(form) -> (status, body) to script refresh outcomes
        self.refresh_delay = 0.0
        self.refresh_scope = None          # scope string to return on refresh (None: omit the field)
        self.token_extra: dict = {}
        self.id_overrides: dict = {}
        self.id_time_offsets: dict[str, int] = {}
        self.id_issued_at = None
        self.refresh_with_identity = False
        self.token_server_time = None
        self.signing_key = None            # another RSA key: a bad signature
        self.signing_alg = None            # "none" or "HS256": refused algorithms
        self.expires_in = 3600
        self.responses: list = []          # scripted replies for POST /v1/responses
        self.catalog = {"models": [{"slug": "gpt-test", "display_name": "GPT Test", "visibility": "list"}]}
        self.discovery = {"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/api/accounts/authorize",
                          "token_endpoint": f"{ISSUER}/api/accounts/oauth/token",
                          "jwks_uri": f"{ISSUER}/.well-known/jwks.json",
                          "revocation_endpoint": f"{ISSUER}/oauth/revoke"}
        self.revoke_status = 200
        self._ids = itertools.count(1)
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def date_time_string(self, timestamp=None):
                if self.path == "/api/accounts/oauth/token" and fake.token_server_time is not None:
                    timestamp = fake.token_server_time
                return super().date_time_string(timestamp)

            def _record(self, body):
                entry = {"method": self.command, "path": self.path, "raw": body,
                         "headers": {k.lower(): v for k, v in self.headers.items()}}
                ctype = self.headers.get("Content-Type", "")
                if "x-www-form-urlencoded" in ctype:
                    entry["form"] = dict(urllib.parse.parse_qsl(body.decode()))
                elif body:
                    try:
                        entry["json"] = json.loads(body)
                    except ValueError:
                        pass
                with fake.lock:
                    fake.requests.append(entry)
                return entry

            def _send(self, status, body=b"", ctype="application/json", headers=None):
                if isinstance(body, (dict, list)):
                    body = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                entry = self._record(b"")
                path = self.path.split("?")[0]
                if path == "/.well-known/openid-configuration":
                    return self._send(200, fake.discovery)
                if path == "/.well-known/jwks.json":
                    return self._send(200, fake.jwks)
                if path == "/v1/models":
                    if not fake._bearer_ok(entry):
                        return self._send(401, {"error": {"code": "subscription_sharing_invalid_user"}})
                    return self._send(200, fake.catalog)
                self._send(404, {"detail": "not found"})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                entry = self._record(self.rfile.read(n) if n else b"")
                path = self.path.split("?")[0]
                if path == "/api/accounts/oauth/token":
                    status, body = fake._token(entry.get("form") or {})
                    return self._send(status, body)
                if path == "/oauth/revoke":
                    fake.revoked.append(entry["form"].get("token"))
                    return self._send(fake.revoke_status, b"")
                if path == "/v1/responses":
                    if not fake._bearer_ok(entry):
                        return self._send(401, {"error": {"code": "subscription_sharing_invalid_user"}},
                                          headers={"x-request-id": "req_synthetic_401"})
                    reply = fake.responses.pop(0) if fake.responses else text_events()
                    if isinstance(reply, tuple):  # (status, json body[, headers])
                        return self._send(reply[0], reply[1], headers=reply[2] if len(reply) > 2 else None)
                    if callable(reply):
                        return reply(self)
                    data = sse(*reply) if isinstance(reply, list) else reply
                    return self._send(200, data, ctype="text/event-stream")
                self._send(404, {"detail": "not found"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        self.thread.start()

    # -- seams --
    def resolve(self, url: str) -> str:
        self.destinations.append(url)
        for origin in (ISSUER, API):
            if url.startswith(origin + "/"):
                return self.base + url[len(origin):]
        raise AssertionError(f"unexpected destination {url}")

    def install(self, monkeypatch=None):
        if monkeypatch is None:
            plan._resolve_url = self.resolve
        else:
            monkeypatch.setattr(plan, "_resolve_url", self.resolve)

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    # -- tokens --
    def id_token(self, *, sub, aud, nonce=None, email="person@example.test", key=None, alg="RS256", **claims):
        now = int(time.time())
        body = {"iss": ISSUER, "aud": aud, "sub": sub, "iat": now, "exp": now + 3600, "email": email,
                "email_verified": True, "name": "Synthetic Person", "sid": "sid_synthetic"}
        if nonce is not None:
            body["nonce"] = nonce
        body.update({name: now + offset for name, offset in self.id_time_offsets.items()})
        body.update(self.id_overrides)
        body.update(claims)
        self.id_issued_at = time.monotonic()
        body = {k: v for k, v in body.items() if v is not None}
        alg = self.signing_alg or alg
        if alg == "none":
            return jwt.encode(body, None, algorithm="none")
        if alg == "HS256":
            return jwt.encode(body, "synthetic-shared-secret-of-adequate-length", algorithm="HS256",
                              headers={"kid": self.kid})
        return jwt.encode(body, key or self.signing_key or self.private_key, algorithm=alg, headers={"kid": self.kid})

    def _issue(self, client_id, sub, scope, nonce=None, email="person@example.test"):
        access = f"at-{secrets.token_hex(12)}"
        self.access[access] = {"client_id": client_id, "sub": sub, "scope": scope}
        out = {"access_token": access, "token_type": "Bearer", "expires_in": self.expires_in,
               "scope": " ".join(scope)}
        if "offline_access" in scope:
            refresh = f"rt-{secrets.token_hex(12)}"
            self.refresh[refresh] = {"client_id": client_id, "sub": sub, "scope": scope}
            out["refresh_token"] = refresh
        if nonce is not None or "openid" in scope:
            out["id_token"] = self.id_token(sub=sub, aud=client_id, nonce=nonce, email=email)
        out.update(self.token_extra)
        return out

    def _token(self, form):
        grant = form.get("grant_type")
        if grant == "authorization_code":
            with self.lock:
                grant_info = self.codes.pop(form.get("code"), None)
            if grant_info is None:
                return 400, {"error": "invalid_grant"}
            if form.get("client_id") != grant_info["client_id"] or form.get("redirect_uri") != grant_info["redirect_uri"] \
                    or form.get("resource") != "https://api.openai.com/v1":
                return 400, {"error": "invalid_request"}
            digest = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
            if digest.rstrip(b"=").decode() != grant_info["challenge"]:
                return 400, {"error": "invalid_grant"}
            return 200, self._issue(grant_info["client_id"], grant_info["sub"], grant_info["scope"],
                                    grant_info["nonce"], grant_info["email"])
        if grant == "refresh_token":
            time.sleep(self.refresh_delay)
            if self.refresh_override is not None:
                return self.refresh_override(form)
            with self.lock:
                info = self.refresh.pop(form.get("refresh_token"), None)
                if info is None:
                    return 400, {"error": "refresh_token_reused"}
                if form.get("client_id") != info["client_id"] or "scope" in form:
                    return 400, {"error": "invalid_request"}
                self.refresh_count += 1
            out = self._issue(info["client_id"], info["sub"], info["scope"])
            if not self.refresh_with_identity:
                out.pop("id_token", None)
            if self.refresh_scope is None:
                out.pop("scope")
            else:
                out["scope"] = self.refresh_scope
            return 200, out
        return 400, {"error": "unsupported_grant_type"}

    def _bearer_ok(self, entry) -> bool:
        auth = entry["headers"].get("authorization", "")
        token = auth[7:] if auth.startswith("Bearer ") else None
        return token in self.access

    def expire_access(self):
        self.access.clear()

    # -- the user's browser --
    def browser(self, attempt, *, sub="user-1", email="person@example.test", scope=FULL_SCOPE, approve=True,
                client_id="issue", params=None, path=None, host=None):
        """Act on attempt.authorization_url as a browser would, then follow the loopback redirect."""
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(attempt.authorization_url).query))
        redirect = query["redirect_uri"]
        if client_id == "issue":
            client_id = (f"oaiapp_synthetic{next(self._ids)}" if query["client_id"] == "dynamic_agent_client"
                         else None)
        code = f"code-{secrets.token_hex(8)}"
        issued = client_id or query["client_id"]
        self.codes[code] = {"client_id": issued, "sub": sub, "scope": scope, "nonce": query["nonce"],
                            "redirect_uri": redirect, "challenge": query["code_challenge"], "email": email}
        if params is None:
            params = {"code": code, "state": query["state"], "scope": " ".join(scope)}
            if client_id:
                params["client_id"] = client_id
            if not approve:
                params = {"error": "access_denied", "state": query["state"]}
        return get_local(redirect if path is None else redirect.replace("/auth/callback", path), params, host=host), query


def get_local(url, params, host=None):
    """GET a loopback URL without proxies. params may be a dict or a list of pairs (duplicates allowed)."""
    full = f"{url}?{urllib.parse.urlencode(params)}" if params is not None else url
    request = urllib.request.Request(full)
    if host:
        request.add_header("Host", host)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=5) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def _b64(number: int) -> str:
    raw = number.to_bytes((number.bit_length() + 7) // 8, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def sign_in(fake: FakeOpenAI, accounts, **kw):
    """Complete a synthetic sign-in on `accounts` and return its profile."""
    attempt = accounts.start_sign_in(**{k: kw.pop(k) for k in ("profile", "label", "reconsent") if k in kw})
    (status, text), _ = fake.browser(attempt, **kw)
    assert status == 200, (status, text)
    return attempt.wait(timeout=10)
