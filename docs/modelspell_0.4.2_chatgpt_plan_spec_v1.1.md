# modelSpell 0.4.2: ChatGPT subscription endpoint


See the [login diagnostics amendment](modelspell_chatgpt_login_diagnostics_amendment_v1.md) and
the [approved v3.1 frictionless authentication amendment](https://github.com/alexchwong/modelSpell/blob/dd2f91ef50497b31a7916f5755a67e64f1d89986/docs/modelSpell_chatgpt_frictionless_auth_v3.1.md.txt) for the
subsequent storage selection, advisory timing and bounded recheck contract.

## 🟦 ADP implementation specification v1.1

**Date:** 11 December 2026, Australia/Sydney  
**Status:** Revision complete; R1 and O1 incorporated; awaiting owner approval of v1.1. Implementation and live qualification have not occurred.  
**Change class:** Risky, because this introduces OAuth credentials, persistent sessions, refresh concurrency and a cloud inference destination.  
**Target distribution:** `modelSpell==0.4.2`; import package `modelspell`.  
**Baseline:** `alexchwong/modelSpell`, branch `devel`, commit `2371aec9125b5cbf4085deb8943ab749fbd2ee25`, package `0.4.1`.  
**Process:** AI Development Playbook 1.2.1, specification contract and risky-change additions. ADP REVISE SPEC follows the completed v1.0 review.  
**Source proposal:** *ChatGPT subscription support: Implementation proposal for modelSpell and agentSpell*, 11 December 2026, supplied as `ChatGPT_Login_modelSpell_agentSpell(1).pdf`.

This document specifies the modelSpell component only. Approval of this exact revision, following review and any required revision, is needed before implementation. This document does not authorize a merge or publication. The version is a planned target; the reviewed repository remains at 0.4.1.

The existing v9 behavioral specification remains authoritative for existing routes. This document deliberately supersedes only the rules identified here: the new endpoint, its optional dependency/persistence boundary, the appended Endpoint field, its public auth module, and its route-specific behavior. It is a standalone change specification, not a replacement implementation of the existing library.

## 🟦 1. Outcome and priorities

A local Python caller can explicitly authorize its use of the owner's ChatGPT plan, select that account's available model, and use modelSpell's existing completion and function-call interfaces. Credentials remain in a caller-scoped session manager, behind an opaque profile handle. The initial supported environments to qualify are native Linux and Windows 11 with WSL2.

The priorities are:

1. Preserve account identity, consent, credential secrecy and destination boundaries.
2. Complete a real text request and a caller-executed function-call round trip through the documented subscription Responses route.
3. Preserve existing provider behavior and the dependency-free base installation.
4. Make installation, cancellation, sign-out, renewal failure and platform limitations observable through public Python interfaces.

“Signed in”, “plan permission granted”, “models retrieved” and “a model turn completed” are separate observations. None of the first three proves the fourth. A completed model turn does not qualify an agent application or a whole platform.

## 🟦 2. Reviewed baseline and findings

### 2.1 Evidence

Repository instructions are `.clinerules` and `DEVEL.md`; the latter takes precedence. There is no `AGENTS.md` in this checkout. The current behavioral contract is `docs/modelspell_v1_spec_v9.md`.

The reviewer created the repository-required `.venv`, installed `.[dev]`, and ran:

```bash
.venv/bin/python -m pytest -m 'not live' -q
```

**Observed:** 975 passed, 26 deselected, in 33.89 seconds, on Python 3.12.16. The deselected tests were live tests. The suite includes the existing package/install smoke exercise. This is local baseline evidence, not evidence that the GitHub matrix ran here or that ChatGPT support works. No live provider requests were made. The tracked working tree remained clean.

### 2.2 Findings that determine this design

These are integration gaps for the proposed endpoint, not claims that existing supported providers are defective.

| Priority | Confirmed finding | Required response |
|---|---|---|
| Blocking for integration | `Endpoint` has three kinds, API-key fields and caller-selected URLs; no OAuth profile. [B1] | Add `chatgpt_plan` and an opaque profile binding. Restrict its destination and credential inputs. |
| Blocking for integration | Streaming is chosen by the presence of callbacks. [B2, B3] | Always stream plan requests on the wire; buffer results when callbacks are absent. |
| Blocking for integration | LM Studio's Responses builder sends settings rejected by the plan preview. [B4, O4] | Add a dedicated request builder and settings table. Reuse parsing helpers selectively. |
| Blocking for integration | Ordinary `extra` can replace almost every request field. [B2] | Reject nonempty `extra` on the plan route. Preserve other routes' behavior. |
| Blocking for integration | Tool continuation identity has no account/registration binding. [B3] | Bind plan replay to a profile and its authenticated session generation. |
| Material | Offline preflight promises no credentials, environment or network access. [B2, B3] | Keep it pure; resolve/refresh credentials only after complete local validation. |
| Material | HTTP errors redact one API key and have LM Studio-specific Responses hints. [B5] | Add OAuth-safe diagnostics and a distinct plan route hint. |
| Material | Generic opt-in retries cover transport HTTP 429 without plan-quota classification. [B2, B5] | Initially prohibit plan inference retries; classify allowance failures explicitly. |
| Material | All package imports are tested as standard-library-only. [B6] | Narrow that rule to the base and isolate explicitly optional imports; do not delete its protection. |
| Material | Release rules use offline/live testing, preserve the current CI matrix, and exclude downstream certification as a publication prerequisite. [B7] | Add component evidence within that process; retain downstream trials as separate handoff obligations. |

### 2.3 External protocol evidence

Official documentation retrieved on 11 December 2026 describes an open-source/local application flow using dynamic registration and user consent, with account-specific model discovery and the public Responses endpoint. It does not grant access to the user's ChatGPT conversation history. Eligibility and account/workspace policy remain service decisions. [O1–O6]

The proposal's Python integration is a design choice. The protocol documentation and library documentation do not establish successful Python installation, OS credential storage or browser callbacks on the owner's machines. Those require the acceptance below.

## 🟦 3. Scope and five-step audit

### 3.1 Responsibility boundaries

| Component | Responsibility in this change |
|---|---|
| modelSpell | Auth/profile Python interface, consent status, credential lifecycle, model discovery, request preflight, Responses transport, result/tool normalization, component examples and tests. |
| agentSpell, later change | Workbench login/status/model controls, dependency pin and offline bundle, model binding, `local_only` rejection, tool permissions/execution, run limits, JSON result validation and job state. |
| ATL2 / AgentWiz, later change | Select an authorized binding, manage application context and permissions, run the configuration assignment and verify the native setting after restart. |

modelSpell has no `local_only` parameter, agent loop, JSON-schema result validator or `self` route. Do not add them here. The new endpoint is always a cloud route; consumers must classify `chatgpt_plan` accordingly before passing context. A loopback OAuth callback or a local credential store does not make inference local.

In scope: text, caller-defined function tools, synchronous Python calls, explicit secure/session storage modes, multiple separated account registrations, Linux/WSL2 qualification, and optional dependencies in `modelSpell[chatgpt]`.

Out of scope: a new workbench or auth daemon; Codex app-server or a Node bridge; browser automation/cookie extraction; a generic credential framework; hosted tools/MCP; images/files/audio/video; server-side conversation storage; schema-constrained output APIs; tool execution; child-app credential sharing; account migration between computers; automatic model/provider/billing fallback; a general settings cache; native Windows or macOS plan-support claims.

Existing LM Studio, OpenRouter and `openai_compat` contracts remain unchanged, including their request bodies, `extra`, provider selection, cancellation, retry policy, discovery ordering and error inheritance. Retain the existing macOS regression jobs.

### 3.2 Five-step audit

| Step | Decision and reason |
|---|---|
| Question | Retain subscription access because the owner wants an authorized local application to use the plan. Treat Python/platform compatibility as a hypothesis to test. |
| Delete | Omit a second agent loop, a browser session scraper, a generic provider framework, a Node runtime and new downstream certification machinery. There are no existing files that must be deleted. |
| Simplify | One optional auth module, one dedicated route builder, one internal tool namespace, existing result/transcript/cancellation machinery. Initially no plan inference retries or unrestricted request overrides. |
| Accelerate | First prove installed-package OAuth fixtures plus a complete two-turn tool transcript, then perform a small authorized Linux live trial before platform expansion. |
| Automate | Extend the existing offline suite and wheel smoke tests using synthetic identities and events. Keep account consent and live entitlement as explicit live work. |

## 🟦 4. Public Python contract

### 4.1 Endpoint and existing entry points

Append `profile: ChatGPTProfile | None = None` after the existing `Endpoint` fields. Do not reorder existing positional fields. Existing constructors continue to work. Add `chatgpt_plan` to the kind annotations and validation.

For this kind:

- Require a genuine opaque `ChatGPTProfile` created by the auth module. A raw token, string identifier or fabricated mapping is not a profile.
- Accept an omitted `base_url` or the exact canonical `https://api.openai.com/v1` with an optional trailing slash. Reject other URLs, userinfo, query strings and fragments.
- Require `api_key`, `api_key_env` and custom `headers` to be absent. Never inspect API-key environment variables for this route.
- Display only a redacted profile reference in `repr`; do not expose account identifiers or credentials.
- Reject `profile` on other endpoint kinds so callers cannot accidentally imply subscription authorization there.

Continue using `complete`, `complete_with_tools`, `list_models`, `supported_settings`, `check_settings`, `check_completion` and `check_tool_request`. The tool API name is **`complete_with_tools`**, not `complete_tools`. `check_tool_request` still takes a **kind**, not an endpoint. `list_providers` and `choose_provider` remain OpenRouter-only.

Keep `Result`, `ModelInfo`, `ToolDefinition`, `ToolCall`, `ToolOutput` and the sealed `ToolTurn` public shape. `Result.transport` is still `responses`. Do not relabel `Result.provider` as the selected route: it means a provider actually reported by the response. Keep missing usage, pricing and cost unknown; subscription authorization does not establish a monetary cost of zero.

### 4.2 Optional auth module

Add the documented public submodule `modelspell.chatgpt`. It must itself import safely without touching files, keyrings, browsers or the network. Load third-party dependencies only when an explicitly invoked operation requires them. Update the existing “only root `__all__` is public” rule to include this documented submodule; do not add lazy global session state.

The following names and semantics are the proposed public contract. Private module layout is an implementer choice.

| Interface | Contract |
|---|---|
| `ChatGPTAccounts(app_name, *, state_dir, storage="secure")` | Caller-owned manager. `app_name` is the actual visible calling application; `state_dir` is its private config directory. `storage` is `secure` or `session`. No global active account. Validate local configuration on construction; no automatic sign-in or inference. |
| `accounts.list_profiles()` | Return immutable profile handles for the manager's registrations. No network or inferred selection. |
| `accounts.start_sign_in(*, profile=None, label=None, reconsent=False)` | Start a new registration or reauthorize the supplied registration; return `SignInAttempt`. Bind loopback before returning the URL. Request the complete documented scope set. |
| `attempt.authorization_url` | Explicitly retrievable URL for the browser or a trusted local manual-open control. Sensitive transaction data: never include it in normal `repr`, reports or logs. |
| `attempt.open_browser()` | Explicitly open that URL in the system browser. Browser failure leaves the attempt available for manual opening. |
| `attempt.wait(*, timeout=300, cancel=None)` | Synchronously finish the attempt, validate identity/grant and return a profile handle. Callers may run it in their own worker thread. Never activate a different account implicitly. |
| `attempt.cancel()` | Idempotently stop waiting, close the listener and invalidate the transaction. A later callback cannot activate it. |
| `accounts.status(profile)` | Local status snapshot; no OAuth refresh, model discovery or inference. It is not proof of current remote eligibility. |
| `accounts.sign_out(profile, *, timeout=15)` | Stop local use, attempt bounded remote revocation and credential deletion, and return `SignOutResult` with the independent clearing, durable invalidation and remote outcomes defined in §5.5. |
| `accounts.close()` | Close listeners and owned resources and clear session-only secrets. Does not silently revoke a persistent registration. Support context-manager use. |

`ChatGPTProfile` is an immutable, unpickleable in-memory handle tied to one manager, registration and session generation. Its `id` is a stable opaque local identifier, not a credential or proof of authorization. A caller may retain that identifier in private local connection settings and match it against `list_profiles()` after restart. It contains no publicly accessible token fields or token getter. Handles and identifiers are not exported agent definitions. A closed manager's handles cannot dispatch.

`ChatGPTStatus` exposes a stable local label, available validated account display information, `signed_in`, `plan_access_granted`, credential state, storage mode, and an optional last-completed-turn timestamp/model. It must not expose tokens, raw claims or authorization URLs. Treat email/display information as personal data for settings, not diagnostic defaults. If a trustworthy workspace name is unavailable, show the registration label; never infer workspace from email or subject.

Credential states must distinguish at least: signed out, identity only, ready, renewal needed, reauthorization required, secure storage unavailable, and incomplete sign-out (with restart-safety status where known). Last-completed-turn evidence is scoped to the current profile/session generation and cleared by new sign-in, sign-out or invalidation. It records an observed completed request, not certification. Model discovery does not set it.

Define `ChatGPTAuthError(AuthError)` and `ChatGPTRequestError(BackendError)` in this submodule. Supply a stable `reason` plus safe optional provider code, parameter and request ID. Auth failures include missing grant, identity mismatch, unusable session and unavailable secure storage. Request failures include quota, model/capability refusal, policy restriction, incomplete response and interrupted stream. Preserve existing base exception catchability. Existing `ConfigError`, `UnsupportedSetting`, `ConnectError`, `RequestTimeout`, `ResponseFormatError` and `Cancelled` remain appropriate where their existing meanings apply.

### 4.3 Minimal usage shape

This is an interface illustration, not implementation code. Production callers must present account selection and handle refusals.

```python
from modelspell import Endpoint, complete, list_models
from modelspell.chatgpt import ChatGPTAccounts

with ChatGPTAccounts(
    app_name="agentSpell",
    state_dir=private_application_config_directory,
    storage="secure",
) as accounts:
    attempt = accounts.start_sign_in()
    attempt.open_browser()
    profile = attempt.wait()
    status = accounts.status(profile)
    # A valid identity without plan permission must stop here.
    endpoint = Endpoint(kind="chatgpt_plan", profile=profile)
    available = list_models(endpoint)
    # selected_model is an explicit caller selection from available.
    result = complete(endpoint, selected_model, "Reply with a short greeting.")
```

No dummy streaming callback, exported bearer token, OpenAI API key or OpenRouter key is needed. Missing optional dependencies produce an actionable installation error; they never cause automatic installation.

## 🟥 5. Authentication, persistence and recovery

### 5.1 Fixed trust boundary

Use OpenAI's documented issuer and discovery document. Authorization/code exchange/refresh are restricted to their documented OpenAI endpoints; inference and models are restricted to `https://api.openai.com/v1`. Validate discovery issuer and returned endpoint origins before use. Do not follow redirects carrying credentials, trust token-supplied JWKS URLs, accept caller auth destinations, disable TLS verification, or modify process-wide insecure-transport settings. Authentication HTTP should reuse the no-redirect transport discipline; it need not use an additional HTTP framework. [O2, O7]

For 0.4.2, choose the supported UUID host-ID alternative. Persist one opaque `urn:uuid:...` per installation/runtime before sign-in. Reuse it across restarts and sign-out. Do not invent a keypair solely to identify this host. Keep application identity and state directory bound; reusing a directory for a different application name requires explicit new configuration. [O1]

### 5.2 Registration and consent

Implement the public-client authorization-code flow with fresh PKCE S256, state and nonce, using a listener on `127.0.0.1` and a fixed callback path. Port selection may vary; the redirect URI within an attempt must match exactly. Request `openid profile email offline_access resource.invoke chatgpt.tokens.use.direct` and resource `https://api.openai.com/v1`. Initial registration uses `dynamic_agent_client`; later requests use the issued client ID. No client secret is required. [O2]

Treat callbacks as untrusted input. Require the expected local host/path, a live one-use transaction, matching state, and a non-ambiguous parameter set. Reject duplicated security-critical parameters, missing code, conflicting error/code, mismatched state, expired/replayed attempts and unexpected client changes before exchanging credentials. Give each attempt a five-minute lifetime from creation; waiting cannot extend it, and expiry closes the listener even if the caller abandons the attempt. A denied attempt leaves the prior active caller binding intact.

Persist a newly issued client ID in a provisional registration before exchange, without marking it authenticated. If exchange fails, retain enough non-secret registration metadata to retry authorization with that issued ID; never reuse the consumed code. A returning callback may omit the ID; a different supplied ID is refused. Validate signature using trusted JWKS, issuer, audience, expiry, nonce and subject before committing identity. Use a trusted algorithm allowlist, never the token's unverified algorithm/key URL as authority; reject unsigned tokens. Returning identity must match the selected registration. [O2]

Use the token response's granted scopes for permission. Identity-only success remains signed in, with inference/discovery blocked until plan permission is granted. Do not mistake an authorized but non-renewable access token for a persistent renewable session; report missing refresh capability and require new sign-in on expiry. Explicit `reconsent=True` uses the documented consent request with the full scopes; it must not affect routine sign-in. Do not enable a conditional provider feature such as `force_reconsent` without verified availability. [O6]

The caller selects the returned profile only after success. Two registrations sharing an email remain distinct. The issued client identifies the user/workspace registration; token renewal cannot silently rebind it. No attempt may overwrite another registration's credential record. [O1, O3]

### 5.3 Secure storage and session-only mode

Use one credential record per registration and validated identity, scoped to the caller's private state directory and host. Non-secret metadata includes schema version, stable host/client/profile identifiers, label and session generation. Keep it under a private directory with owner-only files, atomic replacement and validated paths. Never put it in the current project directory by default.

Store the complete secret record as one protected OS-keyring value: access/refresh/ID tokens, scopes, expiry and any renewal transaction state. Restrict persistent storage initially to a qualified Linux Secret Service backend. Do not accept plaintext, null, arbitrary third-party or fallback keyrings merely because `keyring` can select them. Do not install/unlock a system service behind the user's back. Python keyring installation does not establish a working D-Bus session or unlocked secret service. [P3]

When secure storage is unavailable, return `ChatGPTAuthError(reason="secure_storage_unavailable")`. The caller can explicitly offer a new manager with `storage="session"`. That choice keeps all credentials in memory; private non-secret host/registration metadata may still persist. Session mode must not load or overwrite a different persistent credential set. Closing or restarting it requires sign-in again. No silent downgrade, plaintext token file, home-grown encryption or token environment export is allowed.

State/credential reads and writes happen only in explicitly invoked auth operations or authorized plan dispatch. Base imports, legacy routes and offline preflight retain their existing side-effect boundary. Invalid or unknown credential schema fails closed without rewriting the record.

### 5.4 Renewal and concurrent use

Renew only when needed using the selected registration's issued client ID and the current refresh token. Honor returned expiry and `earliest_refresh_at`; do not hard-code a permanent session or refresh on every call. Parse provider times defensively; an unusable response cannot become a ready session. Preserve the grant when refresh omits scope as allowed by the protocol; an explicit reduced grant immediately changes permission. Validate any refreshed identity against the registration. [O3, O5]

Use an in-process lock and a cross-process lock for every shared persistent registration. POSIX locking is sufficient for Linux/WSL2; no general distributed lock service is needed. After locking, reload the current credential version before deciding whether renewal is still necessary. Concurrent callers must use the one committed successor, not race the previous refresh token.

Make renewal crash-safe without building a general transaction engine: mark the protected credential record as renewal-in-progress before a potentially consuming exchange, then atomically replace it with the validated successor. A crash or ambiguous lost response must never lead to automatic reuse of the old rotating token. If a valid successor cannot be recovered, retain registration metadata and require reauthorization. This is an explicitly accepted recovery tradeoff; seamless recovery from every crash is not required.

If cancellation arrives after an exchange has produced replacement credentials, finish the bounded validation/persistence cleanup before returning cancellation; do not throw away the only valid successor. If secure persistence fails, do not dispatch inference from a session presented as durably renewed. Preserve a quarantined recovery state and report the problem. A failed refresh cannot undo a sign-out or newer session generation.

A proven temporary failure before token consumption retains the valid session. Terminal refresh errors mark the token set unusable and require reauthorization with the existing registration. Do not erase credentials solely because model discovery or inference encountered a network error. An ambiguous renewal is reported specifically as uncertain renewal, not disguised as an expired account. [O6]

### 5.5 Sign-out

Fence further use of the selected generation immediately in this manager, cancel its requests where possible, and clear its owned reusable in-memory credentials. Retain only a temporary private token reference if needed for bounded remote revocation; discard it before returning. Serialize persistent invalidation, revocation and deletion with the existing registration lock and generation checks. Commit the generation invalidation in existing non-secret metadata before attempting deletion. Do not allow a late refresh or callback to restore the invalidated generation. Persistent dispatch and profile loading must check the committed generation under that same lock before using a secret record.

Attempt refresh-token revocation using OpenAI's validated discovery endpoint; an idempotent revocation retry is permissible within the overall timeout. Attempt local deletion independently of remote success. Retain host ID and account/client mapping. Link to `https://chatgpt.com/settings/usage` for access management. [O3]

Use a single public outcome convention for operational sign-out failures: return `SignOutResult` rather than raise for incomplete cleanup (invalid arguments/handles still use existing validation errors). It exposes:

- `local_cleared: bool`: true only when owned in-memory credentials have been cleared and the relevant persistent secret record has been deleted or verified already absent; session-only mode requires only memory clearing and must not touch a separate persistent credential set.
- `restart_safe: bool`: true only when the selected generation cannot be loaded again after restart, established by committed invalidation or verified deletion (or by session-only storage). False means not established, not necessarily that reuse occurred.
- `remote_confirmed: bool`: true only on confirmed revocation or verified already-revoked status. False includes unattempted or unconfirmed revocation; it is independent of both local flags.
- `reason`: a sanitized stable reason, `None` for fully successful sign-out, otherwise `local_cleanup_incomplete` when either local flag is false, or `remote_revocation_unconfirmed` when only remote confirmation is missing. No token or raw backend exception is exposed.

On deletion failure, return `local_cleared=False`, even if remote revocation succeeded. If invalidation was committed, `restart_safe=True`: other managers and restarted processes must reject the surviving generation before credential use and report incomplete sign-out while cleanup is pending. Retry sign-out/cleanup explicitly against the same registration after storage recovery (allow this operation on its invalidated handle or its newly listed inactive profile); never activate the surviving record. Require verified deletion before reauthorization of that registration commits a new session. If invalidation also failed and deletion is not verified, return `restart_safe=False`; the current manager remains fenced, but reuse by a restarted manager cannot be ruled out. Tell the caller to revoke access in ChatGPT settings and retry local cleanup before restarting or using that registration. Do not claim a durable guarantee when both persistence mechanisms fail. If deletion succeeds despite failed invalidation, verify absence under the lock and prevent stale writers from recreating the record; otherwise restart safety remains unestablished.

Use a bounded overall timeout, including lock acquisition and storage operations. If the store requires unlocking or cannot complete within the bound, report incomplete cleanup rather than silently downgrade or report success. Do not abandon an uncontrolled mutating worker that could later delete a newer generation or restore a credential. Use existing locking and generation metadata; no background cleanup service or new credential framework.

After successful local sign-out, new dispatch through that profile must fail. Already admitted requests in another process may have reached the service; do not promise remote erasure or guaranteed remote cancellation. Signed-out or replaced handles cannot become usable through a late callback or refresh. Fresh reauthorization creates a new session generation; old tool turns must not cross it.

## 🟦 6. Plan discovery, requests and results

### 6.1 Account-scoped model discovery

`list_models(plan_endpoint)` uses the selected authorized profile and the documented model catalog. Read its `models` array, select entries with `visibility == "list"`, map `slug` to `ModelInfo.id` and `display_name` to `name`, and preserve server ordering. Deduplicate identical slugs by first occurrence. Validate required fields; a wholly malformed catalog is a format error, while a valid empty display list is an empty result. [O8]

Only populate capability/context metadata where the response defines it; otherwise use `None`. No price estimates, hard-coded model list or account-wide capability claims. No global model cache. A different profile requires fresh discovery when the caller presents its model picker. A string model ID remains accepted by completion preflight, as today; only the service can establish its current availability. Completion must not add an invisible discovery request.

### 6.2 Preflight and settings

All existing offline checks remain independent of optional dependencies, secret storage, environment reads and networking. They validate the new kind and its structural/settings rules only. Actual completion additionally validates messages, tools, transcript identity, callbacks and transport arguments before accessing credentials. A pre-cancelled request performs no auth refresh or inference.

| Existing option | `chatgpt_plan` behavior in 0.4.2 |
|---|---|
| `reasoning=None` | Omit the field. |
| `reasoning="low"`, `"medium"`, `"high"` | Send `reasoning.effort`. Route-level support is not a promise that every discovered model supports every level. |
| `reasoning="off"` | `UnsupportedSetting`; do not guess a translation to `none`. |
| All named sampling/token controls, including `max_tokens`, `temperature`, `top_p`, penalties, `seed`, `stop` | Any explicit non-`None` value is refused before I/O. |
| `provider` | Refused, as for every non-OpenRouter route. |
| `extra` on `complete` | Only `None` or an empty mapping; reject nonempty overrides. |
| `rate_limit_retries` | Must be zero for this route; explicit nonzero is refused. Existing providers keep opt-in retry behavior. |
| `timeout`, callbacks and `cancel` | Preserve existing validation and cancellation semantics. |
| `idle_timeout` on `complete` | Apply existing SSE semantics to the mandatory wire stream, including buffered calls. This is not a new hard wall-clock deadline. |

`complete_with_tools` does not gain `extra` or `idle_timeout`. `supported_settings("chatgpt_plan")` returns only `reasoning`; unsupported explicit choices fail consistently across checks and dispatch. Unsupported messages must not suggest bypassing the restriction with `extra` or selecting LM Studio's native route.

**No enforceable output-token cap is offered by this preview contract.** Never silently drop a requested cap. agentSpell must deliberately adapt its binding/run limits before using this endpoint; a prompt requesting brevity is not a token cap. [O4, O10]

### 6.3 Request mapping

Add a plan-specific route builder. Every inference request has `model`, array-form `input`, `store:false` and `stream:true`, with only the supported optional `reasoning` and function `tools` described here. Omit stored-conversation identifiers and every preview-rejected field. Reject overrides instead of deleting caller intent silently. [O4]

Convert a string to a user item. Preserve message order and content. Map public `Message(role="system")` to a wire developer message; leave user/assistant roles unchanged. This route-specific representation avoids the preview's rejected system item without changing the public Message API. Do not concatenate or discard system messages, inject an application prompt, or fetch ChatGPT history.

Force SSE independently of callbacks. `complete(..., on_text=None, on_reasoning=None)` still buffers the streamed answer into a normal `Result`. Keep the existing watched inference transport, TLS/proxy behavior and no-redirect rule. Use a distinct internal route hint so 404/405 errors never recommend installing LM Studio.

### 6.4 Function tools and continuation

Wrap caller functions in one fixed internal namespace named `modelspell`. Use native function entries inside it with the existing name, description and parameters. Set `strict:false` explicitly to preserve caller schemas, including optional fields; do not rewrite them into strict schemas. This does not replace downstream argument validation. Do not expose a new public namespace framework. [O4, O9]

Retain the existing exact-number JSON encoder and frozen transcript machinery. Preserve complete native message, function-call and reasoning items, including opaque encrypted reasoning, IDs, namespace and assistant-phase fields, in order. Do not reconstruct replay from displayed text. `store:false` supports stateless reasoning continuation; no additional conversation store is introduced. [B3, B4, O10]

Return original `call_id` as `ToolCall.id` and the original offered function name as `ToolCall.name`. Validate a returned namespace when present; reject a different namespace. If omitted, accept only an unambiguous offered name in the sole namespace. Refuse unknown names or conflicting/unfinished call identities. Preserve the native representation for replay. JSON/schema validation and executing a permitted function remain the caller's responsibility.

On the next request, require the existing sealed `ToolTurn` and exactly one `ToolOutput` for each pending call ID. Reuse existing missing/duplicate/output-order checks. Send `function_call_output` with the original call ID and supplied text. Keep full required history explicit. Never execute the callable or automatically resend an interrupted continuation.

Extend plan `ToolTurn.route_identity` with an opaque binding covering manager/profile registration, validated identity and session generation. Do not put email, subject, client ID or tokens in the public identity mapping. Normal token refresh within that generation keeps replay valid. Different account/workspace, different manager binding, sign-out or reauthorization rejects replay before any inference. Legacy API-key rotation behavior is unchanged.

### 6.5 Terminal events and error behavior

Success requires a matching `response.completed` event and completed response state. Reconcile streamed items with terminal output as the existing tool parser does. Stop reading and close the response at that terminal event; do not wait for socket closure. Reconcile by native item/content position so text appearing only in terminal output is retained even when another part streamed deltas. Preserve complete ordered result text; each text fragment reaches callbacks exactly once. Apply equivalent reconciliation to supported reasoning summaries where relevant. [O8]

For this new route, `response.incomplete`, failed/error events, disconnected streams and event/status mismatch never return a successful result or executable tool calls. Raise the appropriate package error. A `ChatGPTRequestError` may expose a partial `Result` for display, explicitly non-replayable; never expose a usable partial `ToolTurn`. Existing provider incomplete-turn semantics remain unchanged.

Preserve actual status, safe structural error information, provider code/parameter and request ID when available. Admission bodies may have `detail` rather than the usual `error` object. Do not parse human diagnostic wording as a stable machine code. Distinguish at least:

| Failure | Required behavior |
|---|---|
| Identity only / missing permission | Auth refusal before inference; allow explicit consent flow. |
| Expired or terminally invalid session | Reauthorization required; no alternate credential source. |
| Model unavailable / unsupported capability | Surface service refusal; no automatic different model. |
| Policy or account/workspace ineligibility | Surface restriction; no OAuth loop. |
| Plan/app allowance exhausted | Stop. No automatic retry or paid API fallback; no invented reset time. |
| Temporary service/network failure | Retain unaffected credentials; report the failure. |
| Interrupted generation / malformed stream | No usable tool calls, automatic replay or success flag. |
| Stop | Existing `Cancelled.partial` and `Cancelled.sent` meaning for inference; auth traffic alone must not set inference `sent=True`. |

Relevant provider codes include `subscription_sharing_usage_limit_exceeded`, `subscription_sharing_usage_unavailable`, `subscription_sharing_user_not_eligible` and `subscription_sharing_unsupported_capability`. Preserve unknown codes without guessing. A usage failure can arrive after text has started; partial text is not success. [O6, O8]

All inference retry counts are zero for this first plan adapter. Auth lifecycle requests are separate from inference: a necessary renewal does not authorize replaying a model request. Never switch to API keys, OpenRouter, another account, another billing path or another endpoint after a failure.

### 6.6 Diagnostic secrecy

Extend error construction for this path to redact all current/previous tokens involved in a rotation, authorization codes, PKCE verifiers, ID-token hints and callback query strings before truncation. Prefer bounded safe metadata over raw OAuth bodies. Remove low-level exception causes that contain secrets. Test errors, `repr`, tracebacks, callback failures, saved examples and reports with sentinel secrets. Do not log prompts, tool outputs or tokens inside the package.

Opaque profiles are an API separation mechanism, not a sandbox against arbitrary code running as the same OS user. agentSpell/ATL2 must keep their account manager and credential directory outside model-visible tool inputs and filesystem grants.

## 🟩 7. Implementation sequence and changed artifacts

### 7.1 Dependencies

Keep `project.dependencies=[]`. Add `chatgpt` with maintained Python packages for the three distinct jobs: `oauthlib` for OAuth request/response handling, `PyJWT[crypto]` for signed-token validation, and `keyring` with its supported Linux Secret Service dependency. Reuse existing HTTP transport rather than adding another general HTTP client or the OpenAI SDK solely for this adapter. These packages' documented capabilities support this design; the exact chosen versions still need installation/testing on Python 3.10 and 3.13. [P1–P3]

Choose and document tested compatible bounds during implementation; record exact direct/transitive versions in candidate evidence. Verify the required HTTP loopback callback works without a global OAuth insecure-transport switch. Use a narrowly scoped loopback callback parser if necessary; remote OAuth endpoints remain HTTPS. Do not copy SDK/sample code with incompatible license terms into the MIT distribution.

### 7.2 Small vertical slices

1. Add kind/profile structure, the optional import boundary, pure settings checks and failing-before-I/O tests.
2. Add the dedicated Responses builder and synthetic installed-wheel plain/tool round trips. Prove forced streaming, namespace, strict setting, replay and no fallback before adding persistence.
3. Add OAuth transactions and signed synthetic-token validation; then secure/session storage, locks, renewal and sign-out.
4. Complete discovery, safe diagnostics and owner-facing Python exercise; run the full offline suite and installed base/extra checks.
5. Perform authorized component live acceptance on Linux, then WSL2. Fix confirmed defects before claiming qualification. Prepare the release handoff and downstream binding notes.

No feature branch or code changes are created by writing this specification. During a later authorized ADP implementation, use an isolated working copy/task branch if needed, integrate only approved changes into `devel`, and commit/push according to the owner's standing instruction. This repository's release process requires a `devel` to `main` PR. Do not merge it without separate release authority.

### 7.3 Artifact map

| Artifact | Expected change |
|---|---|
| `modelspell/_types.py`, `_complete.py`, `_tools.py`, `_discovery.py` | Add endpoint binding and plan-specific dispatch/preflight/discovery; preserve old paths. |
| `modelspell/chatgpt.py` and small private helpers as needed | Public auth contract, optional dependencies, state, credential lifecycle and safe diagnostics. |
| `modelspell/_routes/chatgpt_plan.py` | Dedicated request construction and strict plan completion behavior; reuse compatible parsers/helpers. |
| `_http.py`, existing route helpers, `errors.py` only as needed | Narrow shared support for safe redaction/cancellation; no generic provider refactor. |
| `pyproject.toml`, `modelspell/_version.py` | Optional extra; version set to `0.4.2` at implementation. |
| `tests/test_chatgpt_*.py`, synthetic fixtures | Offline criteria below, using fake transport/keyring and synthetic signing keys. |
| `tests/test_package.py`, package smoke tooling | Keep base dependency/side-effect guards; add explicit optional boundary and installed-extra coverage. |
| `.github/workflows/tests.yml` | Retain all existing jobs; require additional offline extra tests on Ubuntu Python 3.10/3.13. No live credentials. |
| `examples/chatgpt_plan.py` | Minimal public Python login/status/models/plain/tool/stop/sign-out exercise; no duplicated auth or agent engine. |
| `docs/modelspell_0.4.2_chatgpt_plan_spec_v1.1.md` | Commit the approved complete specification during implementation; link its precedence from v9. |
| `README.md`, `DEVEL.md`, `.clinerules` if needed, design history | Installation, public interface, new narrow invariant exceptions, platform modes, test/release commands and limitations. |
| `NEWS.md`, `tests/fixtures/README.md` | New-version user-visible notes; dated fixture/live provenance with unavailable coverage explicit. |

Do not delete old specs, providers, UI or tests. No obsolete files require deletion. Keep released NEWS sections unchanged; each new bullet is at most 20 words. A sufficient entry is: “Added optional ChatGPT sign-in, account-scoped sessions and subscription-backed text and function-tool responses.”

## 🟩 8. Observable acceptance

Only two testing categories apply: **offline** and **live**. Installed-wheel checks are offline artifact checks, not another certification category. Test the real public entry points and the built package. Fixtures must be explicitly synthetic; do not imply they were captured from a live account.

### 8.1 Offline acceptance

| ID | Exercise | Required observation |
|---|---|---|
| A01 | Clean base-wheel install without the extra; import and legacy calls against existing fakes. | No optional dependency required or imported; no import-time disk/keyring/browser/network effects; current provider regressions pass. |
| A02 | Install the same wheel with the extra on supported Python versions; use fake auth/storage/Responses. | New public operations and a complete tool round trip work from the installed package, not a source checkout. Wheel metadata contains only conditional extra requirements. |
| A03 | Run all preflight APIs with extra packages absent, fake keyring/network configured to fail if touched, and unsupported options. | Correct deterministic errors; zero credential, environment and network access. Dispatch validates invalid transcript/settings before auth. |
| A04 | New and returning OAuth attempts, port changes, failed browser opening, denial/cancel/timeout and replayed callbacks. | Correct request fields and stable callback path; issued client persisted before exchange; pending attempts cannot activate after completion/cancel. |
| A05 | Signed synthetic identities with bad signature/issuer/audience/expiry/nonce/subject; duplicated callback fields and changed client IDs. | Rejected without replacing an existing account; no inference. No TLS or identity-validation bypass. |
| A06 | Identity-only grant, later explicit consent and reduced refresh grant. | Sign-in and plan states remain separate; no discovery/inference until required grant exists; no consent loop on normal login. |
| A07 | Two same-email registrations; switching, reauthorization and wrong-profile handles. | Separate credentials/models/status; no silent active-account change or cross-registration token combination. |
| A08 | Qualified fake secure backend, unavailable/locked/plaintext backends and explicit session mode. | Secure mode fails safely when unavailable; session mode writes no secrets; restart cannot reuse session-only credentials. |
| A09 | Thread and process contention on one expiring persistent profile. | One successful rotation, all waiters use committed successor; refreshed scope/expiry take effect. Different profiles do not share locks or tokens. |
| A10 | Crash/ambiguity at token exchange, validation/storage failure, cancellation during rotation, sign-out/refresh race. | No stale rotating-token replay, token leakage or session resurrection; safe reauthorization/recovery state. Cleanup never sends inference after Stop. |
| A11 | Sign-out success, already-revoked token, network failure and another registration remaining signed in. From a usable persistent profile, inject deletion failure after durable invalidation, then restore backend and instantiate another manager/restart; repeat with invalidation persistence also failing. Exercise explicit cleanup retry, reauthorization and bounded locked-store failure. | Successful deletion or verified absence required for `local_cleared=True`; deletion failure returns false regardless of remote result. With durable invalidation, restart refuses surviving credentials and cleanup precedes reauthorization. With both failures, `restart_safe=False`, incomplete sign-out is explicit and current manager remains fenced. No late mutation of newer credentials; metadata retained and unrelated registration unaffected. |
| A12 | Actual plan discovery parser with hidden, duplicate, malformed and empty model rows. | Profile authorization, correct slug/name, stable service ordering, truthful unknown capabilities, no legacy sorting change. |
| A13 | Capture plain and tool request bytes with and without callbacks and system messages. | Fixed official destination, bearer from selected profile, mandatory streaming/storage flags, developer-message mapping and no forbidden settings or credential data in the body. |
| A14 | Named unsupported settings, nonempty `extra`, API keys/headers/base-URL overrides, positive retry counts and redirects. | Refusal before dispatch; no alternate destination and no credential-bearing redirect. No unrestricted public mock-host override is introduced. |
| A15 | Namespaced function request and two-turn response, optional schema fields, exact numeric values, encrypted reasoning and assistant phase. | `strict:false`, original schema/name/call ID, intact frozen native replay and exact tool-output matching. ModelSpell never executes a tool. |
| A16 | Conflicting call IDs, wrong namespace, unknown name, partial calls, missing/duplicate tool outputs and cross-profile/epoch replay. | No executable unclean call; invalid continuation fails before inference. Same-profile token refresh preserves valid continuation. |
| A17 | Terminal-only output, deltas, mixed output (one part streamed and another terminal-only), held-open socket, missing terminal, mismatched status, failed/incomplete response and quota after partial text. Exercise plain and tool parsing, and equivalent supported reasoning summaries where relevant. | Completed event/state required; complete ordered result text with exactly-once callback delivery including mixed output; close at terminal; every failure stays a failure with no replayable partial turn. |
| A18 | Cancellation before auth, while waiting for a refresh lock, before first inference byte, midstream and after terminal commit. | Existing inference `sent`/partial rules; prompt Stop where cancellation is feasible; no post-Stop inference or duplicate action. |
| A19 | HTTP and SSE auth/policy/quota/model errors; unknown codes; temporary infrastructure failures. | Safe distinguishable failure metadata; no retries or fallback; unaffected credentials retained. |
| A20 | Sentinel tokens/codes/verifiers/hints in all error paths, HTTP bodies, callbacks, repr and tracebacks. | No sentinel secret escapes; redact before truncation; no prompt/tool-body logging. |
| A21 | Full existing offline suite, package snapshots, release-workflow tests and committed-wheel smoke. | Existing contracts remain green; intentional public additions are documented; base and optional installation paths both checked. |

Use private test seams to replace trusted transports and credential backends. Do not make a production `base_url`, JWKS override, insecure-token switch or token getter to simplify tests. Use real loopback listeners and generated signing keys where they materially exercise callback and validation behavior. Cross-process rotation tests must use separate processes, not merely threads.

Preserve the CI matrix: Ubuntu Python 3.10/3.13, Intel macOS Python 3.10 and ARM macOS Python 3.13. The Linux extra path must be required, not silently skipped because optional dependencies were not installed. Leave legacy base checks running without the extra as well. CI receives no ChatGPT credentials, OAuth session, OpenAI API key or OpenRouter key; dependency installation is not live inference.

### 8.2 Live component acceptance

Run only after authorization to use the owner's account, using non-sensitive synthetic inputs. For each intended platform, install the same checksummed committed 0.4.2 candidate and record exact dependencies. API keys must be absent. Start with a fresh test profile/credential state; do not delete the owner's normal credentials.

| ID | Exercise | Required evidence |
|---|---|---|
| L01 | Browser sign-in and consent; native Linux, then Windows browser returning to WSL2. | Correct registration/account selected, callback completed and separate identity/plan status. Manual URL opening is an allowed fallback; binding publicly or disabling security is not. |
| L02 | Retrieve catalog; explicitly select a listed model; make a plain request with no callbacks. | Actual catalog and `response.completed`; normalized answer/usage where reported; no API-key billing path. |
| L03 | One read-only `read_evidence` function plus caller-supplied output; ask for a small JSON answer. | Completed first turn, correct function/call ID, supplied evidence reflected in completed second turn, local harness verifies JSON shape. This verifies transport, not a new modelSpell schema validator. |
| L04 | Repeat with callbacks; exercise Stop on an in-progress request where practical. | Text/terminal behavior and truthful cancellation result. Do not call a race that already completed a cancellation pass. |
| L05 | Restart using secure mode; later exercise actual renewal when service timing permits; sign out and sign in again. | Session reuse and renewal if observed; separate not-run status when renewal timing prevents observation; sign-out state and remote confirmation. Session mode correctly requires fresh login. |
| L06 | Record all outcomes by platform/storage mode. | Commit, wheel SHA-256, Python/OS/WSL version, dependency versions, storage backend, selected model, route, tool outcome, completion/cancellation status and sanitized error codes. No tokens or account identifiers. |

Do not deliberately consume the allowance to prove quota handling; offline fault tests cover it. A single real account cannot prove cross-account isolation, which must be covered deterministically; add a live second-account check only if available and authorized. Missing hosts, secure stores, grant or provider availability are recorded as blocked/not run, never passed.

### 8.3 Downstream acceptance preserved from the proposal

The later agentSpell/ATL2 work must use this version-pinned binding in its existing bounded run loop, reject it during `local_only` preflight before context transfer, keep profiles out of exported definitions/tools/reports, and preserve its `self` regressions. It must perform the proposal's real configuration assignment, read-only evidence call, structured answer, application restart and independent setting readback on Linux and WSL2 using the same candidate. These are downstream integration outcomes, not implementation in this repository or an added modelSpell publication prerequisite. [B7, supplied proposal pp. 1–3]

## 🟥 9. Threats, compatibility and rollback

### 9.1 Protected assets and required safe failures

| Asset/boundary | Failure | Required control and safe outcome |
|---|---|---|
| Account and workspace | Callback/profile swap | Validate transaction and identity; no replacement or inference on mismatch. |
| Plan credentials | Redirect, configurable host, leaked error or insecure keyring | Fixed destinations, restricted storage, safe errors; fail before disclosure. |
| Rotating session | Concurrent refresh/crash/sign-out race | Shared lock, committed generation, uncertain-renewal state; reauthorize instead of stale replay. |
| Prompt/tool context | Wrong account, privacy policy or hidden fallback | Immutable profile binding; downstream cloud preflight; never fall back. |
| Tool authority | Partial stream or duplicated continuation | Clean completed turn and call IDs; caller executes/validates; no automatic replay. |
| Billing expectation | Exhausted allowance | Stop and report; never switch to API billing. Provider-authorized plan/credit settings remain the owner's OpenAI account settings. |
| Existing installations | Optional imports or changed common parser | Isolated extra, targeted shared changes, old-provider regressions and clean base install. |

What must never happen: token disclosure to a caller-selected destination; inference without plan permission; credentials from one registration combined with another; resurrection of a successfully signed-out or durably invalidated session; executable incomplete tool calls; silent ignored output limits; or a paid-provider fallback.

`store:false` is a route request setting, not a universal no-retention/ZDR guarantee. No private clinical data is needed for qualification. The library cannot contain arbitrary malicious same-user code or undo a request already accepted by the provider.

### 9.2 Compatibility and rollback

No existing modelSpell data migration is needed because 0.4.1 has no profile store. Use a new versioned, caller-scoped metadata schema and OS-keyring namespace. Never modify OpenRouter keys, LM Studio configuration, another app's credential files or browser login data.

Before release, rollback is to remove the new binding and reinstall the previously qualified 0.4.1 wheel. Existing routes remain usable. Sign out/revoke the new registration using 0.4.2 or ChatGPT settings if it is no longer needed; uninstalling/downgrading Python packages does not revoke credentials. Do not restore old refresh-token backups, which may already be rotated. Keep registration/host metadata available for deliberate reauthorization.

After publication, fixes follow normal `devel` commits and a new release version when shipped bytes change. Never replace a published wheel or move a tag. Code rollback cannot undo plan usage, remote inference or an action performed by a downstream caller.

## 🟩 10. Version, release and handoff

The sole package version source remains `modelspell/_version.py`; set it to `0.4.2` only during implementation. Keep Python >=3.10 and the restrictive wheel/sdist contents. The optional auth code may ship in the wheel, but its dependencies must not become unconditional requirements. Preserve the existing no-import-side-effects guarantees.

Existing maintenance commands remain:

```bash
.venv/bin/python -m pytest -m 'not live'
.venv/bin/python scripts/build_release.py --smoke
```

Add a documented required installed-extra smoke exercise to the existing build/test path. It must create a clean environment for the actual built wheel plus resolved extra, drive synthetic auth/discovery/tool transport, and establish package provenance. Keep the ordinary smoke usable without the extra. Document the final concrete command in `DEVEL.md`; do not create a separate publication service.

`build_release.py` builds a committed tree and ignores uncommitted edits. Record the source commit and exact wheel digest used for live work. The release workflow rebuilds on `main`; do not call the published wheel identical to a locally tested wheel without comparing hashes. If bytes differ, retain source/dependency provenance and repeat affected exact-artifact checks before claiming exact-wheel qualification. Do not imply a changed artifact inherited every live check automatically.

The implementation handoff must include:

- Approved spec revision and baseline/end commits; changed files; intentional public-contract changes; no obsolete-file deletion unless later justified.
- Offline results, installed base/extra evidence, actual live outcomes by platform and any skipped/blocked coverage.
- Exact candidate wheel/dependency provenance, account-store mode, sanitized recovery findings, and remaining downstream integration work.
- A release PR from `devel` to `main`, with the version, concise test evidence and limitations, when the later implementation/release request authorizes that repository step.

Preserve repository policy: known modelSpell functionality defects block release; unavailable external coverage is explicitly untested/blocked. Offline success alone cannot justify a “live verified” claim. A release with incomplete live platform coverage must accurately state that limitation; owner release authority does not turn missing evidence into a pass. No downstream certification or new named report is added to the release workflow. A merge to `main` triggers publication, so it remains a consequential release step. [B7]

## 🟨 11. Decisions embodied in this revision

The proposed defaults are concrete so review can assess the whole design. Approval of the exact revised spec should cover them together; no separate question is needed for routine implementation details.

| Decision | Proposed default / consequence |
|---|---|
| Extra and persistence exception | Keep base dependency-free; explicitly permit optional auth dependencies and caller-invoked storage. |
| Transport architecture | Direct Python protocol integration; no Node/Codex bridge. |
| Provider surface | One `chatgpt_plan` kind; text and caller function tools; no hosted tools or unrestricted `extra`. |
| Limits/recovery | Reject unsupported output caps and inference retries. Recovery after an ambiguous token rotation may require sign-in. |
| Account model | Caller-owned manager and explicit profile; registration/session-bound continuation. |
| Secure storage | Qualified Linux Secret Service, with explicitly selected session-only fallback. No automatic Windows credential bridge. |
| Platform claims | Linux and WSL2 require their own live evidence; legacy macOS remains tested but new plan support is not claimed there. |
| Downstream work | agentSpell UI/runner/privacy and ATL2 setting readback follow separately; modelSpell exposes the needed transport/auth contract. |

Revision disposition: R1 (material) accepted; §4.2, §5.5 and A11 now distinguish memory fencing, persistent deletion, durable invalidation and remote confirmation, including restart and explicit cleanup. O1 (optional) accepted as a focused §6.5/A17 fixture clarification. No other scope change. The exact v1.0 source hash matched the review (ffcac2f0db0276593d989a75c10756f07b1f67527f0974c88c2ffe9a87ca9860). Repository/protocol evidence is inherited from the completed review, not newly rerun during revision. No blocker was found to writing this specification. Implementation must stop and report a concrete blocker if the published protocol, dependency behavior, credential-store guarantees or actual repository has materially changed; it must not substitute an undocumented token route or weaken verification to finish.

## 🟦 12. Sources and evidence locators

Repository links are pinned to the inspected commit. Supplied PDFs and the AgentWiz 101 plan are owner-provided project sources, not claims of implemented behavior.

- **[B1]** [Endpoint/data types](https://github.com/alexchwong/modelSpell/blob/2371aec9125b5cbf4085deb8943ab749fbd2ee25/modelspell/_types.py), especially `Endpoint`, `Result` and `ModelInfo`.
- **[B2]** [Completion/preflight/dispatch](https://github.com/alexchwong/modelSpell/blob/2371aec9125b5cbf4085deb8943ab749fbd2ee25/modelspell/_complete.py), especially `_route`, `_post`, `check_completion`, `complete`.
- **[B3]** [Tool types, identity and continuation](https://github.com/alexchwong/modelSpell/blob/2371aec9125b5cbf4085deb8943ab749fbd2ee25/modelspell/_tools.py), especially `ToolTurn`, `_identity`, `_entries`, `complete_with_tools`.
- **[B4]** [Existing Responses route](https://github.com/alexchwong/modelSpell/blob/2371aec9125b5cbf4085deb8943ab749fbd2ee25/modelspell/_routes/responses.py).
- **[B5]** [HTTP transport/errors](https://github.com/alexchwong/modelSpell/blob/2371aec9125b5cbf4085deb8943ab749fbd2ee25/modelspell/_http.py), especially `Call` and no-redirect/watched transport.
- **[B6]** [Package contract tests](https://github.com/alexchwong/modelSpell/blob/2371aec9125b5cbf4085deb8943ab749fbd2ee25/tests/test_package.py), K1/K2/K3/K5/K7; [packaging](https://github.com/alexchwong/modelSpell/blob/2371aec9125b5cbf4085deb8943ab749fbd2ee25/pyproject.toml).
- **[B7]** [Developer/release rules](https://github.com/alexchwong/modelSpell/blob/2371aec9125b5cbf4085deb8943ab749fbd2ee25/DEVEL.md), Library invariants and Branches and releases; [.clinerules](https://github.com/alexchwong/modelSpell/blob/2371aec9125b5cbf4085deb8943ab749fbd2ee25/.clinerules); [release builder](https://github.com/alexchwong/modelSpell/blob/2371aec9125b5cbf4085deb8943ab749fbd2ee25/scripts/build_release.py).
- **[B8]** [Behavioral spec v9](https://github.com/alexchwong/modelSpell/blob/2371aec9125b5cbf4085deb8943ab749fbd2ee25/docs/modelspell_v1_spec_v9.md), with the 0.4.1 idle-timeout addition.
- **[O1]** [OpenAI: OSS/local overview and client/host identity](https://developers.openai.com/siwc/token-sharing-open-source).
- **[O2]** [OpenAI: registration and sign-in](https://developers.openai.com/siwc/token-sharing-open-source/sign-in).
- **[O3]** [OpenAI: accounts, sessions and revocation](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions).
- **[O4]** [OpenAI: preview limitations](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations).
- **[O5]** [OpenAI: token reference](https://developers.openai.com/siwc/token-sharing-open-source/token-reference).
- **[O6]** [OpenAI: errors and recovery](https://developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery).
- **[O7]** [OpenAI: OIDC validation guidance](https://developers.openai.com/siwc/website). Only validation patterns apply; the OSS flow remains a public client without a secret.
- **[O8]** [OpenAI: account models and inference](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference).
- **[O9]** [OpenAI: function namespaces and strict mode](https://developers.openai.com/api/docs/guides/function-calling).
- **[O10]** [OpenAI: reasoning and stateless continuation](https://developers.openai.com/api/docs/guides/reasoning).
- **[P1]** [OAuthLib authorization-code client](https://oauthlib.readthedocs.io/en/latest/oauth2/clients/webapplicationclient.html).
- **[P2]** [PyJWT cryptographic dependencies](https://pyjwt.readthedocs.io/en/stable/installation.html).
- **[P3]** [keyring supported backends and Linux requirements](https://keyring.readthedocs.io/en/stable/).
- **[U1]** Supplied *ChatGPT subscription support* proposal, 11 December 2026, pp. 1–3: modelSpell/agentSpell ownership, optional Python integration, Linux/WSL2 and downstream trials.
- **[U2]** Supplied *AI Development Playbook v1.2.1*, pp. 6–10: risky specification, review/approval, real acceptance, release and handoff.
- **[U3]** Supplied `AgentWiz_101_clean_slate_plan_v1.0.md.txt`, sections 1–4: one responsibility per layer and cloud/local privacy boundaries. Its AgentWiz Git transition does not apply to modelSpell.

## 🟥 13. Risks and limitations

This is a repository-grounded specification with a passing 0.4.1 offline baseline. The new route, dependency combination, OAuth lifecycle and secure store have not been implemented or tested live. Preview behavior, account eligibility and available models can change. Linux and WSL2 may have different browser/network/keyring behavior; a session-only trial cannot establish persistent-login support. The preview offers no requested output-token cap under this design. Final agent JSON validation, `local_only` enforcement and app-setting readback remain downstream obligations.

## 🟨 Recommended next step

**Prerequisite:** Owner approval of this exact v1.1. No further full specification review is required unless a material new risk is identified.

**Command after approval:** `ADP IMPLEMENT SPEC: Implement modelSpell 0.4.2 ChatGPT Plan ADP Spec v1.1 on devel; follow the specified acceptance and release handoff.`

**Intelligence:** Deep, because OAuth persistence, cancellation and concurrency require careful implementation and verification. Independent implementation audit follows; no live or publication claim until applicable gates are met.
