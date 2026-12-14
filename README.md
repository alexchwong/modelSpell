# modelSpell

A small, dependency-free Python (≥ 3.10) library that calls language models on **LM Studio**, **OpenRouter** and generic **OpenAI-compatible** servers and returns answer, reasoning, token usage and (OpenRouter only) cost in one normalised `Result`.

The distribution is named `modelSpell`; the import name is `modelspell`.

modelSpell is a **controlled adaptation** of the completion client in [NEL](https://github.com/alexchwong/ngs_evidence_layer) (`devel` @ `7075a47`, `workflows/proforma_v1/model_client.py`), not a verbatim extraction. Behaviour that intentionally differs from NEL is listed under [Deviations from NEL](#deviations-from-nel).

## Install

Install from a [GitHub release](https://github.com/alexchwong/modelSpell/releases). Choose the version you want and copy the exact URL-and-SHA-256-pinned requirement from its **Install** notes into your downstream `pyproject.toml` or requirements file. Each release attaches one wheel.

The wheel contains only the library. The **base install has no runtime dependencies** and needs no build step. LM Studio, OpenRouter and OpenAI-compatible API-key calls use the base install. The optional `chatgpt` extra installs the authentication and credential-storage dependencies for [ChatGPT subscription sign-in](#chatgpt-plan-optional). The extra is about **how you sign in**, not which model you select: calling GPT through an API key does not require it.

**For downstream apps:** If subscription sign-in is a standard feature, change `modelSpell @ …` to `modelSpell[chatgpt] @ …` in your app's `[project].dependencies` entry, keeping the release wheel URL and SHA-256 pin unchanged. Your users then get the dependencies when they install your app normally. If the feature is optional, keep the base requirement in `[project].dependencies` and put the same pinned requirement with `[chatgpt]` in your app's `[project.optional-dependencies].chatgpt` list; users opt in by installing `your-app[chatgpt]`. Importing `modelspell.chatgpt` does not check for the extra. If the required auth libraries are missing, starting sign-in raises a `ConfigError` with install instructions; modelSpell never installs dependencies at runtime. See the [downstream integration guide](docs/dependency_integration.md) for setup, sign-in, and example code.

Releases are the supported install channel; installing from an arbitrary commit is unsupported for downstream use. `modelspell.__version__` reports the installed version. Licensed under MIT (`LICENSE`).

Development and release procedures are in [`DEVEL.md`](DEVEL.md). For manual testing, start with [Owner checks](DEVEL.md#owner-checks) for the developer UI or live pytest battery, or [ChatGPT plan live acceptance](DEVEL.md#chatgpt-plan-live-acceptance-042-l01l06) for subscription sign-in and Codex/GPT model selection.

## Public API

```python
from modelspell import (
    complete, complete_with_tools, list_models, list_providers, supported_settings, check_settings,
    check_completion, check_tool_request, choose_provider,
    ProviderSelection, ProviderSelectionError,
    Endpoint, Message, Result, Usage, ModelInfo, ProviderInfo, Pricing,
    ToolDefinition, ToolCall, ToolTurn, ToolOutput, RetryEvent, CancelHandle,
    ModelSpellError, ConfigError, UnsupportedSetting, UnsupportedOperation,
    AuthError, ConnectError, RequestTimeout, BackendError, ResponseFormatError, Cancelled,
)
```

- `Endpoint(kind, base_url=None, api_key=None, api_key_env=None, headers=None, profile=None)` — `kind` is `"lmstudio"`, `"openrouter"`, `"openai_compat"` or (0.4.2) `"chatgpt_plan"`; `profile` is only for `chatgpt_plan` (see [ChatGPT plan](#chatgpt-plan-optional)). `base_url` is the OpenAI-compatible root **including `/v1`** (defaults: `http://localhost:1234/v1`, `https://openrouter.ai/api/v1`; required for `openai_compat`). OpenRouter's `api_key_env` defaults to `OPENROUTER_API_KEY`.
- `complete(endpoint, model: str | ModelInfo, input, *, reasoning=None, max_tokens=None, temperature=None, top_p=None, top_k=None, min_p=None, repetition_penalty=None, presence_penalty=None, frequency_penalty=None, seed=None, stop=None, provider=None, extra=None, timeout=900.0, on_text=None, on_reasoning=None, cancel=None, rate_limit_retries=0, max_retry_wait=30.0, on_retry=None, idle_timeout=None) -> Result` — `input` is a string or a list of `Message` / `{"role", "content"}` dicts. Generation settings and `provider` set to `None` are omitted. Supported zero values are sent. Passing either callback streams the response; the returned `Result` is the same either way. The sampling arguments are described under [Generation settings](#generation-settings).
- `check_completion(endpoint, model, *, <generation settings>, provider=None, timeout=900.0, rate_limit_retries=0, max_retry_wait=30.0, idle_timeout=None) -> None` — offline preflight for ordinary completions.
- `complete_with_tools(endpoint, model, input, *, tools, ...) -> ToolTurn` and `check_tool_request(kind, *, tools, ...) -> None` — client-executed function calling; see [Tool calling](#tool-calling).
- `choose_provider(endpoint, model, ...)` — resolve an OpenRouter routing policy and return its selection evidence. See [OpenRouter provider selection](#openrouter-provider-selection).
- `rate_limit_retries`, `max_retry_wait`, `on_retry` — opt-in recovery from HTTP 429 on both completion functions; see [HTTP 429 recovery](#http-429-recovery).
- `CancelHandle()` — pass it as `complete(..., cancel=handle)` and call `handle.cancel()` from any thread to end the call at any stage; see [Cancellation](#cancellation).
- `supported_settings(kind, reasoning=None) -> frozenset[str]` and `check_settings(kind, *, reasoning=None, max_tokens=None, …, provider=None) -> None` — pure helpers for the generation settings; see below.
- `list_models(endpoint, *, timeout=15.0) -> list[ModelInfo]` (all kinds) and `list_providers(endpoint, "author/slug", *, timeout=15.0) -> list[ProviderInfo]` (OpenRouter only). No caching.

`complete()` never raises because the answer is empty or truncated: check `Result.text` and `Result.truncated`.

### Route table

| `kind` | `reasoning` | `Result.transport` | URL |
|---|---|---|---|
| `lmstudio` | `None`, `low`, `medium`, `high` | `responses` | `{base_url}/responses` |
| `lmstudio` | `off` | `lmstudio_native` | `{base_url minus /v1}/api/v1/chat` |
| `openrouter` | any | `chat_completions` | `{base_url}/chat/completions` (`off` → `{"effort": "none"}`) |
| `openai_compat` | `None` only | `chat_completions` | `{base_url}/chat/completions` |
| `chatgpt_plan` | `None`, `low`, `medium`, `high` | `responses` | `https://api.openai.com/v1/responses` (fixed; always streamed on the wire) |

One `complete()` call makes exactly one HTTP request by default: no retries unless you opt in to [HTTP 429 recovery](#http-429-recovery), no route fallback, no streaming→non-streaming fallback. `reasoning` on `openai_compat`, `provider` on non-OpenRouter kinds, and any sampling argument a route does not send raise `UnsupportedSetting`.

Minimum LM Studio versions: **0.3.29** for `/v1/responses`; **0.4.0** for `reasoning="off"` and for `list_models`.

### Generation settings

The *generation settings* are `reasoning`, `max_tokens`, `temperature`, `provider` and eight sampling arguments: `top_p`, `top_k`, `min_p`, `repetition_penalty`, `presence_penalty`, `frequency_penalty`, `seed` and `stop`. modelSpell sends each one under the field name of the route the request takes. **Supported** below means *modelSpell sends it on that route*, nothing more.

| Argument | OpenRouter | LM Studio native (`reasoning="off"`) | LM Studio Responses (other reasoning) | `openai_compat` |
|---|---|---|---|---|
| `reasoning` | `{"effort": …}` (`off` → `none`) | `"off"` | `{"effort": …}` | — |
| `temperature` | `temperature` (≤ 2) | `temperature` (≤ 1) | `temperature` | `temperature` |
| `max_tokens` | `max_tokens` | `max_output_tokens` | `max_output_tokens` | `max_tokens` |
| `top_p` | `top_p` | `top_p` | `top_p` (0.2.1) | `top_p` |
| `top_k` | `top_k` | `top_k` | — | `top_k` (extension) |
| `min_p` | `min_p` | `min_p` | — | `min_p` (extension) |
| `repetition_penalty` | `repetition_penalty` (≤ 2) | `repeat_penalty` | — | — |
| `presence_penalty` | `presence_penalty` (−2 to 2) | — | — | `presence_penalty` |
| `frequency_penalty` | `frequency_penalty` (−2 to 2) | — | — | `frequency_penalty` |
| `seed` | `seed` | — | — | `seed` |
| `stop` | `stop` (array) | — | — | `stop` (array) |
| `provider` | `provider` (normalized JSON) | — | — | — |

The table shows what modelSpell **sends**, not what a server applies.

Ranges in brackets are the backend's documented limits for that route and are checked before sending. Every route also checks each setting's meaning: `top_p` and `min_p` in [0, 1]; `top_k` an `int` ≥ 0; `temperature` and `repetition_penalty` ≥ 0; `seed` any `int` (no range: llama-server uses −1 for random); `stop` a non-empty list or tuple of non-empty strings (a bare string is refused); every number finite (no `inf`/`nan`), and `bool` is never a number.

**Verification status.** The table comes from each backend's documentation (checked 27–28 October 2026). The live compatibility check V2 checks only that a backend **accepts** each setting. It was run on 27–28 October 2026 against OpenRouter, LM Studio (both routes) and llama-server, and accepted every supported setting. For 0.2.1 it was run again on 29 October 2026 with `qwen3-coder-next` and `qwen3.8-27b`: LM Studio accepted `top_p` on the Responses route, and the native route with `reasoning="off"` and a `ModelInfo` for both models. No route's settings are verified to be *applied*, and modelSpell never claims they are. One model restriction is recorded: LM Studio refuses `reasoning="off"` sent with a string model id for a model that exposes no reasoning configuration; pass its `ModelInfo` instead (above). Details and history: `tests/fixtures/README.md`.

**Unsupported means refused, not dropped.** A non-`None` setting that the route does not send raises `UnsupportedSetting` before any network I/O, naming the setting and the route. modelSpell never accepts a setting and silently leaves it out.

**LM Studio sampling by route.** On the Responses route (reasoning `None`, `low`, `medium` or `high`), modelSpell sends `temperature`, `max_tokens` and, from 0.2.1, `top_p`. These are the generation settings OpenAI's Responses reference defines, and LM Studio's Responses page refers to that reference for the fields it does not list. Setting `reasoning="off"` (the native route) additionally exposes `top_k`, `min_p` and `repetition_penalty`. Neither LM Studio route sends `seed`, `stop`, `presence_penalty` or `frequency_penalty`.

From 0.2.1, pass a `ModelInfo` already returned by `list_models()` for the same endpoint. If it has no reasoning options, the native request omits `reasoning`: there is nothing to turn off. modelSpell sends its `id` and never discovers or caches capabilities inside `complete()`.

```python
info = next(m for m in list_models(endpoint) if m.id == "qwen3-coder-next")
complete(endpoint, info, prompt, reasoning="off", top_k=20)   # no reasoning field is sent for this model
```

With a string model, `reasoning="off"` still sends the field, and LM Studio refuses it for a model that exposes no reasoning configuration. Non-empty options, even `("on",)`, still send `"reasoning": "off"`; the server decides whether to accept it. Passing a discovery entry from another endpoint is the caller's error and is not detected.

**The other seven fields on the Responses route** are refused as named arguments. LM Studio accepts them through `extra`, but it also accepts a made-up field, so acceptance shows nothing. OpenAI's Responses reference does not define them. If you send them through `extra`, do not assume they are applied.

**`openai_compat`.** `top_p`, `presence_penalty`, `frequency_penalty`, `seed` and `stop` are part of the standard Chat Completions shape. `top_k` and `min_p` are **extensions** (llama-server and vLLM use these names); a server that does not know them may refuse or ignore them. `repetition_penalty` is **not sent** on `openai_compat`, because servers disagree on its name (llama-server `repeat_penalty`, vLLM `repetition_penalty`); pass the right name through `extra` if you know your server.

**Sent is not applied.** modelSpell guarantees only that a supported setting is *sent* under the right name. Whether it is applied depends on the backend, the model and, on OpenRouter, the provider:
- On OpenRouter, a provider that does not support a parameter ignores it by default, with no error, even with a pinned provider and `allow_fallbacks: false`. Adding `"require_parameters": True` to `provider=` makes OpenRouter route only to providers that *declare* support for every parameter in the request. That establishes declared support, not proof that every sampler changes every model's output. Ordinary completion sends only the fields supplied in the typed policy.
- On `openai_compat`, a server that does not know a field may refuse or ignore it.
- On LM Studio's native route, behaviour for a model that cannot use a setting is undocumented.
- On LM Studio's Responses route, LM Studio accepts fields without error whether or not it uses them, so neither acceptance nor modelSpell's support says a setting is applied.

Nothing modelSpell returns claims a setting was applied.

**Ordinary OpenRouter policy.** Typed `provider` accepts nested string-keyed mappings and list or tuple arrays. modelSpell takes a detached copy, preserves field order and values, and converts finite `Decimal` values to floats at standard JSON precision. Cycles, non-string keys, unsupported values and numeric subclasses, non-finite numbers and values the standard JSON encoder cannot represent raise `ConfigError`. An explicit empty mapping sends `{}`. Tool calls made directly use their exact encoder and retain finite `Decimal` values, including values outside the float range.

### Offline preflight

The three preflights run without credential lookup, environment access, discovery or network I/O. Server acceptance and model-specific requirements remain runtime concerns.

- `supported_settings(kind, reasoning)` returns the names modelSpell sends on the route for that `kind` and `reasoning`, e.g. `supported_settings("lmstudio", "off")` → `{"reasoning", "max_tokens", "temperature", "top_p", "top_k", "min_p", "repetition_penalty"}`. It says nothing about what a model or provider applies.
- `check_settings(kind, ...)` checks the route, generation values and typed provider JSON for an ordinary completion when only the endpoint kind is available.
- `check_completion(endpoint, model, ...)` checks the endpoint and model ID, then the route, generation settings and typed provider JSON, then timeout and retry bounds. An unknown keyword raises `ConfigError` first. With several invalid arguments, `complete()` reports typed configuration failures before call-time checks of `extra`, callbacks, cancellation and input, followed by credential lookup.
- `check_tool_request(kind, ...)` checks the route, generation settings, tool definitions, provider pin and retry bounds. `complete_with_tools()` also checks timeout and the transcript at call time.

Use `check_completion()` to refuse an invalid resolved request before starting a streamed response.

```python
from modelspell import ConfigError, UnsupportedSetting, check_completion, complete

def handle(endpoint, model, prompt, settings, respond):
    try:
        check_completion(endpoint, model, **settings)
    except (ConfigError, UnsupportedSetting) as exc:
        return respond.status(400, str(exc))
    stream = respond.start_stream(200)
    complete(endpoint, model, prompt, on_text=stream.write, **settings)
```

### Per-subtask configuration

There is no registry: pass different arguments per call.

```python
from modelspell import Endpoint, complete

LOCAL = Endpoint(kind="lmstudio")
CLOUD = Endpoint(kind="openrouter", api_key=key_from_ui)   # held in memory only

TASKS = {
    "extract": dict(endpoint=LOCAL, model="<lmstudio-model-key>", reasoning="off", max_tokens=4096,
                    top_k=20),                                  # top_k needs reasoning="off" on LM Studio
    "review":  dict(endpoint=CLOUD, model="<author>/<model>", reasoning="high", max_tokens=16384,
                    provider={"order": ["<provider-slug>"], "allow_fallbacks": False}),
}

def run(task: str, prompt: str):
    cfg = dict(TASKS[task])
    return complete(cfg.pop("endpoint"), cfg.pop("model"), prompt, **cfg)
```

See `examples/basic.py` for discovery, a streamed call with live reasoning, and a repair-style follow-up.

### Changes in 0.2.0 that can affect 0.1.0 callers

Both raise `ConfigError` before sending; nothing else changes for calls that use none of the new arguments (same URLs, equal JSON bodies):

1. **Non-finite numbers.** `temperature=float("inf")` now raises. In 0.1.0 it produced an invalid JSON body (`Infinity`); NaN was already refused.
2. **Documented `temperature` ranges.** Above 2 on OpenRouter, or above 1 on LM Studio's native route (`reasoning="off"`), now raises. Before, the backend decided.

## Tool calling

`complete_with_tools()` sends one model turn that offers a set of functions, and returns a `ToolTurn`. modelSpell never runs, authorises or schema-checks a call: you validate each call, dispatch it yourself and send back its result (or a validation error) under the original call ID.

```python
from modelspell import Message, ToolDefinition, ToolOutput, complete_with_tools

tools = [ToolDefinition("read_label", "Read the fixture label.", {
    "type": "object",
    "properties": {"key": {"type": "string"}},
    "required": ["key"],
    "additionalProperties": False,
})]
history = [Message("user", "Read the label for item 007.")]
turn = complete_with_tools(endpoint, model, history, tools=tools, cancel=stop)

# you have validated and authorised the one returned call
(call,) = turn.tool_calls
follow_up = complete_with_tools(
    endpoint, model, [*history, turn, ToolOutput(call.id, '{"label":"blue"}')],
    tools=tools, cancel=stop,
)
```

These are two separate model turns. Inspect `follow_up` for text, more calls or truncation.

- **Types.** `ToolDefinition(name, description, parameters)`: `name` matches `^[A-Za-z0-9_-]{1,64}$`; `parameters` is a JSON Schema object, validated and deep-copied into a read-only snapshot when the definition is made. Ints and finite `Decimal` values are sent with their exact digits; non-finite numbers, cycles, non-string keys and other types raise `ConfigError`. `ToolCall(id, name, arguments_json)` holds the provider's call ID, name and argument string **verbatim**, invalid JSON included. `ToolOutput(call_id, content)` is your non-empty text result.
- **`ToolTurn`.** `result` (the usual `Result`), `tool_calls`, `replay` (a read-only snapshot of exactly what will be sent back on continuation), `route_identity` and `clean`. A **clean** turn finished properly: its calls can be dispatched and the turn appended to history. A **diagnostic** turn (`clean is False`) — truncated, filtered or otherwise not cleanly finished — has `tool_calls == ()` and `replay is None` even if the backend sent complete-looking calls, and is refused if you append it. `ToolTurn` is made only by modelSpell; copies replay fine, pickling is not supported.
- **History.** Pass a list of `Message`s, `ToolTurn`s and `ToolOutput`s. Every call of a tool-call turn needs exactly one `ToolOutput` before the next message or request; they may be in any order and are sent in call order. Missing, duplicate, orphaned or unknown outputs raise `ConfigError` before anything is sent. `complete()` refuses `ToolTurn` and `ToolOutput` entries.
- **One route per conversation.** A turn replays only on the same kind, base URL, model, transport, reasoning setting and provider policy it came from; anything else raises `ConfigError`. Rotating the API key is fine.
- **Settings.** The named generation settings, `timeout`, `on_text` / `on_reasoning` (either enables streaming), `cancel` and the 429 options all work as in `complete()`. There is no `extra=`. Every request needs a non-empty `tools`; for a final-answer turn, resend the definitions with the outputs.
- **Preflight.** `check_tool_request(kind, *, tools, reasoning=None, provider=None, rate_limit_retries=0, max_retry_wait=30.0, <generation settings>)` runs the route, setting, tool, provider-pin and retry checks with no endpoint, key, transcript or network, and raises what `complete_with_tools()` would.
- **Stop.** Cancellation ends the call with `Cancelled` and exposes no calls. Check your own Stop again before dispatching and before the next request.

| Backend | Route | Notes |
|---|---|---|
| OpenRouter | Chat Completions | **Every tool request needs an explicit pin**: `provider={"order": ["<one slug>"], "allow_fallbacks": False}` (a base or qualified slug; `only`, if given, must be that slug; `ignore` must not exclude it). modelSpell adds `require_parameters: true` on a copy (an explicit `false` is refused). `reasoning_details` (else the reasoning text) is sent back on continuation. |
| LM Studio | `/v1/responses`, `store: false`, full output items replayed in order (opaque reasoning fields included) | `reasoning="off"` (the native route) is refused for tool turns. Ordinary text requests keep their old body. |
| llama-server (`openai_compat`) | Chat Completions | Depends on the server build, model and a tool-capable chat template. Reasoning is kept in `result` but not sent back. |

**Verification.** Synthetic fixtures cover the request and response formats, completed-turn rules and replay. Live verification applies to the backend, model and policy exercised in a passing tool round trip (VT). See the [live evidence record](tests/fixtures/README.md#tool-round-trips-vt-spec-v9-17--040). Discovery hints such as `ModelInfo.supports_tools` are advisory.

## HTTP 429 recovery

`complete()` and `complete_with_tools()` accept `rate_limit_retries` (an int from 0 to 3; default 0, one request), `max_retry_wait` (0 through 1,000,000 seconds, default 30.0) and `on_retry` (a callback, default `None`).

- Only an HTTP 429 status on the request itself is retried, before any output arrives. Every other failure — other statuses, malformed responses, timeouts, connection errors, an error inside a stream — is raised at once. When retries run out you get the last `BackendError(status=429)`.
- The wait before each retry is the larger of 1, 2, then 4 seconds and a valid `Retry-After`. If the next wait would take the total past `max_retry_wait`, the last 429 is raised at once, so `max_retry_wait=0` means no retries.
- Every attempt sends the same body to the same destination with the same routing policy and gets the full `timeout`. A run deadline is yours to enforce, through a `CancelHandle`, which also interrupts the wait.
- `on_retry` receives `RetryEvent(attempt, next_attempt, delay, status)` before each wait. The event reports a scheduled retry, which cancellation can stop before it is sent. Exceptions from the callback propagate and end the call.
- With paid-request budgets, reserve up to `1 + rate_limit_retries` attempts per call. A retry may recover a temporary admission failure; it says nothing about whether the limit is shared capacity or your account.

## ChatGPT plan (optional)

Since 0.4.2 a local application can use the owner's ChatGPT subscription through *Sign in with ChatGPT*, after the owner explicitly authorizes it in the browser. Install `modelSpell[chatgpt]` as described above. This route uses the signed-in profile, not an OpenAI API key. To try subscription sign-in from a checkout, see the [developer UI](DEVEL.md#developer-test-ui) or the [command-line acceptance walkthrough](DEVEL.md#chatgpt-plan-live-acceptance-042-l01l06).

In the developer UI, launch `python -m ui` and choose **ChatGPT subscription** in Model settings. A new setup preselects **Remember me on this device**. Sign in, choose a model and click **Save**. Reopening the UI with the same state directory restores the saved account and model while the authorization is usable. Verified reauthorization of the same registration can restore that choice. Sign-out ends this continuity.

| Mode | Credential storage |
|---|---|
| `file` · **Remember me on this device** | Owner-only plaintext files. Use a private local filesystem, including the Linux home filesystem on WSL2. |
| `secure` · **Remember me (Linux Secret Service required)** | Requires the Python clients, a Linux user session bus and an unlocked Secret Service collection. The developer UI enables this choice when the service and collection respond. Use **Retry storage** after setup or unlock. |
| `session` · **This session** | Process memory through mode changes. Exit clears credentials and saves no connection. Private registration metadata can remain. |

**File storage disclosure.** Programs running as you can read the unencrypted credentials. Backups can copy them. On WSL2, Windows apps using `\\wsl$` have the Linux distribution’s default-user permissions and can read that user’s credentials. Protect the directory and revoke access in ChatGPT usage settings if a copy may have escaped.

Python and the verification CLI default to `file` for fresh state. Use `storage="secure"` in Python or `--storage secure` in the CLI to require Linux Secret Service. An exact profile lookup uses its recorded mode. Untargeted calls can reuse directories with only file or only secure registrations. Mixed, session-only or initialized-but-empty state requires an explicit mode. Existing credentials stay in their original store.

**Sign in first, then select a model from that account's catalog.** Run this example in an interactive terminal with a fresh private trial directory. Approve access in the browser, then enter an exact ID from the list. To test Codex, choose a Codex ID if one is listed; to test GPT, choose a listed GPT ID. If the desired model isn't listed, don't guess a slug. Discovery alone does not verify that a turn completes.

```python
from tempfile import mkdtemp

from modelspell import Endpoint, complete, list_models
from modelspell.chatgpt import ChatGPTAccounts

with ChatGPTAccounts("modelSpell example", state_dir=mkdtemp(prefix="modelspell-"), storage="secure") as accounts:
    attempt = accounts.start_sign_in()          # binds 127.0.0.1 first; the URL is sensitive
    if not attempt.open_browser():
        print("Open on this computer (do not share):", attempt.authorization_url)
    profile = attempt.wait()                    # validates identity and grant; never switches accounts
    if not accounts.status(profile).plan_access_granted:
        raise SystemExit("Signed in, but plan usage was not granted.")
    endpoint = Endpoint(kind="chatgpt_plan", profile=profile)
    model_ids = [entry.id for entry in list_models(endpoint)]
    if not model_ids:
        raise SystemExit("This account returned no models.")
    print(*model_ids, sep="\n")
    model_id = input("Choose a listed model slug: ").strip()
    if model_id not in model_ids:
        raise SystemExit("Model not in this account's catalog; no prompt sent.")
    print(complete(endpoint, model_id, "Reply with a short greeting.").text)
```

Closing the manager is not sign-out. For an app that reuses sign-in, use a persistent private `state_dir` and save the chosen profile ID privately, as described below. For a one-off trial where you want to verify cleanup, use the checkout helper with `--sign-out` as shown in the acceptance walkthrough.

- **Accounts and options.** Own a `ChatGPTAccounts(app_name, *, state_dir, storage=None)` manager per application and mode. Use `storage_options()` for descriptions, `resolve_storage(..., profile_id=...)` before opening a manager for an exact profile, and `check_secure_storage()` to check the Linux vault. Profile handles are opaque and unpicklable. Two registrations sharing an email remain separate.
- **Remembering a selection.** Use `save_connection(profile, model)`, then `connection_info(app_name, state_dir=...)` and `restore_connection(expected)` to reopen it. `clear_connection()` affects only the selection. `account_guidance()` supplies safe messages and permitted UI actions. See the [integration example](docs/dependency_integration.md#remembering-a-chatgpt-connection).
- **Storage errors.** A locked or missing vault reports `secure_storage_unavailable`. Private-file access failures report `file_storage_unavailable`. Non-secret registration metadata lives under `state_dir/modelspell-chatgpt/`. The optional `connection.json` file holds only the saved selection. Closing a persistent manager keeps its credentials.
- **Status.** `ChatGPTStatus.credential_state` is one of `CREDENTIAL_STATES`: `signed_out`, `identity_only`, `ready`, `renewal_needed`, `renewal_uncertain`, `reauthorization_required`, `secure_storage_unavailable`, `incomplete_sign_out`, `file_storage_unavailable`. "Signed in", "plan permission granted", "models retrieved" and "a model turn completed" are separate facts; `status()` is local and does not prove current remote eligibility. Its `renewable` flag reports whether the active local session has a refresh token.
- **Renewal** happens only when needed, under a per-registration in-process and cross-process lock, so concurrent processes use one rotated token. A malformed secure record requires reauthorization before its tokens can be used. An interrupted or ambiguous rotation never reuses the old refresh token. It reports `renewal_uncertain` and needs `start_sign_in(profile=...)`.
- **Token time.** An initially premature ID token can be verified once more after five seconds of elapsed time in sign-in or when renewal returns a new ID token. The recheck uses the same trusted key and five-second leeway. It preserves the original access lifetime. `SignInAttempt.clock_offset_seconds` and `time_recheck` report advisory timing. [Downstream guide](docs/dependency_integration.md#authorize-in-the-browser)
- **Sign-out** stops local use at once, then tries remote revocation and credential deletion within `timeout`. `SignOutResult` reports `local_cleared`, `restart_safe` and `remote_confirmed` independently. If cleanup is incomplete, retry `sign_out()` (also on the listed inactive profile after a restart) and revoke access at <https://chatgpt.com/settings/usage>. Uninstalling or downgrading modelSpell does not revoke anything.
- **Settings.** `supported_settings("chatgpt_plan")` is `{"reasoning"}` (`low`, `medium`, `high`; `"off"` is refused). Every sampling setting and `max_tokens` is refused: **this route offers no output-token cap**. `provider`, nonempty `extra`, `api_key`, `api_key_env`, `headers`, another `base_url` and `rate_limit_retries` other than 0 are refused before any I/O. `Message(role="system")` is sent as a developer message. Requests always use `store: false` and `stream: true`; with no callbacks the stream is buffered into a normal `Result`.
- **Tools.** `complete_with_tools()` offers your functions inside one fixed `modelspell` namespace with `strict: false`, so your schemas are sent unchanged. Replay is bound to the profile's registration, identity and session generation: a turn from another account, another manager, or before a sign-out or reauthorization is refused before sending. Token renewal within a session keeps replay valid.
- **Failures.** Only a completed response succeeds. Incomplete, failed, interrupted or malformed responses raise `ChatGPTRequestError` (a `BackendError`) with a stable `reason` (`usage_limit`, `temporarily_unavailable`, `not_eligible`, `unsupported_capability`, `model_unavailable`, `policy_restricted`, `incomplete`, `interrupted`, …) and safe `code`, `param` and `request_id`; its `partial` is for display only and never replayable. Session, permission and credential problems raise `ChatGPTAuthError` (an `AuthError`). Nothing is retried, and nothing falls back to an API key, OpenRouter, another account or another model. Usage, cost and pricing stay unknown unless reported; a subscription does not make a request free.
- **Login diagnostics.** `ChatGPTAuthError.diagnostic` is an optional fixed category for identity or secure-storage failures. Use `reason` for handling and recognized diagnostics for recovery guidance. Use generic guidance if the field is absent or unknown. A failed identity check cannot establish a session. If a successor cannot be validated after possible refresh-token consumption, expect `reason="renewal_uncertain"` and reauthorize the same registration. Avoid sharing raw exceptions, callback URLs or account details.
- **Limits.** Text and caller-executed function tools only. Supported platforms to qualify are native Linux and Windows 11 with WSL2; native Windows and macOS are not claimed. `store: false` is a request setting, not a retention guarantee. A profile is an API separation, not a sandbox: keep the manager and `state_dir` out of model-visible tools and file grants. Classify `chatgpt_plan` as a cloud route before sending private context.

## Behaviour you should know about

**`extra` is a raw escape hatch.** The request bodies modelSpell builds are defaults. `extra` is merged last with a shallow `dict.update` and may override anything except `model` and `stream` (e.g. `max_tokens`, `reasoning`, the entire `provider` policy, `store`, `messages`/`input`). The ordinary preflights cover typed fields only. AgentWiz passes typed profile settings without forwarding user-configured `extra`. Its keys are not validated; overriding `messages`/`input` bypasses message validation and native flattening. Anything sent through `extra` is the caller's responsibility. `extra` never changes the route.

**`reasoning="off"` on LM Studio changes three things.**
1. *Protocol*: LM Studio's native `/api/v1/chat`, not the Responses API.
2. *Conversation representation*: native `input` has no role-tagged turns, so history is **flattened** into one text: system messages go to `system_prompt`; a single user turn is sent as-is; anything else becomes `[USER]\n…\n\n[ASSISTANT]\n…`. The role structure is not preserved.
3. *Storage*: `store: false` is sent by default, so LM Studio keeps no chat and `Result.response_id` is `None`. `extra={"store": True}` opts back in.

**Responses-route retention is backend-dependent and undocumented.** modelSpell never adds `previous_response_id` and sends no `store` on `/v1/responses`. LM Studio supports `previous_response_id` there, so it may retain responses on your server; how long, and whether that can be disabled, is undocumented. `extra={"store": False}` can carry the field, but whether LM Studio honours it on this route is unverified.

**Native-route truncation is a heuristic.** That API reports no stop reason, so `finish_reason` is always `None` there, and `truncated` is `output_tokens >= cap`, where the cap is `max_output_tokens` from the final request body (after `extra`). False positive: a response that ends naturally at exactly the cap reports `truncated=True`. False negative: if the backend reports no usage, `truncated` is `False` even when output was cut.

**Socket timeout.** Completion, discovery and selection accept non-boolean integers or finite floats in `0 < timeout <= 1_000_000` seconds. `max_retry_wait` uses the same types and upper bound and accepts zero. An explicit `None` for `timeout`, `rate_limit_retries` or `max_retry_wait` raises `ConfigError`. Completion `timeout` (default 900 s) applies to the connection and to each socket read, not to the whole call. A non-streamed request receives nothing until generation finishes, so `timeout` then bounds prefill plus the whole generation (16k tokens at ~20 tok/s ≈ 800 s). **Stream long local generations** — a no-op callback (`on_text=lambda s: None`) is enough.

**Stream idle timeout (0.4.1).** Pass `idle_timeout` to `complete()` to catch streams that keep the socket alive without delivering SSE data. The timer starts when SSE parsing begins and resets on each non-empty `data:` line. If a comment, blank line or other non-`data:` line arrives after the interval, `complete()` raises `RequestTimeout`. This is not a hard deadline: it cannot interrupt a blocked read, and a late non-empty `data:` line resets the timer. `None` (the default) disables the check; other values follow the same type and range rules as `timeout`. `check_completion()` validates it offline. Non-streamed completions validate it but do not use it, and tool calls do not accept it.

**Redirects are not followed.** urllib's default handler would forward `Authorization` to the redirect target and turn POST into GET. A 3xx raises `BackendError` naming the target; set `base_url` to the final URL (e.g. `https://` if an `http://` URL redirects). Proxies (`HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY`) are honoured.

**Streaming errors are errors.** Mid-stream error chunks/events raise `BackendError(status=200)`; a stream that ends without its completion marker raises `BackendError("stream ended before completion")`; a malformed `data:` line raises `ResponseFormatError` (one JSON object per `data:` line is the supported format). Responses and native streams stop reading at their terminal event.

**Usage while streaming.** modelSpell reads token usage from wherever the route reports it and never estimates it; usage that was not reported is `None`. Nothing extra is sent to ask for it:
- **OpenRouter** documents that it always includes full usage in every response, streamed or not, and that `stream_options.include_usage` is deprecated and has no effect. modelSpell reads it from the streamed chunk that carries it (in practice the final one) or from the response body.
- **`openai_compat`** servers report streamed usage only if they send it unasked. If yours needs `stream_options`, pass `extra={"stream_options": {"include_usage": True}}`.
- **LM Studio** reports usage in the Responses route's terminal event and in the native route's `chat.end` statistics; both are parsed.

### Cancellation

There are two ways to cancel a call:

1. **From a callback**, by raising `Cancelled()` (unchanged since 0.1.0). Callbacks run only when text arrives, so this cannot stop a call that is still connecting, sending, or waiting for its first token.
2. **From any thread, at any stage**, with a `CancelHandle` (from 0.3.0):

```python
import threading
from modelspell import CancelHandle, Cancelled, Endpoint, complete

handle = CancelHandle()
threading.Timer(30, handle.cancel).start()           # or call handle.cancel() from a Stop button
try:
    result = complete(Endpoint(kind="lmstudio"), "qwen3.8-27b", long_prompt,
                      cancel=handle, on_text=print)
except Cancelled as exc:
    print("stopped;", "the request may have been sent" if exc.sent else "nothing was sent",
          "-", exc.partial.text)
```

`cancel()` returns at once and never blocks: modelSpell shuts down the call's socket, which wakes it wherever it is waiting. The call then raises `Cancelled`, normally within a few milliseconds:

| Stage when you cancel | `Cancelled.sent` | `partial` |
|---|---|---|
| Before the call, or while resolving the host name (takes effect when resolution returns) | `False` | empty |
| Connecting, proxy tunnel, TLS handshake | `False` | empty |
| Writing the request, or waiting for response headers | `True` | empty |
| Streaming | `True` | the text and reasoning delivered so far |
| Reading a non-streamed body, or an HTTP error body | `True` | empty |
| After the terminal event (or the whole body) was read | — the call returns its `Result` | — |

- **`sent`.** `False` guarantees that no byte of the request was written, so the backend cannot have seen it (or charged for it). `True` means it **may** have been received; it is not proof of delivery. A `Cancelled` raised by your own callback has `sent=True`.
- **`partial`** is a `Result` with what was delivered before cancellation took effect, `finish_reason="cancelled"`, and `usage`, `cost` and `raw_usage` always `None` (usage is never estimated).
- **One ending.** Each call either returns its `Result` or raises one exception. A `cancel()` that arrives after the terminal event has been read has no effect on that call.
- **Reuse and sharing.** A handle stays cancelled; a call given an already-cancelled handle raises `Cancelled(sent=False)` without connecting. One handle may be passed to several calls, in turn or at the same time; one `cancel()` ends them all. To start again, create a new handle.
- **Callbacks.** Once cancellation takes effect, no further fragment is delivered. One callback that had already been admitted may still start or finish after `cancel()` returns, and `complete()` cannot return while a callback is running, so keep callbacks short.
- **Precedence.** Errors that do not depend on timing (invalid arguments, a missing OpenRouter key) are raised even if the handle is already cancelled.
- **Closing is local.** modelSpell closes its own connection; whether the backend stops generating, and stops charging, is up to the backend.
- Any exception your callback raises other than `Cancelled` propagates unchanged after the response is closed. Discovery calls (`list_models`, `list_providers`) cannot be cancelled.

**Verification status (0.3.0).** Cancellation at every stage and usage while streaming are verified offline on every route, over HTTP and HTTPS. On OpenRouter they are also verified live (owner checks, Full preset, 2 November 2026, `qwen/qwen3.8-27b` served by PrimeIntellect; all eight checks passed). That covers cancellation before sending with a fresh and a reused handle (`sent=False`, no request), before the first token on a long prompt, mid-stream and during a non-streamed body, each ending within 2 ms of `cancel()`; a late `cancel()` that leaves the `Result` unchanged; and usage reported unasked on streamed and non-streamed calls. It is one model and one provider. LM Studio (both routes) and llama-server are verified offline only for 0.3.0. The record is in `tests/fixtures/README.md`.

### Secrecy: guarantees and limits

Guaranteed:
- No file I/O, logging or printing; the key lives only on the `Endpoint` (resolved at call time: non-empty `api_key`, else the `api_key_env` variable).
- `repr(endpoint)` shows `api_key='***'`.
- Every string modelSpell puts in an exception it raises (message, `BackendError.body`, URLs, reasons, `Location`) has the key replaced by `***`, redacted *before* truncation. HTTP/socket/decoding failures are raised `from None`, so unredacted causes don't appear in formatted tracebacks.
- The key is sent only in the `Authorization` header of the one request to the configured URL.
- (0.4.2, `chatgpt_plan`) The only file I/O is the explicitly invoked `modelspell.chatgpt` operations on its private `state_dir` (non-secret metadata only). Access, refresh and ID tokens, authorization codes, PKCE verifiers and callback query strings are redacted from the errors it raises; `repr` of profiles, endpoints, attempts and statuses shows no token, account identifier or email.

Not guaranteed:
- Exceptions raised by **your callbacks** propagate unchanged.
- Model output and server data (`text`, `reasoning`, `reasoning_details`, `raw_usage`, discovery `raw`) are returned as received. If a backend echoes the key, it will be there.

### `openai_compat` is a narrow contract

It covers servers that accept the Chat Completions request shape and return standard `choices[0].message` / `choices[0].delta` responses, with no reasoning control (use `extra`, e.g. `{"chat_template_kwargs": {"enable_thinking": False}}`). llama-server, vLLM and Ollama's `/v1` are **untested candidates**, not a compatibility matrix.

### Discovery notes

`ProviderInfo.slug` is OpenRouter's endpoint `tag`, passed verbatim (case and `/` suffix kept) for use in `provider={"order": [slug]}` or `"only"`; it is `None` when absent and never derived from the display name. You can always pass a known slug directly without calling `list_providers()`.

## OpenRouter provider selection

`choose_provider(endpoint, model, *, mode="automatic", pin=None, provider=None,
preset="balanced", balanced_min_tps=None, tools=False, settings=None, input_tokens=600,
output_tokens=200, timeout=30, max_attempts=4, cancel=None)` returns a frozen
`ProviderSelection(slug, policy, evidence)`.

| Mode | Behaviour |
|---|---|
| `managed` | Return the optional native policy for ordinary completions. OpenRouter chooses the route. |
| `manual` | Validate the pin against published tags or provider scope and send the requested slug verbatim with fallbacks disabled. |
| `automatic` | Discover, rank and confirm a specific published route with a short synthetic request. |

Automatic `cheapest` ranks by request cost above 20 tokens/s. `balanced` ranks by cost above
50 tokens/s, or the supplied `balanced_min_tps`. `fastest` ranks by estimated time to first
token plus output time. Cost uses the input and output token estimates, published prices,
and any published request charge or separate discount. Routes exactly at the floor are excluded.

```python
from modelspell import Endpoint, check_completion, choose_provider, complete

endpoint = Endpoint("openrouter")
model = "openai/gpt-oss-120b"
generation = {"max_tokens": 128}
transport = {"timeout": 120.0, "rate_limit_retries": 2}
policy = {"zdr": True}
check_completion(endpoint, model, provider=policy, **generation, **transport)

# The host has already authorized the workload and its budgets.
selection = choose_provider(
    endpoint, model, provider=policy, settings=generation, timeout=30.0, max_attempts=2,
)
result = complete(endpoint, model, "Say hello.", provider=selection.policy, **generation, **transport)
```

- Preflight the base policy before optional selection so invalid completion configuration cannot trigger discovery or a probe. Pass `selection.policy` directly to the completion. For a known policy or a local or OpenAI-compatible endpoint, preflight and complete directly.
- Authorize network access and spending before discovery or completion. Selection has its own deadline and attempt budget of up to four synthetic probes. Budget these separately from the real completion's attempts.
- Set `tools=True`
  when selecting for `complete_with_tools()`. Tool workflows use Manual or Automatic and keep the
  same effective policy throughout replay. A tool-shaped probe offers an inert tool and executes
  no tool.
- `settings` contains the intended generation keyword arguments. Set token estimates for the
  expected workload. The selector uses a 64-token probe cap when `max_tokens` is omitted.
- Automatic accepts `only`, `ignore`, `quantizations`, `max_price`, `zdr`, `data_collection`,
  `require_parameters`, and `allow_fallbacks=False`. OpenRouter remains authoritative for account
  restrictions. Price caps use USD per million prompt or completion tokens, or USD per request or image.
- Accounts enforcing ZDR can pass `{"zdr": True}` to activate the optional catalogue shortlist.
  All fallback probes retain the ZDR policy. Catalogue membership and Safety Retention are recorded
  separately.
- Reuse a selection for one conversation or compatible run. Resolve it again when the endpoint,
  credential, model, policy or requirements change. Failures after selection surface to the caller.
  See [the batch example](examples/batch_selection.py). Record `selection.slug` as the requested endpoint tag when present, `Result.provider` as the real completion's reported label, and the Automatic probe's reported label in the selection evidence. Use `json.dumps(selection.policy, default=dict)` to record the immutable JSON-safe policy.
- Invalid local arguments use `ConfigError` or the completion preflight's setting errors.
  `ProviderSelectionError.reason` and `.evidence` expose bounded observations from failed selection.
  Caller cancellation raises `Cancelled`. Deadline expiry raises `ProviderSelectionError` with
  reason `deadline expired`. Operating-system DNS can delay return past the deadline.

## Deviations from NEL

| # | Deviation |
|---|---|
| 1 | No exception on empty text or truncation |
| 2 | No streaming → non-streaming fallback |
| 3 | No Responses → Chat Completions fallback on LM Studio (version message instead) |
| 4 | `None` arguments are omitted from the body |
| 5 | Reasoning and cached tokens also read from Responses-style `*_tokens_details` (bug fix) |
| 6 | Mid-stream error chunks / `error` events raise |
| 7 | Streams ending without a completion marker raise |
| 8 | Native route: `truncated` inferred against the effective cap; `finish_reason` is `None` |
| 9 | `reasoning` on `openai_compat` raises `UnsupportedSetting` |
| 10 | `provider` on non-OpenRouter kinds raises |
| 11 | Structured discovery; LM Studio native model list; per-model OpenRouter providers |
| 12 | Discovery failures raise |
| 13 | Transport chosen by explicit `kind`, not localhost detection |
| 14 | Native route sends `store: false` by default; `response_id` is then `None` |
| 15 | HTTP redirects are not followed |
| 16 | Malformed SSE `data:` events raise `ResponseFormatError` |
| 17 | `ProviderInfo.slug` comes only from `tag` |
| 18 | Responses and native streams stop reading at their terminal event |
| 19 | Ordinary streamed completions can opt into a separate SSE idle timeout |

Unchanged on purpose: native multi-turn flattening; the reasoning-alias selection rule; the Responses reasoning-delta matching rule; a per-read socket timeout defaulting to 900 s; no `previous_response_id` and no `store` on the Responses route; the Chat Completions stream reads to `[DONE]`/EOF; cost from `usage.cost` with no request flag.

## Fixtures

Test fixtures, their provenance and the capture procedure are documented in [`tests/fixtures/README.md`](tests/fixtures/README.md).
