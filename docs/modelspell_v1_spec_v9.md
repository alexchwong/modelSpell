# modelSpell v1 — Implementation Specification (spec v9)

**Status:** Implemented (package 0.4.0), with the 0.4.1 stream idle timeout addition (§9.4). **0.4.2:** the `chatgpt_plan` endpoint kind, the appended `Endpoint.profile` field, the optional `chatgpt` extra and the public `modelspell.chatgpt` submodule are specified by [`modelspell_0.4.2_chatgpt_plan_spec_v1.1.md`](modelspell_0.4.2_chatgpt_plan_spec_v1.1.md), which supersedes this document only for the rules it names; everything else here remains authoritative. The live verifications (§17) and owner checks (§18.4) are recorded in `tests/fixtures/README.md`; no code depends on their outcome at runtime. See the [ChatGPT login diagnostics amendment](modelspell_chatgpt_login_diagnostics_amendment_v1.md) for the diagnostic and recovery contract.
**Date:** 11 November 2026
**Package:** modelSpell. Distribution (display) name `modelSpell`; import name `modelspell`. pip normalises distribution names, so `modelSpell` and `modelspell` name the same distribution. Licensed under MIT. Released only as a wheel on GitHub releases (§18); not published to PyPI.
**Version:** spec v9, superseding `modelspell_v1_spec_v8.md` (kept in `docs/` as history). v9 is package 0.4.0. It folds in the *modelSpell 0.4.0 proposal* (version 4, 11 November 2026): client-executed function calling through `complete_with_tools()` and `check_tool_request()` (§21), and opt-in HTTP 429 recovery on both completion entry points (§6.11). Its decisions are listed in §22. This edition includes configuration refactor v4 in §6, §7.1 and §10. v8 was package 0.3.0. It folds in the *modelSpell 0.3.0 technical specification* (version 4, 2 November 2026): cancellation from another thread through a `CancelHandle` (§6.10, §8.10, §9.6; M30-1–M30-7, M30-15), usage while streaming (§17, M30-8), the owner-check battery (§18.4; M30-10, M30-16–M30-21) and the developer UI's Stop through the handle and owner-check section (§18.3, M30-11). Its decisions are listed in §20. v7 was package 0.2.1. v7 folded in the *modelSpell 0.2.1 technical specification* (version 6, 28 October 2026): `top_p` on LM Studio Responses (M21-1) by the referenced Responses documentation (M21-2); no release decision depends on model output (M21-3); refusal message guidance (M21-5); the LM Studio probe diagnostic (M21-6). Its decisions are listed in §19. v6 folded in the *modelSpell 0.2.0 technical specification* (version 3, 27 October 2026): the generation settings — eight new `complete()` arguments, the per-route support and range tables, `supported_settings()` and `check_settings()` (§3, §6.1, §6.7–§6.9, §7), their tests (§12.3, §12.8), verification V2 (§17) and the developer UI's request panel (§18.3). v5 added the naming, version file, license, release and developer-UI requirements; v4 is the original library contract. Review decisions and change maps are in `docs/modelspell_design_history.md`. That document is informative and not part of this contract.
**Audience:** a coding agent implementing the package from scratch. Every behaviour needed is stated here. Where this document and your intuition disagree, follow this document.

**0.2.1 addition (29 October 2026):** `complete()` accepts a `ModelInfo` as `model` (M21-7); on the LM Studio native route a model with no reasoning configuration gets no `reasoning` field (M21-8). This additive API change means 0.2.1 is no longer API-identical to 0.2.0.

---

## 0. How to read this document

- **MUST / MUST NOT** are hard requirements, checked by the tests in §12.
- **Normative and guidance sections.** Everything is normative except §11 (package layout and private helper signatures), which is guidance. An implementation may organise private modules differently, as long as the public API (§3) and the specified behaviour are unchanged.
- **Source** means the NEL repository `alexchwong/ngs_evidence_layer`, branch `devel`, commit `7075a47a161195963d20b23d4f738279286dec8c`. Only these files are extraction sources:
  - `workflows/proforma_v1/model_client.py`: all completion transport logic (the "NEL client").
  - `scripts/model_usage.py`: `normalize_provider_usage()` and `generation_id()`.
  - `ui/server.py`: `provider_catalogue()`, `_get_json()`, `_ids()` (discovery), and `SECRETS` (key handling, for reference only).
- The `terraced_v5` and `terraced_v6` model clients are **not** sources and are out of scope.
- **This is a controlled adaptation of NEL, not a verbatim extraction.** Behaviour falls into three categories:
  1. **Ported:** NEL behaviour copied unchanged, marked "port". Copy the NEL logic and keep its behaviour, renaming identifiers to fit this package.
  2. **Supporting dependencies:** NEL helpers needed to preserve ported behaviour (§8.2 usage normalisation, §8.3 reasoning helpers).
  3. **Deviations:** behaviour that intentionally differs from NEL, marked "deviation". Each is listed in §14 with its reason and the test that checks it.

  The golden examples (§7.4) establish request-body parity for the cases they cover. They do not establish complete NEL compatibility.

---

## 1. Purpose and scope

modelSpell is a small Python library with no runtime dependencies. It calls language models on LM Studio, OpenRouter and generic OpenAI-compatible servers. It returns the answer, the reasoning and token usage, plus cost where the backend reports it, in one normalised shape.

### In scope (v1)

1. Text completion from a string or a list of `system` / `user` / `assistant` messages.
2. Three endpoint kinds: `lmstudio`, `openrouter`, `openai_compat`.
3. Optional streaming of answer and reasoning text through callbacks; cancellation from a callback or, from any thread, through a `CancelHandle` (§6.10, added in v8).
4. Token usage, and cost (OpenRouter only).
5. Model discovery on all kinds; provider discovery for a model on OpenRouter.
6. API key held in memory on the `Endpoint` object, with environment-variable fallback.
7. Generation settings (added in v6): `reasoning`, `max_tokens`, `temperature`, `provider` and eight sampling arguments, each mapped to the field name of the route the request takes, sent only on routes that document it, directly or through the reference the route's documentation points to (M21-2, added in v7), and checked before sending (§6.7–§6.9).
8. (v9) Client-executed function calling (§21): the caller offers functions, receives complete calls from a cleanly finished turn, executes them itself and replays a caller-owned transcript.
9. (v9) Opt-in recovery from HTTP 429 on both completion entry points (§6.11). The default is still one request per call.

**`openai_compat` support is deliberately narrow.** It covers servers that accept the Chat Completions request shape in §7.1 and return responses parsed by §8.4 and §8.5. It offers no reasoning control. Candidate servers include llama-server, vLLM and Ollama's `/v1` endpoint. None of them is covered by the test suite or the live checks (§12.9), so this is a contract, not a tested compatibility matrix. Servers that deviate from that shape are not supported.

### Out of scope (v1)

- (v9) Provider-hosted tools, a forced-tool selector, parallel execution control and server-managed conversation (§21.7). Client-executed function calling is in scope (§21).
- UI, CLI, HTTP server, proxy, logging, files, persistent key storage, inside the package. (The repository's developer test UI, §18.3, is outside the package and never ships.)
- Agent loops, memory, prompt templates, retrieval, embeddings.
- Task registries, profiles, configuration files or schedulers. Per-subtask settings are expressed by passing different arguments to each call (§6.6).
- Retries of any kind other than the opt-in HTTP 429 recovery of §6.11 (v9), automatic fallback between transports, fallback from streaming to non-streaming, and following HTTP redirects (§9.5).
- Server-side conversation state. ModelSpell never adds `previous_response_id` and does not manage stored conversations. A caller can still send such fields through `extra` (§6.4), outside the supported behaviour.
- Async API, Ollama's native API, multimodal input, structured-output mode (reachable through `extra`), parsing inline `<think>` tags.
- Cost estimation from price tables.
- Logit bias, log probabilities, `response_format` and structured outputs, tool definitions; single-backend samplers (OpenRouter `top_a`, llama-server DRY and XTC, LM Studio `context_length`). All remain reachable through `extra`.
- **Per-model, per-provider or per-server capability knowledge:** no discovery of which parameters a model accepts, no probing, no capability cache, no server auto-detection, and no server-specific mappings within `openai_compat` (M2-16). Such restrictions are documented, not encoded.

---

## 2. Non-functional requirements

| Requirement | Detail |
|---|---|
| Python | ≥ 3.10 |
| Runtime dependencies | **None.** Standard library only (`urllib.request`, `json`, `dataclasses`, `os`, `urllib.parse`; v8 adds `socket`, `threading`, `functools`, `http.client`, `errno`, `selectors`; v9 adds `decimal`, `re`, `copy`, `math`, `email.utils`, `time`). |
| Dev dependencies | `pytest` only. |
| API style | Synchronous. Safe to call concurrently from multiple threads. |
| Global state | **None.** No module-level mutable state, no caches, no singletons. The HTTP opener is built per call (§9.5). |
| Side effects | No printing, no logging, no file I/O, no network at import time. The package itself reads environment variables only to resolve an API key (§4.2), at call time. urllib's `ProxyHandler` reads the proxy variables when the per-call opener is built. |
| Data types | Standard-library `dataclasses`, `frozen=True`. Sequences held inside the public types (`Result`, `Usage`, `ModelInfo`, `ProviderInfo`, `Pricing`) are `tuple`s. The discovery functions return a fresh `list` on each call. Dict-valued fields (`Endpoint.headers`, `Result.raw_usage`, the items of `Result.reasoning_details`, and every `raw`) are plain `dict`s. Callers must treat them as read-only; they are not deep-frozen. Those fields are declared with `field(hash=False)` so that every public type is hashable (K6). (v9) The tool types are the exception to "not deep-frozen": `ToolDefinition.parameters`, `ToolTurn.replay` and `ToolTurn.route_identity` are deeply immutable snapshots (read-only mappings and tuples) that share nothing with caller data (§21.2). |
| Proxies | MUST honour `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY` (either case) through urllib's `ProxyHandler`. Requests are sent through an opener built per call with `urllib.request.build_opener(_NoRedirectHandler())` (§9.5). `build_opener` adds `ProxyHandler` and reads the proxy variables at construction, which is why the opener is built per call. MUST NOT call `urllib.request.urlopen()`: the default opener follows redirects. (v8) For completion requests the per-call opener adds two watched handlers in place of urllib's default HTTP and HTTPS handlers (§9.6); `ProxyHandler` is unchanged. |
| Packaging | `pyproject.toml` (PEP 621), build backend `hatchling`, `name = "modelSpell"`, `license = "MIT"`. Version single-sourced from `modelspell/_version.py` (§18.1). Include `py.typed`. The wheel contains only the `modelspell/` package plus metadata and `LICENSE` (§18.2). |

---

## 3. Public API (complete)

Everything below is exported from `modelspell/__init__.py` and listed in `__all__`. Nothing else is public, except the version attribute `modelspell.__version__` (a `str`, §18.1), which is deliberately not in `__all__`.

`complete(endpoint, model: str | ModelInfo, input, *, ...) -> Result` has the full signature in §6; `complete_with_tools(...) -> ToolTurn` and `check_tool_request(...) -> None` are in §21.1. The `__all__` order is fixed by the K1 snapshot.

```python
from modelspell import (
    # functions
    complete, complete_with_tools, list_models, list_providers, supported_settings, check_settings,
    check_completion, check_tool_request,                # §6.9, §21
    # types
    Endpoint, Message, Result, Usage, ModelInfo, ProviderInfo, Pricing,
    ToolDefinition, ToolCall, ToolTurn, ToolOutput,       # v9, §21.2
    RetryEvent,                                           # v9, §6.11
    CancelHandle,                                         # v8, §6.10
    # errors
    ModelSpellError, ConfigError, UnsupportedSetting, UnsupportedOperation,
    AuthError, ConnectError, RequestTimeout, BackendError, ResponseFormatError,
    Cancelled, choose_provider, ProviderSelection, ProviderSelectionError,
)
```

---

## 4. `Endpoint`

```python
@dataclass(frozen=True)
class Endpoint:
    kind: Literal["lmstudio", "openrouter", "openai_compat"]
    base_url: str | None = None
    api_key: str | None = None          # held in memory only; never shown in repr
    api_key_env: str | None = None      # env var consulted when api_key is empty
    headers: Mapping[str, str] | None = field(default=None, hash=False)  # extra HTTP headers on every request
```

### 4.1 Validation and defaults (in `__post_init__`)

| Rule | Behaviour |
|---|---|
| `kind` not one of the three values | `ConfigError` |
| `base_url` is `None` | Default: `lmstudio` → `http://localhost:1234/v1`; `openrouter` → `https://openrouter.ai/api/v1`; `openai_compat` → `ConfigError("openai_compat requires base_url")` |
| `base_url` does not start with `http://` or `https://` | `ConfigError` |
| Trailing `/` on `base_url` | Stripped. Store the normalised value with `object.__setattr__`. |
| `api_key_env` is `None` and `kind == "openrouter"` | Default `"OPENROUTER_API_KEY"` |
| `headers` contains `Authorization` (case-insensitive) | `ConfigError`. The key is set only through `api_key`. |
| `headers` | Copy into a plain `dict`, so later mutation by the caller has no effect. |

**`base_url` convention:** it is the OpenAI-compatible root, including `/v1`. The LM Studio native root is derived from it (§6.3).

**`base_url` is used as given.** Redirects are never followed (§9.5). An `http://` URL whose server redirects to `https://` fails with a message naming the target URL.

### 4.2 Key resolution

Resolution happens at call time, never at construction:

1. `api_key`, if it is a non-empty string after `strip()`.
2. Otherwise `os.environ.get(api_key_env, "").strip()`, if `api_key_env` is set and that value is non-empty.
3. Otherwise no key.

The `Authorization: Bearer <key>` header is sent only when a key resolves.

For `kind == "openrouter"`, `complete()` and `list_providers()` raise `AuthError` **before any network I/O** when no key resolves. The message names the environment variable and never contains a value. `list_models()` on OpenRouter does not require a key: the model list is public, and the key is sent if one resolves.

### 4.3 Secrecy: guarantees and limits

The package guarantees the following:

1. It never writes the key anywhere. It does no file I/O, logging or printing at all.
2. `repr(endpoint)` MUST show `api_key='***'` when a key is set and `api_key=None` otherwise. Implement a custom `__repr__`; do not rely on the dataclass default.
3. Every string the package constructs for an exception it raises is redacted (§9.3) before it is stored. This covers messages, `BackendError.body`, and any URL, reason or `Location` text included in them. It applies whether that text came from the server (error bodies, stream error events, malformed events), from urllib (reasons) or from the caller (`base_url`).
4. Exceptions the package raises for HTTP, socket or decoding failures are raised `from None`, so an unredacted cause never appears in a formatted traceback (§9.3).
5. The key is sent only in the `Authorization` header of the one request made to the configured URL. Redirects are never followed (§9.5), so the header is never re-sent to another URL.

The package does **not** guarantee the following, and the README MUST say so:

- Exceptions raised by caller callbacks (§8.10) propagate unchanged. Their content is the caller's responsibility.
- Model output and server data are returned as received. This covers `Result.text`, `reasoning`, `reasoning_details` and `raw_usage`, and the discovery `raw` fields. If a backend echoes the key into them, it will be there. The package does not scan or redact model output.

---

## 5. `Message` and input normalisation

```python
@dataclass(frozen=True)
class Message:
    role: Literal["system", "user", "assistant"]
    content: str
```

`complete()`'s `input` argument accepts:

| Input | Normalised to |
|---|---|
| `str` | `[Message("user", s)]` |
| Sequence of `Message` and/or `Mapping` objects | One `Message` per item, order preserved |

Each violation of these rules raises `ConfigError`. `Message.__post_init__` enforces the role and content rules for directly constructed messages too.

- A mapping must have exactly the keys `role` and `content`. Unknown keys are rejected so that future tool fields cannot be silently dropped.
- `role` must be `system`, `user` or `assistant`.
- `content` must be a `str`. An empty string is allowed.
- The list must contain at least one message.

On the wire, messages are serialised as `{"role": ..., "content": ...}` dicts, in input order, except on the native route, which flattens them (§7.3).

---

## 6. `complete()`

```python
def complete(
    endpoint: Endpoint,
    model: str | ModelInfo,
    input: str | Sequence[Message | Mapping[str, str]],
    *,
    reasoning: Literal["off", "low", "medium", "high"] | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    top_p: float | None = None,                           # v6
    top_k: int | None = None,                             # v6
    min_p: float | None = None,                           # v6
    repetition_penalty: float | None = None,              # v6
    presence_penalty: float | None = None,                # v6
    frequency_penalty: float | None = None,               # v6
    seed: int | None = None,                              # v6
    stop: list[str] | tuple[str, ...] | None = None,      # v6
    provider: Mapping[str, Any] | None = None,
    extra: Mapping[str, Any] | None = None,
    timeout: float = 900.0,
    on_text: Callable[[str], None] | None = None,
    on_reasoning: Callable[[str], None] | None = None,
    cancel: CancelHandle | None = None,                   # v8
    rate_limit_retries: int = 0,                          # v9, §6.11
    max_retry_wait: float = 30.0,                         # v9, §6.11
    on_retry: Callable[[RetryEvent], None] | None = None, # v9, §6.11
    idle_timeout: float | None = None,                   # 0.4.1, §9.4
) -> Result
```

All arguments after `input` are keyword-only; their order is not significant. **Generation settings** in this spec means these twelve arguments: `reasoning`, `max_tokens`, `temperature`, `provider`, and the eight sampling arguments `top_p`, `top_k`, `min_p`, `repetition_penalty`, `presence_penalty`, `frequency_penalty`, `seed`, `stop`. `supported_settings()` and `check_settings()` (§6.9) deal in exactly these names.

### 6.1 Argument validation (all before any network I/O)

| Argument | Rule | Error |
|---|---|---|
| `model` | non-empty `str`, or `ModelInfo` with a non-empty `str` id; sends that id (M21-7) | `ConfigError`: `model must be a non-empty str or a ModelInfo with a non-empty id` |
| `reasoning` | `None` or one of the four literals | `ConfigError` |
| `reasoning` on `openai_compat` | must be `None` | `UnsupportedSetting` (the message suggests `extra`) |
| `max_tokens` | `None` or `int` ≥ 1 (not `bool`) | `ConfigError` |
| `temperature` | `None` or a finite `int`/`float` ≥ 0 (not `bool`); route ranges in §6.8.2 | `ConfigError` |
| the eight sampling arguments | §6.8.1 value checks, §6.7 route support, §6.8.2 route ranges | `ConfigError` / `UnsupportedSetting` |
| `provider` | `None`, or a mapping, and only when `kind == "openrouter"` | `UnsupportedSetting` on other kinds |
| `extra` | `None` or a mapping; must not contain the keys `model` or `stream` | `ConfigError` |
| `timeout` | non-boolean integer or finite float in (0, 1,000,000] seconds | `ConfigError` |
| `idle_timeout` (0.4.1) | `None` or a non-boolean integer or finite float in (0, 1,000,000] seconds | `ConfigError` |
| `on_text`, `on_reasoning` | `None` or callable | `ConfigError` |
| `cancel` (v8) | `None` or a `CancelHandle` (§6.10) | `ConfigError`: `cancel must be None or a CancelHandle` |
| `rate_limit_retries` (v9) | `int` from 0 to 3, not `bool` | `ConfigError` |
| `max_retry_wait` (v9) | non-boolean integer or finite float in [0, 1,000,000] seconds | `ConfigError` |
| `on_retry` (v9) | `None` or callable; checked last | `ConfigError` |
| `input` entries (v9) | `ToolTurn` and `ToolOutput` are refused before sending | `ConfigError` naming `complete_with_tools()` |

**Rule: `None` means "send nothing".** For every generation setting, a `None` value means the field is absent from the request body, so the backend's default applies. **Zero is a value, not "unset":** `temperature=0`, `top_k=0`, `seed=0`, `presence_penalty=0` and the like are sent as given. NEL always sent `temperature` and `max_tokens`; callers that want NEL's request bodies pass them explicitly.

The order in which these checks run is fixed in §6.8.4.

### 6.2 Streaming switch

The request is streamed if and only if `on_text` or `on_reasoning` is not `None`. In both modes `complete()` returns the same complete `Result`.

Streaming is the recommended mode for long generations, because `timeout` limits each socket read rather than effectively bounding the whole generation (§9.4). A no-op callback (`on_text=lambda s: None`) is enough to enable streaming.

### 6.3 Route selection

| `kind` | `reasoning` | Route (`Result.transport`) | URL |
|---|---|---|---|
| `lmstudio` | `None`, `"low"`, `"medium"`, `"high"` | `"responses"` | `{base_url}/responses` |
| `lmstudio` | `"off"` | `"lmstudio_native"` | `{native_root}/api/v1/chat` |
| `openrouter` | any | `"chat_completions"` | `{base_url}/chat/completions` |
| `openai_compat` | `None` only | `"chat_completions"` | `{base_url}/chat/completions` |

`native_root` is `base_url` with one trailing `/v1` removed, if present. Port this from NEL `_endpoint()`.

There is **no fallback** between routes, and no fallback from streaming to non-streaming. Each `complete()` call makes exactly one HTTP request. Redirects are not followed (§9.5), so this holds at the HTTP level too.

### 6.4 `extra` merge and the effective token cap

After the route builds its body, `extra` is applied as a shallow top-level `dict.update`. It may override any key except `model` and `stream`, which §6.1 rejects. That includes keys the route sets from public arguments, such as `max_tokens` / `max_output_tokens`, `temperature`, `reasoning`, `provider` and `store`. This is the escape hatch for backend-specific behaviour (G8). Replacing `provider` replaces the entire object, including any typed pin or privacy flags. The preflight covers typed fields only. AgentWiz passes typed profile settings without forwarding user-configured `extra`.

**Defaults and raw overrides.** The request bodies in §7 are ModelSpell's defaults. Statements elsewhere in this spec about what a body contains ("sent by default", "never adds") describe those defaults and hold unless `extra` overrides them. `extra` is a raw escape hatch:

- Keys it sets are not validated, and a request that uses it may fall outside the normalised behaviour this spec describes. That is the caller's responsibility.
- Overriding `messages` (Chat Completions) or `input` (Responses, native) bypasses the §5 message validation and the §7.3 flattening.
- Overriding `store` changes the native-route storage default (§7.3). Adding `previous_response_id` opts into server-side state that ModelSpell does not manage (§1).

**Why only `model` and `stream` are blocked.** Response parsing depends on `stream`: a body whose `stream` disagrees with the callbacks would be parsed in the wrong mode. `model` is the required positional argument, and overriding it would make that argument meaningless. The only other body value that parsing depends on is the output-token cap, and that is read from the merged body (below), so overriding it stays consistent.

`extra` never changes route selection. For example, `extra={"reasoning": ...}` on LM Studio does not switch routes.

**Effective token cap.** Response parsing that depends on the output-token cap reads the cap from the final, merged request body, not from the `max_tokens` argument. In v1 only the native route does this (§8.8), reading `body.get("max_output_tokens")`. A value that is not an `int` ≥ 1, or is a `bool`, counts as no cap.

### 6.5 Never raises for empty or truncated output

`complete()` MUST NOT raise because the answer text is empty or because output was truncated. These are reported through `Result.text == ""` and `Result.truncated`. (Deviation: NEL raised `TruncatedCompletion` and "empty completion" errors. That policy moves to NEL's own wrapper, §13.)

### 6.6 Per-subtask configuration (informative)

Each call takes its own endpoint, model, reasoning, provider and token cap, so an application assigns settings per subtask simply by calling with different arguments. The package adds no registry. The README MUST include an example like this:

```python
from modelspell import Endpoint, complete

LOCAL = Endpoint(kind="lmstudio")
CLOUD = Endpoint(kind="openrouter", api_key=key_from_ui)   # held in memory only

TASKS = {
    "extract": dict(endpoint=LOCAL, model="<lmstudio-model-key>", reasoning="off", max_tokens=4096),
    "review":  dict(endpoint=CLOUD, model="<author>/<model>", reasoning="high", max_tokens=16384,
                    provider={"order": ["<provider-slug>"], "allow_fallbacks": False}),
}

def run(task: str, prompt: str):
    cfg = dict(TASKS[task])
    return complete(cfg.pop("endpoint"), cfg.pop("model"), prompt, **cfg)
```

In v6 the README example also shows one advanced setting (for example `top_k` on the `reasoning="off"` task).

### 6.7 Generation settings: route support and wire names (added in v6)

#### 6.7.1 Support table (normative)

 "Supported" in this table, and throughout this spec, means **modelSpell accepts the argument and sends it under this name on this route**. Whether the backend applies it is a separate question (§6.7.3).

| Named argument | LM Studio Responses (reasoning `None`, `low`, `medium`, `high`) | LM Studio native (`reasoning="off"`) | OpenRouter (Chat Completions) | `openai_compat` (Chat Completions) |
|---|---|---|---|---|
| `reasoning` | `reasoning: {"effort": …}`; `None` omitted | `reasoning: "off"`, except M21-8 (§7.3) | `reasoning: {"effort": …}`; `off` sent as `none`; `None` omitted | refused for any non-`None` value |
| `max_tokens` | `max_output_tokens` | `max_output_tokens` | `max_tokens` | `max_tokens` |
| `temperature` | `temperature` | `temperature` | `temperature` | `temperature` |
| `top_p` | `top_p` (added in v7) | `top_p` | `top_p` | `top_p` |
| `top_k` | — | `top_k` | `top_k` | `top_k` (extension) |
| `min_p` | — | `min_p` | `min_p` | `min_p` (extension) |
| `repetition_penalty` | — | `repeat_penalty` | `repetition_penalty` | — (server names differ) |
| `presence_penalty` | — | — | `presence_penalty` | `presence_penalty` |
| `frequency_penalty` | — | — | `frequency_penalty` | `frequency_penalty` |
| `seed` | — | — | `seed` | `seed` |
| `stop` | — | — | `stop` (array) | `stop` (array) |
| `provider` | — | — | `provider` (mapping, normalized JSON) | — |

"—" means refused: a valid non-`None` value raises `UnsupportedSetting` before any network I/O (§6.7.2). An invalid value can raise `ConfigError` first, under the order of checks in §6.8.4. The table is the library's send-and-validate contract. It is not a claim about what any server applies (§6.7.3). `extra` remains an unvalidated escape hatch that can add or override any field except `model` and `stream`. It never changes the route and establishes nothing about server support.

Why each column is what it is:

- **OpenRouter.** Every field is documented on OpenRouter's parameters page, under these names.
- **LM Studio native.** LM Studio documents `temperature`, `top_p`, `top_k`, `min_p` and `repeat_penalty` for `POST /api/v1/chat`, and not `seed`, `stop`, `presence_penalty` or `frequency_penalty`. §7.2's rule applies: send only fields the backend documents for the route.
- **LM Studio Responses** (changed in v7). `temperature`, `max_tokens` and `top_p` are sent: LM Studio's Responses page refers to OpenAI's Responses reference for the fields it does not list, and that reference defines them (M21-2). The other seven are not sent, because neither LM Studio's Responses page nor OpenAI's reference defines them. **Consequence:** on this route a caller gets `temperature`, `max_tokens` and `top_p`. Setting `reasoning="off"` additionally exposes `top_k`, `min_p` and `repetition_penalty` through native chat. Neither LM Studio route sends `seed`, `stop`, `presence_penalty` or `frequency_penalty`. Changing routing to lift this is out of scope. A caller can still send fields through `extra`, with unverified effect.
- **`openai_compat`.** `top_p`, `presence_penalty`, `frequency_penalty`, `seed` and `stop` are part of the standard Chat Completions shape. `top_k` and `min_p` are **extensions**, included because llama-server and vLLM both use these names; a server that does not know them may refuse or ignore them. `repetition_penalty` is **excluded**: llama-server calls it `repeat_penalty` and vLLM `repetition_penalty`, and picking one name would silently do nothing on the other. A caller who knows its server uses `extra`.

**One table, three readers.** The support table is held in one place, the route modules, as a mapping from argument to wire name for each route. The setting checks (§6.8, shared by `check_settings()` and `complete()`), body building (§7) and `supported_settings()` (§6.9) all read that same mapping, so they cannot disagree (R14, R16). Where the mapping lives is guidance (§11); that there is only one is normative.

#### 6.7.2 Unsupported means refused, not dropped

A non-`None` argument that the route does not support raises `UnsupportedSetting` before any network I/O, so the server receives zero requests. The message names the argument and the route, for example: `top_k is not supported on the LM Studio Responses route (reasoning other than "off"); use reasoning="off", or pass it through extra (effect unverified)`. On the Responses route (M21-5, v7), the message suggests `reasoning="off"` only for a setting the native route sends (`top_k`, `min_p`, `repetition_penalty`), taken from the native route's table so it cannot drift. For a setting neither LM Studio route sends (`seed`, `stop`, `presence_penalty`, `frequency_penalty`) it says so, for example `seed is not supported on the LM Studio Responses route (reasoning other than "off") or the LM Studio native route; pass it through extra (effect unverified)`. Both forms say an `extra` field's effect is unverified: the route's documentation does not define these fields, and LM Studio accepts fields without error whether or not it uses them. Messages on other routes end "; pass it through extra". modelSpell never drops a setting silently: accepting it and leaving it out of the body would tell the caller the setting was sent when it was not. The existing `UnsupportedSetting` uses for `reasoning` on `openai_compat` and `provider` off OpenRouter keep their behaviour and messages.

#### 6.7.3 Sent is not the same as applied (documented limitation)

modelSpell guarantees only that a supported setting is **sent** under the right name. Whether the model applies it is up to the backend, the model and, on OpenRouter, the provider:

- **OpenRouter.** By default, a provider that does not support a parameter ignores it, with no error; pinning a provider and disabling fallbacks does not change this. `"require_parameters": true` in `provider=` makes OpenRouter route only to providers that declare support for every parameter in the request. That establishes declared support, not proof that every sampler changes every model's output. Ordinary completion normalizes the supplied policy as in §7.1 and adds no flags (M2-8).
- **`openai_compat`.** A server that does not know a field may refuse it or ignore it.
- **LM Studio native.** Behaviour for a model that cannot use a setting is undocumented.
- **LM Studio Responses** (v7). LM Studio accepts fields without error whether or not it uses them, so neither acceptance nor modelSpell's support says a setting is applied.

Nothing modelSpell returns claims a setting was applied. The README states this.

### 6.8 Setting checks (added in v6)

All checks run before key resolution and before any network I/O, through the same path as other validation errors, so redaction (§9.3) is unaffected. The generation checks are shared by the preflights and completion functions.

#### 6.8.1 Value checks (every route)

"Number" means `int` or `float`, not `bool`, and finite (§6.8.3).

| Argument | Rule | Error |
|---|---|---|
| `top_p` | number, 0 ≤ value ≤ 1 | `ConfigError` |
| `top_k` | `int` (not `bool`), ≥ 0 | `ConfigError` |
| `min_p` | number, 0 ≤ value ≤ 1 | `ConfigError` |
| `repetition_penalty` | number, ≥ 0 | `ConfigError` |
| `presence_penalty`, `frequency_penalty` | number | `ConfigError` |
| `seed` | `int` (not `bool`); no range | `ConfigError` |
| `stop` | a non-empty `list` or `tuple` of non-empty `str`. A bare `str` is refused, so `"END"` is never sent as `["E", "N", "D"]` or silently reinterpreted. | `ConfigError` |
| `temperature` | number, ≥ 0 | `ConfigError` |
| `max_tokens` | `int` ≥ 1 (not `bool`), as in §6.1 | `ConfigError` |

The ranges are each setting's meaning, not any backend's limit: `top_p` and `min_p` are probabilities; a top-k count cannot be negative and 0 conventionally disables it; a repetition penalty is a multiplier. `seed` has no range in modelSpell (llama-server uses −1 for a random seed); callers impose their own limits. `stop` is sent as a JSON array in the given order; modelSpell sets no limit on the number of sequences, because no backend documents one.

#### 6.8.2 Route range checks

Ranges a backend documents for its route, checked only on that route. A value outside them raises `ConfigError`, naming the argument, the range and the route.

| Argument | OpenRouter | LM Studio native | LM Studio Responses | `openai_compat` |
|---|---|---|---|---|
| `temperature` | ≤ 2 | ≤ 1 | — | — |
| `repetition_penalty` | ≤ 2 | — | n/a | n/a |
| `presence_penalty` | −2 to 2 | n/a | n/a | — |
| `frequency_penalty` | −2 to 2 | n/a | n/a | — |

"—" means no documented range, so only §6.8.1 applies. "n/a" means the setting is not supported on that route, so §6.7.2 refuses it before any range check.

**When a documented range changes** (one rule, also used by V2, §17). A range is kept as long as the backend documents it. It changes only on authoritative evidence (the backend's own documentation changed) or reproducible implementation evidence that the documented range is wrong (the server's source, or a reproducible test showing that values outside it are accepted *and* change the output). A backend merely accepting an out-of-range value (HTTP 200) is not enough, because it may clamp or ignore it. Every change is recorded in the design history with its evidence.

#### 6.8.3 Finiteness

Every numeric setting must be finite: `temperature` and the new numeric arguments. Infinity and NaN raise `ConfigError` before sending. (0.1.0 accepted `temperature=inf`, because `inf >= 0`, and `json.dumps` then wrote `Infinity`, which is not valid JSON.) Integer generation values also have to fit Python's active decimal digit limit. Both encoders use `int.__repr__`. When it raises `ValueError`, the shared checks raise `ConfigError` naming the setting without attaching the underlying exception.

#### 6.8.4 Order of checks

**The route and generation checks** shared by ordinary and tool entry points and selection:

1. `kind` is one of the three kinds (`ConfigError`).
2. `reasoning` is `None` or one of the four literals (`ConfigError`), and is `None` for `openai_compat` (`UnsupportedSetting`).
3. Route selection, using §6.3's rule.
4. For each generation setting that is not `None`, in the order `max_tokens`, `temperature`, `top_p`, `top_k`, `min_p`, `repetition_penalty`, `presence_penalty`, `frequency_penalty`, `seed`, `stop`:
   1. the value check (§6.8.1);
   2. if the route does not support it, `UnsupportedSetting` (§6.7.2);
   3. the route range check (§6.8.2);
   4. the integer encoding check (§6.8.3).
5. `provider` is given only for `openrouter` (`UnsupportedSetting`), and is a mapping (`ConfigError`).

So for each argument the value check comes before support: a malformed value is reported as malformed even on a route that would refuse the argument anyway, which keeps the error stable when the caller changes route.

**Ordinary completion validation.** `check_completion()` and `complete()` check the endpoint type and model ID, run the route and generation checks above, prepare the typed provider policy (§7.1), and validate `timeout`, retry count, retry wait and `idle_timeout`, in that order. `complete()` then checks `extra`, callbacks, `cancel`, `on_retry` and messages, and resolves the key (§4.2). An already-cancelled handle raises `Cancelled(sent=False)` after pre-send validation and before socket creation (M30-7).

### 6.9 Offline preflights and `supported_settings()`

```python
def supported_settings(
    kind: Literal["lmstudio", "openrouter", "openai_compat"],
    reasoning: Literal["off", "low", "medium", "high"] | None = None,
) -> frozenset[str]

def check_settings(
    kind: Literal["lmstudio", "openrouter", "openai_compat"],
    *,
    reasoning=None, max_tokens=None, temperature=None, top_p=None, top_k=None, min_p=None,
    repetition_penalty=None, presence_penalty=None, frequency_penalty=None, seed=None, stop=None,
    provider=None,
) -> None   # parameter types as in complete()

def check_completion(
    endpoint: Endpoint, model: str | ModelInfo, *,
    reasoning=None, max_tokens=None, temperature=None, top_p=None, top_k=None, min_p=None,
    repetition_penalty=None, presence_penalty=None, frequency_penalty=None, seed=None, stop=None,
    provider=None, timeout=900.0, rate_limit_retries=0, max_retry_wait=30.0, idle_timeout=None,
    **unknown,
) -> None   # parameter types as in complete()
```

All three preflights run without credential lookup, environment access, discovery or network calls. `supported_settings()` and `check_settings()` take a kind string and can run before an endpoint is built.

**`supported_settings()`** returns the names of the generation settings modelSpell accepts and sends on the route chosen by this `kind` and `reasoning`. A call that passes any other generation setting as non-`None` raises `UnsupportedSetting`. It never contains `endpoint`, `model`, `input`, `extra`, `timeout`, `on_text` or `on_reasoning`, which are always accepted. It says nothing about whether a model, provider or server applies a setting. It raises exactly what `complete()` would for the same `kind` and `reasoning`: `ConfigError` for an unknown value, `UnsupportedSetting` for `openai_compat` with a reasoning value.

| `kind` | `reasoning` | Route | Result |
|---|---|---|---|
| `lmstudio` | `None`, `low`, `medium`, `high` | `responses` | `{reasoning, max_tokens, temperature, top_p}` |
| `lmstudio` | `off` | `lmstudio_native` | `{reasoning, max_tokens, temperature, top_p, top_k, min_p, repetition_penalty}` |
| `openrouter` | any | `chat_completions` | `{reasoning, max_tokens, temperature, provider, top_p, top_k, min_p, repetition_penalty, presence_penalty, frequency_penalty, seed, stop}` |
| `openai_compat` | `None` | `chat_completions` | `{max_tokens, temperature, top_p, top_k, min_p, presence_penalty, frequency_penalty, seed, stop}` |

**`check_settings()`** checks the route, generation values and typed provider JSON using the same code as `complete()`. Its scope is limited to those settings.

**`check_completion()`** checks the resolved target and all typed configuration shared with `complete()`, including transport options. It rejects the first unknown keyword in sorted order with `ConfigError` before validating typed values. This includes call-only options such as input, callbacks, cancellation, `extra` and tools. An unknown keyword on `complete()` still raises `TypeError`.

**`check_tool_request()`** checks kind, generation settings, tool definitions, the tool provider policy and retry limits (§21.1). Timeout and transcript validation are part of the tool call.

Each preflight returns `None` on success and raises the same exception type and message as its completion entry point for shared invalid arguments. The host handles server acceptance, model-specific requirements and permission to send. A host can preflight before committing an HTTP status or invoking provider selection (§10.4).

### 6.10 Cancellation handle (added in v8)

```python
class CancelHandle:
    """Cancels the complete() calls it is passed to. Thread-safe; cancel() never blocks."""
    def __init__(self) -> None: ...
    def cancel(self) -> None: ...
    @property
    def cancelled(self) -> bool: ...
```

- **Created by the caller,** with no arguments, on any thread. Not a dataclass; hashable by identity; `repr` is `CancelHandle(cancelled=False)`. It holds no sockets between calls.
- **`cancel()`** may be called from any thread, including from inside a callback of a call it cancels, any number of times, before, during or after any call. It returns at once: it sets a flag and shuts down the sockets of the calls currently using the handle, all non-blocking, under a short lock. It never waits for a callback. A second `cancel()` does nothing.
- **`cancelled`** is `True` once `cancel()` has been called. There is no reset; to start again, create a new handle.
- **Sharing.** One handle may be passed to any number of calls, in turn or at the same time (M30-1). `cancel()` cancels every call using it at that moment, and every later call fails at once.
- **No notification API.** A handle cannot be linked to other handles and offers no callbacks or waits.

`complete(..., cancel=None)`: validated last among §6.1's arguments (`ConfigError("cancel must be None or a CancelHandle")`). Every pre-send error that does not depend on timing (argument errors, input errors, the missing OpenRouter key) is raised before cancellation is considered (M30-7). Without a handle the call behaves exactly as in 0.2.1, except that a `Cancelled` raised by a callback carries `sent=True`.

#### 6.10.1 What cancellation does at each stage

**Cancellation takes effect** when `cancel()` sets the handle's flag, under the handle's lock, while the call has not yet reached its commit point (§6.10.2). From that moment no socket of the call is connected anew, no request byte is written for the first time, and no fragment is admitted (§6.10.3).

**The bound.** Each stage below ends within 1 second of `cancel()` in the offline tests (C1). The bound covers modelSpell's own transport and parsing work. It does not cover name resolution (which ends when the resolver returns) or a callback that was already admitted when cancellation took effect (`complete()` ends promptly once that callback returns).

| Stage when cancellation takes effect | How the call ends | `sent` | `partial` |
|---|---|---|---|
| Before `complete()` checks the handle (already cancelled, including a reused handle) | `Cancelled` at the pre-send check. No socket is created. | `False` | empty |
| Resolving the host name | Resolution cannot be interrupted. When it returns, `Cancelled` before any socket connects. | `False` | empty |
| Between connection attempts to several resolved addresses | `Cancelled` before the next attempt starts. | `False` | empty |
| TCP connect, proxy `CONNECT` tunnel, TLS handshake | The socket is shut down; `Cancelled`. | `False` | empty |
| Writing the request | The socket is shut down; `Cancelled`. Part of the request may have reached the server. | `True` | empty |
| Waiting for response headers | `Cancelled`. | `True` | empty |
| Streaming: before the first fragment, or between fragments | `Cancelled` at the next read, or when the next already-received fragment is refused admission. | `True` | the fragments admitted before cancellation took effect |
| Non-streaming: reading the body | `Cancelled`. | `True` | empty |
| Reading an HTTP error body (status ≥ 300) | `Cancelled`, not the `BackendError` or `AuthError` it would have become. | `True` | empty |
| After the commit point | No effect. The call returns its `Result`, or raises the error its parsing produces. | — | — |

`partial` is a `Result` as §8.10 defines it: the admitted text and reasoning, `finish_reason="cancelled"`, `truncated=False`, `usage=None`, `cost=None`, `raw_usage=None`, `transport` of the selected route, and whatever `model`, `provider` and `response_id` had been seen. "Empty" means `text=""` and `reasoning=None`.

**`Cancelled.sent`** (M30-4). `False` guarantees that no byte of the completion request was written when cancellation took effect; writing begins after the TCP connection, any proxy tunnel and any TLS handshake are complete, and the `CONNECT` request to a proxy does not count. `True` means writing had begun, so the server **may** have received some or all of the request; it is not proof of delivery. For a plain-HTTP proxy, writing the request to the proxy counts. Messages are fixed and carry no backend text: `"cancelled before sending"` when `sent` is `False`, `"cancelled"` otherwise.

#### 6.10.2 One ending: the commit point

Each call ends exactly one way. Each call has a **commit point**, decided under the handle's lock (M30-3):

| Call | Commit point |
|---|---|
| Chat Completions, streaming | `[DONE]` read; or end of the stream reached while not cancelled (0.2.1's rules then decide between a `Result` and "stream ended before completion") |
| Responses, streaming | The terminal event with its `response` payload (§8.7) |
| LM Studio native, streaming | `chat.end` with its `result` payload (§8.8) |
| Any route, non-streaming | The whole body read according to HTTP framing |

1. **Before the commit point,** if the handle is cancelled when the call reaches the commit point, or when any package error is about to propagate, the call raises `Cancelled` instead. This covers end of input and the errors a shut-down socket produces (`RemoteDisconnected`, `ConnectionResetError`, `SSLEOFError`, `IncompleteRead`, "stream ended before completion").
2. **After the commit point,** `cancel()` has no effect on the call: its sockets are not shut down, and it returns its `Result` or raises whatever its parsing raises. This includes callbacks made after the terminal event: the Responses final-only fallback (§8.7, S9) still admits and calls `on_text` even if `cancel()` arrives during it.
3. **A `cancel()` after `complete()` has returned or raised** has no effect on that call.

#### 6.10.3 Callbacks: admission

Every streamed fragment passes an **admission point** before it is added to the accumulator or passed to a callback (M30-5). Admission is decided under the handle's lock: if cancellation has taken effect and the call has not committed, the fragment is refused and the call raises `Cancelled`. Otherwise the fragment is admitted, the lock is released, and then the fragment is added and its callback invoked.

- No fragment is admitted after cancellation takes effect, so no callback for such a fragment starts.
- At most one callback can start or run after `cancel()` returns: the one whose fragment was admitted just before. The handle's lock is never held while caller code runs, so a callback may itself call `cancel()`.
- `complete()` returns promptly once that callback returns; if it blocks, `complete()` blocks with it.
- **`partial`, per channel.** `partial.text` is every text fragment admitted before cancellation took effect, and `partial.reasoning` the same for reasoning (or `None` if empty). Where `on_text` is installed, `partial.text == "".join(on_text arguments)`; likewise for `on_reasoning`. A channel without a callback keeps 0.2.1's accumulation, up to the admission point.
- Cancellation by raising from a callback is unchanged: the same exception object propagates, now with `sent=True`.
- Any other exception raised by a callback propagates unchanged, whether or not the handle is cancelled, including a `ModelSpellError` subclass: modelSpell tells a callback's exception from its own by identity, never by class.


### 6.11 Opt-in HTTP 429 recovery (added in v9)

`complete()` and `complete_with_tools()` (§21) take `rate_limit_retries=0`, `max_retry_wait=30.0` and `on_retry=None`, all keyword-only, backed by one private retry loop. With the default `rate_limit_retries=0` a call makes at most one request, exactly as in 0.3.0. An opted-in call makes at most `1 + rate_limit_retries` requests. Discovery and the developer UI keep their defaults (no retries).

- **What is retried.** Only a genuine transport HTTP 429 to the current attempt's POST, before any response body is read, so before any model output or callback. The origin is an identity marker set only by `_http.py`'s HTTP-error mapping; a callback raising `BackendError(status=429)`, or a streamed error event carrying a 429-like code, is never retried. Every other HTTP status, malformed responses, timeouts, connection failures and uncertain outcomes propagate on the first attempt. Exhaustion raises the last redacted `BackendError(status=429)`. `complete_with_tools()` retries the model request only; executing tool calls is the caller's.
- **Waiting.** Before attempt *n* + 1 the delay is the greater of the nominal backoff (1, 2, then 4 seconds) and a valid `Retry-After` (non-negative integer delta-seconds, or an HTTP-date relative to now; a past date counts as 0). A malformed, empty or over-64-character header uses the nominal backoff. `max_retry_wait` caps the cumulative wait between attempts: if the next delay would exceed the remaining allowance, the last 429 is raised at once without waiting. `max_retry_wait=0` therefore makes no retries.
- **Bounds.** Timeouts accept non-boolean integers or finite floats greater than zero and at most 1,000,000 seconds. Retry wait accepts the same types and upper bound and permits zero. Explicit `None` is invalid for all three transport options.
- **Timeout.** Every attempt gets the original `timeout` (default 900 s) with the semantics of §9.4. A run deadline remains the caller's, through a `CancelHandle`.
- **Cancellation.** The backoff wait is interruptible through `CancelHandle`: `cancel()` wakes it at once and the call raises `Cancelled`. `Cancelled.sent` is `True` if any attempt may have sent bytes. Cancellation before a later attempt connects behaves as §6.10 for that attempt. Retry state is per invocation; concurrent calls share nothing.
- **`on_retry`.** Called with a frozen `RetryEvent(attempt, next_attempt, delay, status)` before each wait: one-based attempt numbers, `delay` in seconds, `status` the HTTP status (429). The event describes a scheduled retry, which may still be cancelled before it is sent. An exception from `on_retry` propagates unchanged and nothing more is sent; a `Cancelled` it raises gets `partial` and `sent` as for a callback.
- **One prepared request.** The body is encoded once; every attempt sends the same bytes, credentials, destination, generation settings, routing policy and stream mode. OpenRouter's supplied fallback policy is preserved, so a provider may still choose among the endpoints that policy allows.
- **Budgets.** A caller with paid-request or run budgets reserves up to `1 + rate_limit_retries` attempts when it has no exact send accounting. Classification of shared capacity and account limits is left to downstream diagnostics on the final redacted error.

---

## 7. Wire formats: request bodies

All requests are `POST`, with these headers:

```
Content-Type: application/json
Authorization: Bearer <key>        # only if a key resolves (§4.2)
<endpoint.headers...>
```

The body is `json.dumps(body).encode("utf-8")`. Key order in the body is irrelevant; tests compare parsed dicts.

### 7.1 Chat Completions (`openrouter`, `openai_compat`)

This ports NEL `_payload()`'s `chat` branch and `_reasoning_request()`.

```python
body = {"model": model, "messages": [...], "stream": streaming}
# every supported, non-None generation setting from §6.7, under its wire name:
for arg, wire in FIELDS[kind].items():   # openrouter: 10 fields; openai_compat: 9 (no repetition_penalty)
    if settings[arg] is not None:
        body[wire] = list(settings[arg]) if arg == "stop" else settings[arg]
# openrouter only:
if policy is not None:      body["provider"] = policy              # prepared JSON payload
if reasoning is not None:   body["reasoning"] = {"effort": EFFORT[reasoning]}
```

`EFFORT = {"off": "none", "low": "low", "medium": "medium", "high": "high"}`

OpenRouter accepts `none` as an effort value and treats it as reasoning disabled. NEL's `"none"` setting produced exactly `{"effort": "none"}`.

For ordinary requests, a typed `provider` mapping is deep-snapshotted before request construction. Nested mappings become dicts with string keys in their original order and tuples become JSON arrays. Finite `Decimal` values convert to finite floats at standard JSON precision. Cycles, unsupported types or numeric subclasses, non-string keys, non-finite numbers and other standard JSON encoding failures raise the same fixed `ConfigError` without attaching the underlying validation exception. An omitted policy stays omitted and an empty mapping sends an empty object. Endpoint tags are preserved verbatim. A known slug can be passed directly, for example `provider={"order": ["deepinfra/turbo"]}`. Tool requests use the exact encoder (§21.4).

### 7.2 LM Studio Responses (`lmstudio`, reasoning `None`/`low`/`medium`/`high`)

This ports NEL `_payload()`'s `responses` branch.

```python
body = {"model": model, "input": [...messages as dicts...], "stream": streaming}
if temperature is not None: body["temperature"] = temperature
if max_tokens is not None:  body["max_output_tokens"] = max_tokens
if top_p is not None:       body["top_p"] = top_p                       # v7 (M21-1)
if reasoning is not None:   body["reasoning"] = {"effort": reasoning}   # low|medium|high
# nothing else: every other sampling argument is refused before this point (§6.7)
```

System messages stay inside `input` with `role: "system"`, as in NEL. ModelSpell never adds `previous_response_id`, and does not send `store` on this route.

**Rule (reworded in v7, M21-2): send the generation settings the backend documents for the selected route.** Where the route's page refers to another API's reference for fields it does not list, the generation settings that reference defines count as documented for the route. Nothing else is sent: a setting neither documented nor defined by that reference is refused (§6.7.2). The rule covers the named generation settings only; `store` is a retention policy, decided as follows. LM Studio documents `store` for native chat (§7.3), so the native route sends `store: false` by default. LM Studio's Responses documentation describes `previous_response_id` but does not document `store`, so the Responses route sends no `store` field.

**Server-side retention.** Not adding `previous_response_id` does not make the server stateless. LM Studio's `/v1/responses` supports `previous_response_id`, so it can retain responses server-side; how long, and whether that can be disabled, is undocumented. Any retention happens on the user's own LM Studio server, not a third party's. The README MUST state that:

- Responses-route retention is backend-dependent and undocumented.
- `extra={"store": False}` can carry the field (§6.4), but whether LM Studio honours it on this route is unverified.

No live check decides this default. An HTTP 200 would show only that the server accepted the field, not that storage was disabled.

### 7.3 LM Studio native chat (`lmstudio`, reasoning `"off"`)

This ports NEL `_payload()`'s `lmstudio-native` branch and `_lmstudio_native_prompt()`, with `store: false` by default (#14) and the conditional reasoning field (M21-8).

```python
system_prompt, user_input = flatten(messages)
body = {"model": model_id, "input": user_input, "store": False, "stream": streaming}
if body_reasoning is not None: body["reasoning"] = body_reasoning
if temperature is not None:  body["temperature"] = temperature
if max_tokens is not None:   body["max_output_tokens"] = max_tokens
# v6: top_p -> top_p, top_k -> top_k, min_p -> min_p, repetition_penalty -> repeat_penalty (if not None)
if system_prompt is not None: body["system_prompt"] = system_prompt
```

**M21-8:** route selection still uses the caller's `reasoning="off"`. Set `body_reasoning` to that
value, except when the caller passed a `ModelInfo` whose `reasoning_options` is `None` or empty:
then omit the field, because the model has nothing to turn off and LM Studio refuses it. String
models behave as before. Non-empty options, including `("on",)`, still send `"reasoning": "off"`;
there is no client-side refusal for a missing `"off"` option. `supported_settings()` and
`check_settings()` are unchanged (M21-9). The library never discovers or caches capabilities itself;
it uses only the entry passed by the caller (M2-16). `extra` still merges last (§6.4).

`flatten(messages)` is ported **exactly**:

1. `system_parts` is the contents of all `system` messages, in order. `system_prompt = "\n\n".join(p for p in system_parts if p)`, or `None` if that join is empty.
2. `conversation` is all non-system messages, in order.
3. If `conversation` has exactly one message and its role is `user`, then `user_input` is that message's content.
4. Otherwise `user_input = "\n\n".join(f"[{m.role.upper()}]\n{m.content}" for m in conversation)`.

**Why this route flattens.** LM Studio's native `input` accepts a string, or an array of text and image items. It does not accept role-tagged turns. True multi-turn conversation on this route requires `previous_response_id`, which needs `store: true` and server-side state, and that is incompatible with a stateless library. Flattening plus `store: false` is the consistent pair.

**Documented limitation.** On this route, multi-turn history is flattened into one text input, and the original role structure is not preserved. NEL's repair loop depends on this behaviour (`automatic_marking.py` sends system, user, assistant, user), and NEL's test `test_native_retry_history_is_preserved_as_text_input` asserts it. `Result.transport == "lmstudio_native"` tells the caller this route ran. The README MUST state prominently that `reasoning="off"` on LM Studio changes three things: the protocol, the conversation representation, and storage.

**Storage (deviation #14).** `store: false` is sent by default, so LM Studio does not keep the chat. As a consequence, by default the response carries no `response_id`, and `Result.response_id` is `None` on this route. A caller who wants the server to keep the chat can pass `extra={"store": True}`, which overrides the default (§6.4).

### 7.4 Golden request examples (MUST match exactly as parsed JSON)

G1, G2, G5, G7 and G9 were generated by running NEL's `_endpoint()` and `_payload()` at the pinned commit, so they are NEL parity checks. G3 and G4 are NEL's output plus `"store": false` (deviation #14). For G7, NEL itself needs a non-localhost host to reach its generic route (§14 #13). G6 and G8 cover new behaviour (§6.1, §6.4).

Each example uses `model="m"` and these messages unless it says otherwise:

`MSGS = [{"role":"system","content":"sys"},{"role":"user","content":"task"}]`

**G1** — `lmstudio`, `reasoning=None`, `temperature=0.0`, `max_tokens=8192`, non-streaming:

```
POST http://localhost:1234/v1/responses
{"model":"m","input":MSGS,"temperature":0.0,"max_output_tokens":8192,"stream":false}
```

**G2** — `lmstudio`, `reasoning="high"`, `temperature=0.0`, `max_tokens=8192`, streaming:

```
POST http://localhost:1234/v1/responses
{"model":"m","input":MSGS,"temperature":0.0,"max_output_tokens":8192,"stream":true,"reasoning":{"effort":"high"}}
```

**G3** — `lmstudio`, `reasoning="off"`, `temperature=0.0`, `max_tokens=16384`, non-streaming. Input is `sys`, then `user:original`, `assistant:bad output`, `user:repair feedback`:

```
POST http://localhost:1234/api/v1/chat
{"model":"m",
 "input":"[USER]\noriginal\n\n[ASSISTANT]\nbad output\n\n[USER]\nrepair feedback",
 "temperature":0.0,"max_output_tokens":16384,"reasoning":"off","store":false,"stream":false,
 "system_prompt":"sys"}
```

**G4** — `lmstudio`, `reasoning="off"`, input = `MSGS`: the body has `"input":"task"`, `"system_prompt":"sys"` and `"store":false`.

**G5** — `openrouter`, `reasoning="off"`, `temperature=0.2`, `max_tokens=4096`, `provider={"order":["deepinfra"],"allow_fallbacks":False}`, streaming:

```
POST https://openrouter.ai/api/v1/chat/completions
{"model":"m","messages":MSGS,"temperature":0.2,"max_tokens":4096,"stream":true,
 "provider":{"order":["deepinfra"],"allow_fallbacks":false},"reasoning":{"effort":"none"}}
```

**G6** — `openrouter`, all optional arguments `None`, non-streaming:

```
{"model":"m","messages":MSGS,"stream":false}
```

**G7** — `openai_compat`, `base_url="http://localhost:8080/v1"`, `temperature=0.0`, `max_tokens=512`:

```
POST http://localhost:8080/v1/chat/completions
{"model":"m","messages":MSGS,"temperature":0.0,"max_tokens":512,"stream":false}
```

**G8** — G7 with `extra={"chat_template_kwargs":{"enable_thinking":False},"max_tokens":256}`: the body gains `chat_template_kwargs`, and `max_tokens` becomes `256`.

**G9** — a `lmstudio` endpoint with `base_url="http://host:1234/v1/"` and `reasoning="off"`: the URL is `http://host:1234/api/v1/chat`.

Added in v6 (the exact bodies are in `tests/golden/requests.json`):

**G10** — `openrouter`, streaming, with `temperature`, `max_tokens` and all eight sampling arguments (`stop` given as a list): every one appears under its own name; `stop` is a JSON array.

**G11** — `lmstudio`, `reasoning="off"`, with `top_p`, `top_k`, `min_p` and `repetition_penalty`: the native body carries `top_p`, `top_k`, `min_p` and `repeat_penalty`.

**G12** — `openai_compat` with its seven sampling arguments (`seed=-1`): each under its own name; no `repetition_penalty`.

Added in v7:

**G13** — `lmstudio`, `reasoning="low"`, streaming, with `temperature=1.0`, `top_p=0.9` and `max_tokens=256`: the Responses body carries `temperature`, `max_output_tokens`, `top_p` and `reasoning: {"effort": "low"}`.

**Compatibility.** Calls that pass none of the v6 arguments, with a finite in-range `temperature`, send requests to the same URLs with equal JSON bodies as 0.1.0: G1–G9 are unchanged. `extra` is still merged last (§6.4) and may override or add any of the v6 fields; it can override a value the setting checks approved, which is deliberate backward compatibility. `supported_settings()` and `check_settings()` describe the named arguments only and say nothing about what `extra` may carry.

---

## 8. Wire formats: responses

### 8.1 `Result` and `Usage`

```python
@dataclass(frozen=True)
class Usage:
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    reasoning_tokens: int | None = None
    cached_input_tokens: int | None = None
    cache_write_tokens: int | None = None

@dataclass(frozen=True)
class Result:
    text: str                                   # "" allowed
    reasoning: str | None                       # None when no reasoning text was produced
    usage: Usage | None                         # None when the backend reported none
    cost: float | None                          # USD; OpenRouter only; never 0.0 as a placeholder
    finish_reason: str | None                   # backend-reported; always None on lmstudio_native (§8.8)
    truncated: bool
    model: str | None                           # as reported by the backend
    provider: str | None                        # OpenRouter's upstream provider name, if reported
    response_id: str | None                     # None on lmstudio_native by default (store: false, §7.3)
    transport: Literal["chat_completions", "responses", "lmstudio_native"]
    reasoning_details: tuple[dict, ...] | None = field(hash=False)  # raw structured reasoning items, opaque
    raw_usage: dict | None = field(hash=False)  # backend's usage object (or native `stats`), verbatim
```

`reasoning_details` and `raw_usage` have no default; `field(hash=False)` only excludes them from `__hash__`. `repr(Result)` is the dataclass default. It contains no secret the package supplied; data a backend echoes is outside the guarantee (§4.3).

### 8.2 Usage normalisation

Usage parsing ports NEL's `normalize_provider_usage()`, with one fix (marked **fix**). A field is set only when its value is an `int` ≥ 0 and not a `bool`; otherwise it is `None`. If every field is `None`, `Result.usage` is `None`.

**Chat Completions and Responses** (`document["usage"]` must be a dict):

| `Usage` field | Source keys, first present wins |
|---|---|
| `input_tokens` | `prompt_tokens`, `input_tokens` |
| `output_tokens` | `completion_tokens`, `output_tokens` |
| `total_tokens` | `total_tokens`; else `input + output` when both are set |
| `reasoning_tokens` | `completion_tokens_details.reasoning_tokens`, then **fix:** `output_tokens_details.reasoning_tokens` |
| `cached_input_tokens` | `prompt_tokens_details.cached_tokens`, then **fix:** `input_tokens_details.cached_tokens` |
| `cache_write_tokens` | `prompt_tokens_details.cache_write_tokens` |

**Cost** (OpenRouter only): `usage.cost`, when it is an `int`/`float` ≥ 0 and not a `bool`, becomes `Result.cost` as a `float`. For all other kinds, `Result.cost` is always `None`. No request flag is needed: OpenRouter returns cost in `usage` by default, and NEL sends none.

**LM Studio native** (`document["stats"]` must be a dict; ports `_lmstudio_native_usage()`):

| `Usage` field | Source |
|---|---|
| `input_tokens` | `stats.input_tokens` |
| `output_tokens` | `stats.total_output_tokens` |
| `total_tokens` | `input + output` when both are set |
| `reasoning_tokens` | `stats.reasoning_output_tokens` |

`raw_usage` is the `usage` dict (or `stats` dict) copied as received.

### 8.3 Reasoning text helpers (port verbatim)

Port these NEL functions unchanged, as private helpers:

- `_text_fragment(value)`: if `value` is a string, return it. If it is a list, concatenate its string items and its dict items' `text` or `content` strings. Otherwise return `""`.
- `_reasoning_details_fragment(details)`: if `details` is not a list, return `""`. Otherwise prefer the `text` of items whose type is not `reasoning.encrypted`. If no item has text, fall back to concatenating `summary` strings.
- `_reasoning_fragment(delta)`: return the structured `reasoning_details` text if there is any. Otherwise return the first non-empty value of `reasoning`, `reasoning_content`, `thinking` (via `_text_fragment`). Never concatenate these aliases, because some providers mirror the same text in several of them.

### 8.4 Chat Completions — non-streaming

This ports `_complete_chat_nonstreaming()`. The changes are that no exception is raised for empty text or `length`, and the new fields.

- `choice = document["choices"][0]`; `message = choice["message"]`. A missing key or wrong type raises `ResponseFormatError`.
- `text` = `message["content"]` if it is a `str`; `""` if it is `None` or absent. Any other type raises `ResponseFormatError`.
- `reasoning` = `_reasoning_fragment(message)`, or `None`.
- `reasoning_details` = `tuple(message["reasoning_details"])` if it is a list, else `None`.
- `finish_reason` = `choice.get("finish_reason")` as `str`, or `None`.
- `truncated` = `finish_reason == "length"`.
- `model` = `document.get("model")` if it is a `str`.
- `provider` = `document.get("provider")` if it is a `str`.
- `response_id` = `document.get("id")` if it is a non-empty `str`. This ports `model_usage.generation_id()`.
- `usage` and `cost` per §8.2.

### 8.5 Chat Completions — streaming

This ports `_complete_chat_streaming()`, with the changes marked.

SSE line handling is shared by all routes (§8.9). For each JSON `document`:

1. **Change:** if `document.get("error")` is truthy, or any choice has `finish_reason == "error"`, close the connection and raise `BackendError(status=200, body=<redacted error JSON>)`. OpenRouter reports mid-stream errors this way, including in streams that consist of only the error chunk. NEL ignored these and returned partial text as success.
2. If `usage` is present (§8.2), keep it. A later value overwrites an earlier one.
3. If `id` is a non-empty `str`, keep it as `response_id`. Likewise keep `model` and `provider` when they are strings.
4. `choices = document.get("choices")`. If it is not a non-empty list, continue. `choice = choices[0]`; `delta = choice.get("delta") or {}`.
5. `r = _reasoning_fragment(delta)`. If non-empty, append it to reasoning and call `on_reasoning(r)`.
6. If `delta["reasoning_details"]` is a list, extend the `reasoning_details` accumulator with it.
7. `t = _text_fragment(delta.get("content"))`. If non-empty, append it to text and call `on_text(t)`.
8. If `choice.get("finish_reason")` is not `None`, set `finish_reason = str(...)`.
9. `"[DONE]"` ends reading.

**This route does not stop at `finish_reason`.** On OpenRouter, the final usage chunk arrives after the choice that carries `finish_reason` (S5). The route therefore reads until `[DONE]` or the end of the body, unlike the Responses and native routes, which stop at their terminal event (§8.7, §8.8).

After the stream:

- If no JSON event was received, raise `BackendError("provider returned no SSE events")`. **Change:** NEL fell back to non-streaming here.
- **Change:** if neither `[DONE]` nor any `finish_reason` was seen, raise `BackendError("stream ended before completion")`. A dropped connection must not look like success.
- `truncated = finish_reason == "length"`.

### 8.6 Responses — non-streaming

This ports `_responses_output()`, `_responses_reasoning()`, `_responses_reasoning_details()`, `_responses_finish_reason()` and `_responses_is_truncated()` verbatim.

- `text`: for each `output` item with `type == "message"`, for each `content` part with `type` in `{"output_text", "text"}`, concatenate its `text`.
- `reasoning`: for each `output` item with `type == "reasoning"`, take the first non-empty `_text_fragment` of its `summary`, `content` or `text` keys, and concatenate across items. `None` if empty.
- `reasoning_details`: tuple of the `output` items with `type == "reasoning"`, or `None`.
- `finish_reason`: if `status == "incomplete"`, then `incomplete_details.reason`, or `"incomplete"` if that is absent. If `status == "completed"`, then `"stop"`. Otherwise `status`, or `None` if `status` is absent.
- `truncated`: `status == "incomplete"` and `incomplete_details.reason` (lower-cased) is in `{"max_output_tokens", "max_tokens", "length"}`.
- If `status` is `"failed"` or `"cancelled"`, raise `BackendError`, with `document.get("error")` redacted in the body.
- `model` = `document.get("model")`; `response_id` = `document.get("id")`; `usage` per §8.2; `cost = None`; `provider = None`.

### 8.7 Responses — streaming

This ports `_complete_responses_streaming()` and `_responses_event_reasoning()`. For each JSON `document`, let `etype = document.get("type")`:

1. If `etype == "response.output_text.delta"`: `t = _text_fragment(document["delta"])`. If non-empty, append it to text and call `on_text(t)`.
2. Otherwise, if `etype` lower-cased contains `"reasoning"` and ends with `".delta"`: `r = _text_fragment(document["delta"])`. If non-empty, append it to reasoning and call `on_reasoning(r)`. (This is NEL's rule. It covers both reasoning-text and reasoning-summary deltas.)
3. **Change:** if `etype == "error"`, close the connection and raise `BackendError` with the redacted event.
4. If `document["response"]` is a dict (`nested`), update `response_id`, `model` and `usage` from it. If `etype` is in `{"response.completed", "response.incomplete", "response.failed"}`, set `final = nested` and **stop reading** (deviation #18). Leave the loop without waiting for the end of the HTTP body, then apply the after-stream rules below. A terminal event without a dict `response` does not set `final` and does not stop reading.
5. `"[DONE]"` is skipped, not treated as terminal (NEL behaviour).

**Why stop at the terminal event.** LM Studio's Responses documentation lists `response.completed` but does not say what follows it. Stopping on the event means a finished generation does not depend on how promptly the server, or a proxy, closes the body. Otherwise a slow close could delay the result or turn it into a `RequestTimeout`.

After the stream:

- If no JSON event was received, raise `BackendError("provider returned no SSE response events")`.
- If no text was streamed and `final` is set, take `text = _responses_output(final)`. If it is non-empty, call `on_text(text)` once, so the callbacks always reproduce `Result.text`.
- If no reasoning was streamed and `final` is set, take `reasoning = _responses_reasoning(final)`. If it is non-empty, call `on_reasoning(reasoning)` once.
- `finish_reason`, `truncated` and `reasoning_details` come from `final` (or `{}`), as in §8.6.
- If `final["status"]` is `"failed"`, raise `BackendError`.
- **Change:** if `final` is `None` (no completion event), raise `BackendError("stream ended before completion")`.

### 8.8 LM Studio native — non-streaming and streaming

This ports `_lmstudio_native_output()`, `_lmstudio_native_usage()`, `_lmstudio_native_generation_id()` and `_complete_lmstudio_native_streaming()`.

**Output parsing.** This applies to the response body, or to `chat.end.result` when streaming. For each `output` item:

- `type == "message"` with a string `content` → text.
- `type == "reasoning"` with a string `content` → reasoning, and the item is appended to `reasoning_details`.
- All other item types are ignored.

**Metadata:**

- `response_id` = `response_id` if it is a non-empty `str`, else `None`. With `store: false` (§7.3), LM Studio omits it, so this is normally `None`.
- `model` = `model_instance_id` if it is a `str`.
- `usage` per §8.2 (native); `cost = None`; `provider = None`.

**Truncation is a heuristic (deviation #8).** This API reports no stop reason. Let `cap` be the effective token cap (§6.4). Then:

```python
truncated = (cap is not None and usage is not None
             and usage.output_tokens is not None and usage.output_tokens >= cap)
finish_reason = None   # always, on this route
```

The package does not synthesise a `finish_reason` on this route. `truncated` is an inference, not a backend-reported fact, and the README MUST document both kinds of error:

- **False positive:** a response that ends naturally at exactly the cap reports `truncated=True`.
- **False negative:** when the backend reports no usage, `truncated` is `False` even if the output was cut.

NEL always reported `"stop"` and never detected truncation on this route.

**Streaming events.** The SSE `event:` lines are ignored; dispatch on the JSON `type` field:

| `type` | Action |
|---|---|
| `message.delta` | `content` string → text, `on_text` |
| `reasoning.delta` | `content` string → reasoning, `on_reasoning` |
| `error` | Record `error.message`, or `error.type`, or a default message. **Do not stop reading**, because `chat.end` still follows with whatever was generated. |
| `chat.end` | If `document["result"]` is a dict: set `final` to it and **stop reading** (deviation #18), without waiting for the end of the HTTP body. A `chat.end` without a dict `result` does not set `final` and does not stop reading. |
| anything else (`chat.start`, `model_load.*`, `prompt_processing.*`, `*.start`/`*.end`) | Ignore |

After the stream:

- If no JSON event was received, raise `BackendError("provider returned no SSE native chat events")`.
- If `final` is set: fill text from it if no text was streamed, and likewise reasoning. Call each callback once in that case. Take usage, `response_id` and `model` from `final`.
- If an error was recorded, raise `BackendError(<redacted message>)`. This happens after `final` has been processed, as in NEL. Stopping at `chat.end` does not change this rule: LM Studio documents that an `error` event is still followed by `chat.end` carrying whatever was generated, and that the stream concludes with `chat.end`.
- **Change:** if `final` is `None`, raise `BackendError("stream ended before completion")`.

### 8.9 SSE line handling (shared)

This ports NEL's line loop, with deviations #16 and #19. Iterate the HTTP response line by line (`for raw_line in response`). Then:

1. Decode with `raw_line.decode("utf-8", errors="replace").strip()`. Line-wise decoding is safe because a multi-byte UTF-8 sequence never contains the byte `\n`.
2. Skip the line if it is empty or starts with `:` (comment or keep-alive, e.g. `: OPENROUTER PROCESSING`). Skip lines that do not start with `data:`, such as `event:`, `id:` and `retry:`. Before skipping these lines, apply the optional idle timeout check (§9.4).
3. `data = line[5:].strip()`. Skip it if it is empty.
4. `"[DONE]"` is passed through to the route handler.
5. Otherwise `json.loads(data)`. **Deviation #16:** if decoding fails, or the result is not a dict, raise `ResponseFormatError(status=200)`. Its message is `"malformed SSE data event"`, and its `body` is the data, redacted and then truncated to 600 characters (§9.3). The caller's `try/finally` closes the connection (§8.10). NEL skipped such lines, which can return success with text missing.

**Supported streaming format:** one complete JSON object per `data:` line. This is what the supported routes emit. SSE also allows one event's data to span several `data:` lines; that form is not supported. Line-wise parsing splits it into invalid fragments, so it raises `ResponseFormatError` under step 5 rather than being silently dropped.

Implement this as a generator that yields either the string `"[DONE]"` or a dict.

### 8.10 Callbacks and cancellation

- Callbacks are invoked synchronously, in the calling thread, in arrival order, and only with non-empty strings.
- No callback is invoked after `complete()` returns or raises.
- Invariant: `"".join(all on_text args) == Result.text`, and `"".join(all on_reasoning args) == (Result.reasoning or "")`.
- **Two ways to cancel** (v8). (1) A callback may raise `Cancelled()`. (2) Any thread may call `cancel()` on a `CancelHandle` passed as `cancel=` (§6.10), at any stage. Both end the call before its commit point (§6.10.2); after it, a handle cancellation has no effect.
- **Callback cancellation:** the package closes the HTTP response immediately, sets `exc.partial = Result(...)` from what has been received so far (`finish_reason="cancelled"`, `truncated=False`, `usage=None`, `cost=None`, `raw_usage=None`), sets `exc.sent = True` (v8: a callback runs only after a response arrived), and re-raises the same exception object.
- **Handle cancellation:** every streamed fragment passes the admission point (§6.10.3); the call raises a package-built `Cancelled` with `partial` defined per channel and `sent` as in §6.10.1.
- Any other exception raised by a callback: close the response and re-raise it unchanged, whether or not the handle is cancelled. Do not wrap it and do not redact it (§4.3).
- Any exception the package raises while reading a stream (§8.5, §8.7–§8.9, §9.2) also closes the response before it propagates.
- When a route stops reading at its terminal event (§8.7, §8.8), the response is closed the same way, without reading the rest of the body. Anything after the terminal event is neither parsed nor validated, so malformed data there does not raise. §8.9's strictness (S4) applies to data read before the terminal event.
- **What closing guarantees.** Closing the connection locally is the package's only guarantee. Whether the backend then stops generating is backend behaviour. It is expected on LM Studio, and on OpenRouter for providers that support cancellation, but it is neither guaranteed nor tested (S11, C1 check only the local disconnect). `Cancelled.sent` tells the caller whether the backend may have seen the request.

---

## 9. Errors

### 9.1 Hierarchy

```python
class ModelSpellError(Exception): ...
class ConfigError(ModelSpellError): ...            # invalid arguments / endpoint
class UnsupportedSetting(ModelSpellError): ...     # valid setting the chosen kind cannot express
class UnsupportedOperation(ModelSpellError): ...   # e.g. list_providers on lmstudio
class AuthError(ModelSpellError):                  # missing key, HTTP 401/403
    status: int | None
class ConnectError(ModelSpellError): ...           # endpoint unreachable
class RequestTimeout(ModelSpellError): ...         # socket timeout or SSE idle timeout
class BackendError(ModelSpellError):               # server-reported failure, including redirects
    status: int | None                             # HTTP status; 200 for in-stream errors; None if n/a
    body: str                                      # redacted, then truncated to ≤ 1000 chars
class ResponseFormatError(BackendError): ...       # body or SSE event not parseable / unexpected shape
class Cancelled(ModelSpellError):
    partial: Result | None                         # set by the package
    sent: bool | None                              # v8; set by the package (§6.10.1)
```

`Cancelled.__init__` takes an optional message and sets `partial = None` and (v8) `sent = None`. modelSpell sets both on every `Cancelled` it raises or re-raises from `complete()`; `None` means "constructed by the caller and not yet handled by modelSpell".

### 9.2 Mapping (ports NEL `_read_json_response()`, `_open_stream()`, `_http_error()`)

| Condition | Raised |
|---|---|
| `HTTPError` 300–399 | `BackendError(status=code)`; redirect message (§9.5) |
| `HTTPError` 401 or 403 | `AuthError(status=…)`; message `"authentication failed (HTTP {code}) for {url}: {body}"` |
| `HTTPError` 404/405 on the `responses` route | `BackendError`; the message says LM Studio 0.3.29+ is required for `/v1/responses` |
| `HTTPError` 404/405 on the `lmstudio_native` route, or on LM Studio `list_models` | `BackendError`; the message says LM Studio 0.4.0+ is required for `/api/v1/...` |
| Any other `HTTPError` | `BackendError(status=code)`; message `"provider returned HTTP {code} for {model!r} at {url}: {body}"` |
| `URLError` (not `HTTPError`) | `ConnectError`; message `"endpoint unreachable at {url}: {reason}"` |
| `TimeoutError` / `socket.timeout`, including when it is a `URLError`'s `reason` | `RequestTimeout`; message `"request timed out after {timeout}s at {url}"` |
| `OSError` while reading a stream | `BackendError`; message `"stream failed for {model!r}: {exc}"` |
| Non-JSON or non-dict body (non-streaming) | `ResponseFormatError`, with the body redacted and then truncated to 600 characters |
| Malformed SSE data event | `ResponseFormatError(status=200)` (§8.9) |
| (v8) Any error after cancellation took effect, before the commit point (§6.10.2) | `Cancelled`, with `partial` and `sent` (§6.10.1) |

**Reading error bodies.** Read at most 65,536 bytes: `exc.read(65536).decode("utf-8", errors="replace")`. Redact the text (§9.3), then truncate it to 1000 characters, then close `exc`. Check whether `URLError.reason` is itself a `TimeoutError` before mapping the error to `ConnectError`.

### 9.3 Redaction

- **Redact.** When a key resolved for the call, every string the package places in an exception it raises has every occurrence of the key value replaced with `***`. This covers messages, `body`, and any URL, reason or `Location` text.
- **Order: redact first, truncate second.** Never truncate text that still contains the unredacted key: truncation can cut through the key and leave a prefix that replacement no longer matches. This applies to the 1000-character error body, the 600-character malformed-body excerpt, and the malformed SSE excerpt.
- Never include request headers in any message.
- **Exception chaining.** Exceptions raised in response to urllib, socket or JSON-decoding errors are raised `from None`. Put the needed details (status, URL, reason, redacted body) in the message instead. `from None` sets `__suppress_context__`, so the original exception does not appear in formatted tracebacks. It remains reachable as `__context__` for a debugger, outside the guarantee.
- **Scope.** This covers exceptions the package constructs (§4.3). Exceptions raised by callbacks pass through unchanged.
- Tests: E5.

### 9.4 Timeout semantics

`timeout` is passed to `opener.open(request, timeout=timeout)`, unchanged on every attempt of an opted-in retry (v9, §6.11). It applies to the connection attempt and to each individual socket read, even when the bytes received contain only keep-alives. The NEL default of 900 s is kept, because local models can spend minutes on prefill before the first token. There is no total-duration cap.

**Optional SSE idle timeout (0.4.1, deviation #19).** `complete()` and `check_completion()` accept `idle_timeout=None` (disabled) or the same numeric types and bounds as `timeout`. Non-streamed completions validate it but do not use it. It is not a tool-call option. When enabled for streaming, the parser starts a monotonic timer as it begins reading the SSE body. Each non-empty `data:` line resets the timer, regardless of whether it yields text. A blank line, comment or other non-`data:` line received after more than `idle_timeout` seconds raises `RequestTimeout`. An empty `data:` line neither resets nor checks the timer. This does not interrupt a pending read: a late non-empty `data:` line resets the timer without an idle-timeout error, and the socket read timeout still applies independently. See §12.5 S15.

**Consequence for non-streamed calls.** A non-streamed request receives no bytes until generation has finished. So `timeout` is effectively a limit on prefill plus the whole generation. For example, a 16,384-token generation at about 20 tokens/s takes about 800 s before prefill. Long local generations should be streamed (§6.2). The README MUST state this.

**Timeout and cancellation are independent** (v8). The connect timeout is applied to the non-blocking connect of §9.6 with the same meaning. A `RequestTimeout` raised before cancellation takes effect stays `RequestTimeout`; cancellation never extends or replaces `timeout`.

### 9.5 Redirects are not followed (deviation #15)

Each call builds its opener with `urllib.request.build_opener(_NoRedirectHandler())`. `_NoRedirectHandler` subclasses `urllib.request.HTTPRedirectHandler` and overrides `redirect_request(self, req, fp, code, msg, headers, newurl)` to return `None`. urllib then raises `HTTPError` with the 3xx status, and the package maps it as below. This applies to `complete()`, `list_models()` and `list_providers()`.

**Why redirects are not followed.** urllib's default redirect handler does two harmful things, both verified on Python 3.13:

- It re-sends every request header except `Content-Length` and `Content-Type`, including `Authorization`, to the redirect target, whatever its host.
- It turns a POST answered with 301, 302 or 303 into a GET with no body.

Following a redirect would therefore leak the key and silently replace the completion request with an unrelated one.

**Mapping:** an `HTTPError` with a status from 300 to 399 raises `BackendError(status=code)` with this message:

`"endpoint redirected (HTTP {code}) from {url} to {location}; redirects are not followed — set base_url to the final URL"`

`location` is the redacted `Location` header, or `"<no Location header>"` if there is none. The body is read as in §9.2.

### 9.6 Sockets and cancellation (added in v8)

Every completion request goes through a **watched transport**, with or without a handle (M30-9); discovery keeps 0.2.1's opener (MS-6).

1. `complete()` validates its arguments, then creates a private **watch** for the call: the call's view of the handle, recording its sockets, whether the request has started to be written, and whether the call has committed. If the handle is already cancelled, `complete()` raises `Cancelled(sent=False)`. Otherwise the watch registers with the handle.
2. The per-call opener is built as before (`_NoRedirectHandler`, `ProxyHandler`) plus two handlers that replace urllib's default HTTP and HTTPS handlers. They open connections of two small subclasses of `http.client.HTTPConnection` and `HTTPSConnection`, bound to the watch.
3. Those connections create their own sockets instead of calling `socket.create_connection`. For each address from name resolution, the socket is created and then, **in one step under the handle's lock**, a duplicate (`sock.dup()`) is handed to the watch and a non-blocking connection attempt is initiated (`connect_ex`). If the handle is already cancelled at that step, nothing is initiated. Completion is awaited with `selectors` up to `timeout`, after which the socket returns to blocking mode with `timeout`, as before. A proxy tunnel and the TLS handshake then run on that socket (M30-15).
4. Just before the first byte of the request is written (not counting a proxy `CONNECT`), the connection asks the watch: under the lock it either refuses (cancelled; `sent` stays `False`) or records `sent = True`.
5. `cancel()` sets the flag and, under the lock, shuts down (`SHUT_RDWR`) every duplicate held by every attached watch that has not committed. Shutting down a duplicate shuts down the shared socket, so the blocked operation (connection wait, handshake, send, read) wakes with an error or end of input. The duplicate is used because the TLS layer takes the original socket object over, and because `http.client` drops its reference to the socket once a streamed response begins.
6. Errors are mapped to package errors as in §9.2; then, before any package error propagates, `complete()` asks the watch whether cancellation took effect before the commit point, and if so raises `Cancelled` instead. End of input on a stream goes through the same decision.
7. Every streamed fragment passes the admission point; each route reports its terminal event to the watch, which commits.
8. When `complete()` ends, the response is closed as before, then the watch detaches from the handle and closes the duplicates.

**Why connection initiation is atomic.** A shutdown that lands between registering a socket and the start of a blocking `connect()` fails with `ENOTCONN` and leaves no trace, so the connect would run to completion or its timeout. Initiating the connect under the same lock as registration removes that gap: a `cancel()` either comes first (nothing is initiated) or finds a socket that is already connecting, which its shutdown wakes. Every later transition acts on a connected socket.

Nothing here spawns a thread, uses a timer or polls. **Private names relied on:** the `HTTPConnection` instance attribute `_create_connection`, and `sock`, `auto_open`, `connect()` and `send()`; `socket._GLOBAL_DEFAULT_TIMEOUT`. They are unchanged from Python 3.10 to 3.13; CI runs both ends. `timeout` keeps its meaning: the connect timeout applies to the non-blocking connect, and a `RequestTimeout` raised before cancellation takes effect stays `RequestTimeout`.

---

## 10. Discovery

### 10.1 Types

```python
@dataclass(frozen=True)
class Pricing:
    prompt: float | None          # USD per input token
    completion: float | None      # USD per output token
    raw: dict = field(hash=False)

@dataclass(frozen=True)
class ModelInfo:
    id: str                                   # pass this to complete()
    name: str | None
    context_length: int | None
    loaded: bool | None                       # lmstudio only
    supports_tools: bool | None
    supports_reasoning: bool | None
    reasoning_options: tuple[str, ...] | None # lmstudio only
    pricing: Pricing | None                   # openrouter only
    raw: dict = field(hash=False)             # the server's entry, verbatim

@dataclass(frozen=True)
class ProviderInfo:
    name: str                                 # display name (provider_name)
    slug: str | None                          # OpenRouter's endpoint `tag`, verbatim; None if absent
    context_length: int | None
    max_completion_tokens: int | None
    quantization: str | None
    pricing: Pricing | None
    supported_parameters: tuple[str, ...]
    raw: dict = field(hash=False)             # the endpoint entry, verbatim
```

`raw` has no default in any of these types; `field(hash=False)` only excludes it from `__hash__`.

A `ModelInfo` returned by `list_models()` for the same endpoint may be passed as
`complete(model=...)`; passing one from another endpoint is the caller's error and is not detected.

`ProviderInfo` normalises only the fields a provider selector needs. Other endpoint metadata, including `status`, the uptime and latency figures, `max_prompt_tokens` and `service_tier`, is available in `raw` and is not part of the public contract.

`Pricing` values arrive as decimal strings from OpenRouter. Parse them with `float()`; on failure or a negative value, use `None`.

### 10.2 `list_models(endpoint, *, timeout: float = 15.0) -> list[ModelInfo]`

Both discovery functions validate timeout using §6.11's bounds before credential resolution.

This is a GET with `Accept: application/json`, plus `Authorization` if a key resolves, plus `endpoint.headers`. It is sent through the same no-redirect opener (§9.5). The 15 s default is NEL's `CATALOGUE_TIMEOUT`. The result is a new `list`, sorted by `id`. Entries with a duplicate `id` are dropped; the first wins.

| `kind` | URL | Parsing |
|---|---|---|
| `openrouter` | `{base_url}/models` | For each entry in `data`: `id`, `name`, `context_length`, `pricing` (`prompt`, `completion`). `supports_tools = "tools" in supported_parameters` and `supports_reasoning = "reasoning" in supported_parameters`, both `None` if `supported_parameters` is absent. `loaded = None`; `reasoning_options = None`. |
| `lmstudio` | `{native_root}/api/v1/models` | For each entry in `models` with `type == "llm"`: `id = key`, `name = display_name`, `context_length = max_context_length`, `loaded = len(loaded_instances) > 0`, `supports_tools = capabilities.trained_for_tool_use`. `reasoning_options = tuple(capabilities.reasoning.allowed_options)` if present. `supports_reasoning = reasoning_options is not None and any(o != "off" for o in reasoning_options)`. `pricing = None`. Needs LM Studio 0.4.0+. |
| `openai_compat` | `{base_url}/models` | Ports NEL `_ids()`. Rows are `document["data"]` if the document is a dict, else the document itself if it is a list. `id = row["id"] or row["slug"] or row["name"]`, or the row itself if it is a string. All other fields are `None`. |

Failures raise the §9 errors, and nothing is cached. If a mandatory field such as `id` or `key` is missing, that entry is skipped. A document of the wrong top-level shape raises `ResponseFormatError`. (Deviation: NEL turned discovery failures into "notes" for the UI. The package raises, and callers can still pass any model ID to `complete()` by hand.)

### 10.3 `list_providers(endpoint, model_id, *, timeout: float = 15.0) -> list[ProviderInfo]`

- For any `kind` other than `openrouter`, raise `UnsupportedOperation`, with no I/O.
- If no key resolves, raise `AuthError`, with no I/O.
- `model_id` must have the form `author/slug`, split on the first `/` into two non-empty parts. Otherwise raise `ConfigError`. Quote each part with `urllib.parse.quote(part, safe=":-._~")`.
- GET `{base_url}/models/{author}/{slug}/endpoints`, through the no-redirect opener (§9.5).
- Parse `document["data"]["endpoints"]`. Each entry becomes a `ProviderInfo`:
  - `name = provider_name or name`, whichever is a non-empty string. If neither is, skip the entry.
  - `slug = tag` if `tag` is a non-empty `str`, passed through **verbatim**: no case change, no trimming, no splitting on `/`. Otherwise `slug = None`.
  - **No value is ever derived from `provider_name` or `name` to fill `slug`.** A display name is not evidence of a routing identifier.
  - `context_length`, `max_completion_tokens`, `quantization` and `supported_parameters` use the same key names. `pricing` follows §10.1.
- Order is kept as returned. The function returns a new `list`.
- A 404 response maps to `BackendError` as usual.

**What `slug` means.** OpenRouter's routing documentation distinguishes two kinds of slug. A base provider slug, such as `deepinfra`, matches all of that provider's endpoint variants. An endpoint slug, such as `deepinfra/turbo`, matches exactly one endpoint. The endpoints API reference marks `tag` as required, but shows only one example value (`openai`). It does not say which kind of slug `tag` is, or whether matching is case-sensitive. The package therefore passes `tag` through unchanged and documents `slug` as "OpenRouter's endpoint tag, passed verbatim to `provider={"order": [...]}` or `"only"`". Verification V1 (§17) checks the discovery-to-routing round trip.

**`slug is None` never blocks routing.** Callers can always pass an identifier they know directly in `provider=` (§7.1).

(Deviation: NEL listed OpenRouter's global `/providers` catalogue, which does not answer "which providers serve this model".)

### 10.4 OpenRouter provider selection

`choose_provider()` takes a model ID string and the intended generation settings. It validates the selection timeout, settings and base policy before discovery or probes. It uses §7.1's JSON policy preparation, including when `tools=True`, then applies selection-mode rules and the relevant pin checks. Each probe validates its effective policy through the corresponding completion API. OpenRouter remains authoritative on eligibility. The default selection deadline is 30 seconds, with the same timeout bounds as discovery and completion. Manual can call discovery, and Automatic can send up to four synthetic probes under its own attempt budget.

For an ordinary request, the host authorizes network access and spending, preflights the base policy and all typed completion options, and then optionally selects a provider. Pass the effective `selection.policy` directly to `complete()` with the original generation and transport options. Keep selection and completion budgets separate. For a compatible run, preflight and select once as shown in `examples/batch_selection.py`.

Record `selection.slug` as the requested endpoint tag when present, and `Result.provider` as the provider label reported by the real completion. Automatic selection evidence can also contain a provider label reported by a probe. For serialization of the immutable effective policy, use `json.dumps(selection.policy, default=dict)`.

---

## 11. Package layout (guidance, non-normative)

This section is guidance. Tests check the public API (K1) and the behaviour; they do not check private module names or helper signatures.

```
modelspell/
  __init__.py          # re-exports + __all__ only
  py.typed
  _types.py            # Endpoint, Message, Result, Usage, ModelInfo, ProviderInfo, Pricing
  errors.py            # §9.1
  _cancel.py           # v8: CancelHandle, the per-call watch (§6.10, §9.6)
  _http.py             # per-call no-redirect opener, build Request, post (json / stream), get_json,
                       # error mapping, redaction; v8: the watched connections and handlers (§9.6)
  _sse.py              # iter_sse(response) -> Iterator[dict | "[DONE]"]
  _usage.py            # §8.2
  _reasoning.py        # §8.3 helpers
  _complete.py         # complete(): validate, normalise input, select route, merge extra,
                       # compute the effective token cap, dispatch
  _routes/
    __init__.py
    chat.py            # build_body, parse_response, parse_stream  (§7.1, §8.4, §8.5)
    responses.py       # §7.2, §8.6, §8.7
    lmstudio_native.py # §7.3, §8.8
  _discovery.py        # list_models, list_providers
tests/
  conftest.py          # local HTTP server fixture (§12.1)
  fixtures/            # captured and synthetic responses (§12.2)
    README.md          # capture procedure + coverage table
    tls/               # v8: self-signed test certificate (§12.10)
  golden/              # golden request bodies (§7.4)
  test_*.py
examples/
  basic.py             # §12.9
scripts/
  smoke_installed.py   # dev-only; K3 smoke test against an inline stub server
  build_release.py     # dev-only; §18.2
ui/                    # dev-only test UI, never shipped (§18.3)
  __main__.py, server.py, index.html, owner_checks.py (v8, §18.4)
docs/                  # this spec, design history
.github/workflows/     # tests.yml, release.yml (§18.2)
modelspell/_version.py # __version__ only (§18.1)
pyproject.toml
README.md
NEWS.md
DEVEL.md
LICENSE
```

A suggested shape for the route modules. In v6 each route module also exposes `FIELDS` (argument → wire name; the chat module keys it by `kind`, because `repetition_penalty` is OpenRouter-only) and the range table `RANGES`; `_complete.py` holds one route-selection helper and one setting-check function used by `complete()`, `supported_settings()` and `check_settings()`. `build_body()` takes a `settings` mapping holding only the non-`None` sampling arguments and tests `is not None`, never truthiness, so zero values are sent. Avoid a general parameter-schema engine, backend auto-detection, new endpoint kinds, dynamic capability discovery or persisted settings.

```python
def build_body(messages, model, *, reasoning, provider, settings, streaming, kind) -> dict
def parse_response(document: dict, *, kind, token_cap) -> Result
def parse_stream(events: Iterator[dict | str], *, kind, token_cap, on_text, on_reasoning) -> Result
```

`token_cap` is the effective token cap, read from the merged body (§6.4). One module (here `_complete.py`) should own opening and closing the HTTP response, with a single `try/finally` around stream parsing. The behaviour that results — the connection is closed on every exit path, including an early stop at a terminal event (§8.10) — is normative and tested by S4, S6, S11, S12 and S13.

---

## 12. Tests (required)

All unit tests run offline against a local HTTP server. Live tests are opt-in.

### 12.1 Test server fixture

`tests/conftest.py` provides a `server` fixture: a `http.server.ThreadingHTTPServer` on `127.0.0.1:0`, started in a background thread. It:

- records every request (method, path, headers, parsed JSON body);
- replies with a scripted response: status, headers, and a body given either as bytes or as a list of byte chunks sent with `flush()` and optional delays;
- can close the connection mid-body;
- can delay before the first byte (for timeout tests);
- exposes `server.url` and `server.requests`;
- can be instantiated more than once in a test (redirect tests need two servers);
- can **hold the body open** after a scripted prefix until a release `threading.Event` is set. While holding, the handler polls its socket (`select` with a short interval, then `recv(1, socket.MSG_PEEK)`; an empty read means the client closed). It sets a `client_closed` event if the client disconnects before release. Teardown sets the release event for every held response. On Python 3.13 this works for both chunked and connection-close bodies: the client receives a flushed line while the body stays open, and the handler detects the client's close.

An autouse fixture removes `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and `NO_PROXY`, in both upper and lower case, for every test except E9. This keeps local test traffic away from any proxy configured in the CI environment.

Tests build `Endpoint(kind=..., base_url=server.url + "/v1")`.

(v8) The fixture also holds before the status line, closes with a reset, counts connections, serves HTTPS, and exposes per-request hold events; §12.10 lists these and the cancellation fixtures.

### 12.2 Fixtures

**Capture procedure.** There is no recording script in v1. `tests/fixtures/README.md` documents capture with `curl`. For a streaming capture:

```sh
curl -sS -N https://openrouter.ai/api/v1/chat/completions \
  -H "Authorization: Bearer $OPENROUTER_API_KEY" -H "Content-Type: application/json" \
  -d @request.json > tests/fixtures/chat/<case>.sse
grep -cF "$OPENROUTER_API_KEY" tests/fixtures/chat/<case>.sse   # must print 0
```

For a non-streaming capture, drop `-N` and write to `<case>.json`. For LM Studio, use the local URL and omit the header. Check every captured file for the key before committing it.

**Two classes of fixture, both permanent:**

- **Captured:** raw response bodies from a real server. A captured success-path fixture is required for each route and each discovery endpoint *where a server is available during implementation*. That covers chat (OpenRouter), chat (`openai_compat`), Responses, native, and each discovery URL.
- **Synthetic:** hand-written, with `synthetic` in the file name. These are permitted permanently for cases that cannot be produced on demand: mid-stream errors, error-only streams, disconnects, malformed events and bodies, `failed` / `cancelled` statuses, exact-cap native output, entries without `tag`, and the paired fixtures for S2. A synthetic fixture is also permitted for a success path when no server was available. It is not a defect to be replaced later.

`tests/fixtures/README.md` holds a coverage table that labels each fixture "captured" or "synthetic". Captured rows give the backend, its version where known, and the capture date. Synthetic success-path rows give the reason no capture was possible.

Seed the native-route fixtures from NEL's test `workflows/proforma_v1/tests/test_lmstudio_reasoning_none.py`, which contains real-shaped non-streaming and streaming payloads. Adapt them to `store: false` (no `response_id`).

**Paired fixtures (S2)** are constructed, not recorded. Two live calls are two separate generations, even at temperature 0. For each route, at least one pair (`<stem>.json` and `<stem>.sse`) is written from one canonical response, so both encode the same text, reasoning, usage and finish state.

Minimum fixture set per route:

| Route | Cases |
|---|---|
| chat (OpenRouter) | text only; text + reasoning (`reasoning` field); text + `reasoning_details` with both text and an encrypted item; `finish_reason="length"`; usage with cost, `cost_details`, cached tokens; mid-stream error chunk; error-only stream; malformed `data:` event; one S2 pair |
| chat (openai_compat) | text only; `reasoning_content` field; no usage |
| responses | text only; text + reasoning (streamed via reasoning delta events); `incomplete` / `max_output_tokens`; `failed`; usage with `output_tokens_details.reasoning_tokens`; one S2 pair |
| lmstudio_native | text only (no `response_id`); text + reasoning; `error` event followed by `chat.end`; progress events interleaved; output exactly at the cap; no `stats`; one S2 pair |
| discovery | OpenRouter `/models` (trimmed to ~3 entries); OpenRouter `/models/{a}/{s}/endpoints` (captured, plus a synthetic variant with a mixed-case `tag`, a `tag` containing `/`, and an entry with no `tag`); LM Studio `/api/v1/models` with one LLM (loaded), one LLM (not loaded), one embedding; generic `/models` |

### 12.3 Request construction

| ID | Test |
|---|---|
| R1 | Golden examples G1–G13 (§7.4): exact URL, method and parsed-JSON body equality. G1–G9 are unchanged from v5; G13 added in v7. |
| R2 | For every optional argument, `None` produces no key in the body. Cover all three routes. Zero values (`temperature=0`, `top_k=0`, `min_p=0`, `presence_penalty=0`, `seed=0`) are sent as `0`, not omitted. |
| R3 | The `reasoning` mapping (§6.3, §7) for every value × every kind. `openai_compat` with any non-`None` value raises `UnsupportedSetting`. |
| R4 | `extra` overrides apply last, including overriding `max_tokens` (G8), `max_output_tokens` and `store`. `extra` containing `model` or `stream` raises `ConfigError`. `extra` never changes the route. `extra` overrides a field set from a v6 argument (`extra={"top_k": 5}` with `top_k=40` sends 5), and may add a field the route does not support (`repeat_penalty` on `openai_compat`) without raising. |
| R5 | Each `ConfigError` / `UnsupportedSetting` / before-I/O `AuthError` case in §4, §6.1, §6.7.2 and §6.8: the server receives **zero** requests. |
| R6 | Native flattening: single user; system + user; multiple system messages (including empty ones); full repair history (G3); history with no system message. |
| R7 | Headers: `Authorization` is present if and only if a key resolves; `endpoint.headers` are sent; `Content-Type` is correct. |
| R8 | Input normalisation: `str`; `Message` list; dict list; mixed; a bad role, an extra key, non-str content, and an empty list each raise `ConfigError`. |
| R9 | Native body always contains `"store": false`, in both streaming and non-streaming modes, unless `extra` overrides it. Responses body never contains `store` unless `extra` sets it. No route body contains `previous_response_id` unless `extra` sets it. |
| R10 | Unsupported settings: every sampling argument × every route where it is "—" in §6.7 raises `UnsupportedSetting`, naming the argument and the route. Zero requests. On the Responses route (v7, M21-5) the message contains `reasoning="off"` exactly for `top_k`, `min_p` and `repetition_penalty` (a list the test keeps itself), and contains "(effect unverified)" for every setting; on other routes it contains neither. |
| R11 | Value checks (§6.8.1), each `ConfigError` with zero requests: `bool` for each numeric argument and `seed`; `float` for `top_k` and `seed`; `top_p`, `min_p` = −0.01 and 1.01; `top_k` = −1; `repetition_penalty` = −0.1; `stop` as `"END"`, `[]`, `[""]`, `["a", 1]`. Boundaries 0 and 1 for `top_p` and `min_p`, and 0 for `top_k`, are accepted. |
| R12 | Finiteness: `inf`, `-inf` and `nan` for `temperature` and every new numeric argument raise `ConfigError`, with zero requests. |
| R13 | Route ranges (§6.8.2): OpenRouter `temperature` and `repetition_penalty` 2 accepted, 2.01 refused; `presence_penalty`/`frequency_penalty` ±2 accepted, ±2.01 refused; LM Studio native `temperature` 1 accepted, 1.01 refused; LM Studio Responses and `openai_compat` `temperature` 5 accepted. |
| R14 | `supported_settings()` equals the §6.9 table for every `kind` × `reasoning`; for each combination every name in the set is accepted by `complete()` and reaches the body, and every generation setting not in it raises `UnsupportedSetting`; an unknown `kind`, an unknown `reasoning`, and `openai_compat` with a reasoning value raise as `complete()` does; no network call, no environment read. |
| R15 | `stop` given as a `tuple` is sent as a JSON array in the same order. |
| R16 | `check_completion()` and `check_settings()` agree with `complete()` on R10–R13: matching exception types and messages on refusal, and `None` from the preflights on success. An OpenRouter configuration with no key passes both preflights with sockets, environment access and credential lookup blocked. |
| R17 | `ModelInfo` as model, streaming and non-streaming: (a) native `reasoning="off"` with options `None` or `()` omits only `reasoning`, retaining id and `store: false` (MSGS and G3 parity); (b) options `("off", "on")` or `("on",)` retain `reasoning: "off"`, matching string-model bodies; (c) `top_k=20`, `min_p=0.05`, `repetition_penalty=1.1` send native fields including `repeat_penalty`, without reasoning for absent options; (d) LM Studio reasoning `None`/`"low"`, OpenRouter and `openai_compat` reasoning `None` have identical URL/body to string `"m"`; (e) empty/non-string ModelInfo ids, `123` and `None` raise `ConfigError` with §6.1's model message and zero requests. Native HTTP 500 errors name the id, not the ModelInfo repr; Responses `top_k=1` refusal matches the string-model message. |

### 12.4 Response parsing

| ID | Test |
|---|---|
| P1 | Every non-streaming fixture → the expected `Result`, compared field by field: `text`, `reasoning`, `usage`, `cost`, `finish_reason`, `truncated`, `model`, `provider`, `response_id`, `transport`, `reasoning_details`. |
| P2 | Empty answer text returns `Result(text="")`, with no exception. A truncated response returns `truncated=True`, with no exception. |
| P3 | Cost: OpenRouter with cost → float; OpenRouter without cost → `None`; `lmstudio` and `openai_compat` responses that contain a `usage.cost` field → still `None`. |
| P4 | Usage: chat-style keys; Responses-style keys, including the reasoning-token and cached-token **fix**; native `stats`; invalid values (negative numbers, bools, strings) → `None`; no usage → `Result.usage is None`. |
| P5 | Reasoning alias selection: when `reasoning_details` and `reasoning` carry the same text, the text appears once. Encrypted details are ignored. The summary fallback works. |
| P6 | Responses `failed` / `cancelled` → `BackendError`. |
| P7 | **Native truncation heuristic**, with effective cap C: `output_tokens ≥ C` → `truncated=True`; `output_tokens < C` → `False`; no `stats` → `False`, with no exception; no cap → `False`. `finish_reason is None` in every case. **The effective cap comes from the body:** with `max_tokens=1000, extra={"max_output_tokens": 2000}` and 1500 output tokens → `False`; with `max_tokens=None, extra={"max_output_tokens": 1500}` and 1500 output tokens → `True`. Run both streaming and non-streaming. |
| P8 | Malformed bodies (not JSON, JSON array, missing `choices`, non-string `content`) → `ResponseFormatError`. |
| P9 | Native response without `response_id` → `Result.response_id is None`, with no exception. |

### 12.5 Streaming

| ID | Test |
|---|---|
| S1 | **Chunk-boundary invariance.** Serve every streaming fixture (a) in one chunk, (b) one byte per chunk, and (c) split at 20 seeded-random offsets, including inside multi-byte UTF-8 characters (put `é` and an emoji in the fixtures). The `Result` must be identical in every case. |
| S2 | **Stream vs non-stream equivalence.** For each constructed pair (§12.2), the streamed and non-streamed `Result`s match on `text`, `reasoning`, `usage`, `finish_reason`, `truncated`. Live calls are never compared with each other; each is checked independently (§12.9). |
| S3 | Callback invariants (§8.10): the concatenations equal `text` and `reasoning`; no empty strings are passed; the order matches arrival; nothing is called after return. |
| S4 | SSE handling: `:` comment lines, `event:` / `id:` / `retry:` lines and blank lines are ignored; `[DONE]` ends the chat route. A `data:` line holding invalid JSON, or JSON that is not an object, raises `ResponseFormatError(status=200)` on every route. It is raised even when a valid completion marker follows, and the connection is closed. A single JSON object split across two consecutive `data:` lines raises `ResponseFormatError`. |
| S5 | OpenRouter's final usage chunk (a single choice with an empty delta) is parsed into usage. |
| S6 | Mid-stream error chunk → `BackendError(status=200)`, raised without returning partial text, and the connection is closed. An error-only stream → `BackendError`. |
| S7 | Stream closed early (no `[DONE]` or `finish_reason`, no `response.completed`, no `chat.end`) → `BackendError("stream ended before completion")`. |
| S8 | A stream that produces no events → `BackendError`, and exactly **one** request was made (no fallback). |
| S9 | Responses fallback: final-only text and reasoning, with no deltas, still reach `on_text` / `on_reasoning` exactly once. |
| S10 | Native: an `error` event followed by `chat.end` → `BackendError`, raised after the stream is consumed. |
| S11 | **Cancellation:** `on_text` raises `Cancelled()` after the second chunk. The exception propagates; `exc.partial.text` equals the first two chunks; `exc.partial.finish_reason == "cancelled"`; the test server observes the client disconnect. The test asserts only local closure, not that any backend stopped generating (§8.10). |
| S12 | A callback raising `ValueError` → the same `ValueError` object propagates unwrapped, and the connection is closed. |
| S13 | **Terminal events end the read.** This test does not measure elapsed time. Serve each stream below with the §12.1 hold-open mode, so the body stays open until teardown sets the release event. The streams are: Responses ending in `response.completed`; Responses ending in `response.incomplete`; native ending in `chat.end`; native with an `error` event before `chat.end`; and chat ending in `[DONE]`. Call `complete()` with `timeout=2` in a worker thread, joined with a 30 s watchdog; a watchdog expiry fails the test as a hang. Assert two things. First, each call returns its normal `Result`, or for the native `error` case raises the §8.8 `BackendError`, and never raises `RequestTimeout`. Second, the server's `client_closed` event is set (wait on it, bounded by the watchdog). A correct implementation never reads after the terminal event, so its outcome does not depend on scheduling. `timeout=2` only bounds how long a broken implementation takes to fail with `RequestTimeout`. **Negative case:** a terminal event without its dict payload (`response` or `result`) does not end the read, so that call raises `RequestTimeout`. |
| S14 | (v8) **Usage while streaming.** No streamed request body on any route carries `stream_options` (every streamed golden, and one streamed call per kind). OpenRouter's final usage chunk is parsed into `Result.usage`; the `openai_compat` fixture without usage gives `usage is None`. A chat stream cancelled through a handle after its usage chunk but before `[DONE]` gives `partial.usage is None` (MS-8). |
| S15 | (0.4.1) **SSE idle timeout.** A simulated OpenRouter stream sending only keep-alive comments raises `RequestTimeout` with `idle_timeout` set below the socket timeout. A paced stream with data completes normally. The offline preflight accepts a valid interval and rejects zero, negative, boolean and string values. See [`tests/test_stream.py`](../tests/test_stream.py). |

### 12.6 Errors, transport and secrets

| ID | Test |
|---|---|
| E1 | Status mapping: 401 and 403 → `AuthError`; 400, 404, 422, 429, 500 and 502 → `BackendError` with the matching `status`; 404/405 on the Responses and native routes → the version messages; 301, 302, 303, 307 and 308 → `BackendError` with the redirect message (§9.5). |
| E2 | Connection refused (port with no listener) → `ConnectError`, whose message names the URL. |
| E3 | Server delays the first byte past `timeout` → `RequestTimeout`. Server stalls mid-stream past `timeout` → `RequestTimeout`. A stream with gaps shorter than `timeout`, but a total longer than `timeout`, completes. |
| E4 | Exactly one request per `complete()` call, in every test that reaches the server. Assert this in the fixture's teardown. |
| E5 | **Sentinel secrecy**, with key `"sk-SENTINEL-1234567890"`. For each package error path, assert the sentinel is absent from `str(e)`, `repr(e)`, `"".join(traceback.format_exception(e))` and, where present, `e.body`. The paths are: 401; 500 whose body echoes the key; 500 whose body is 995 × `"x"` + key + 50 × `"y"`, so the key straddles the 1000-character limit, where additionally `"sk-S"` must not appear in `e.body`; connection refused; timeout; a malformed non-streaming body echoing the key; a malformed SSE event echoing the key; a mid-stream error echoing the key; a 302 whose `Location` contains the key; a `base_url` whose query string contains the key. Also assert that `repr(endpoint)` contains `***` and not the sentinel, and that `repr(result)` for a normal (non-echoing) fixture does not contain it. **Boundary check:** a callback raising `ValueError("sk-SENTINEL-1234567890")` propagates unchanged with the sentinel intact, documenting the §4.3 limit. |
| E6 | Key resolution: an explicit key wins over the environment; the env var is used when the key is empty; whitespace-only counts as empty; OpenRouter with no key → `AuthError` with no request; `lmstudio` with no key → no `Authorization` header. |
| E7 | `Endpoint` validation: bad kind; missing `base_url` for `openai_compat`; non-http URL; trailing-slash normalisation; `Authorization` in `headers` → `ConfigError`. |
| E8 | **Redirects are not followed.** Server A answers `POST /v1/chat/completions` with 302 and `Location` pointing at server B. `complete()` raises `BackendError(status=302)` whose message names B's URL. Server B receives **zero** requests, and A receives exactly one. Repeat with 307, and with 301 on `list_models()` (GET). |
| E9 | **Proxy still honoured.** Set `HTTP_PROXY` to a test server acting as a proxy, and call `complete()` against an `http://` URL on an unreachable host. The proxy server receives the request with the absolute URL as its path, which shows that the per-call opener includes `ProxyHandler`. |

### 12.7 Discovery

| ID | Test |
|---|---|
| D1 | Each discovery fixture → the expected `ModelInfo` list (a `list`, sorted by id, de-duplicated, with embedding models excluded on LM Studio). |
| D2 | `list_providers` fixtures → the expected `ProviderInfo` list. `slug` equals `tag` exactly, keeping case and any `/` suffix. An entry with no `tag` → `slug is None`; no `slug` is ever derived from `provider_name`. A `model_id` without `/` → `ConfigError` with no I/O. `lmstudio` / `openai_compat` → `UnsupportedOperation` with no I/O. |
| D3 | `list_models` on OpenRouter with no key: the request is sent without `Authorization` and succeeds. |
| D4 | Failure: HTTP 500 → `BackendError`; wrong top-level shape → `ResponseFormatError`; LM Studio 404 → the 0.4.0 message. |
| D5 | No caching: two calls → two requests, and two distinct `list` objects. |

### 12.8 Packaging and concurrency

| ID | Test |
|---|---|
| K1 | Public API snapshot: `modelspell.__all__` equals the exact list in §3 (in v6, `supported_settings` and `check_settings` follow `list_providers`; in v8, `CancelHandle` follows `Pricing`), and the dataclass field names of every public type equal the lists in this spec. Private module names and signatures (§11) are not snapshotted. |
| K2 | `import modelspell` under a patched `socket.socket` that raises on use: the import succeeds, so it makes no network calls. |
| K3 | Build the wheel and `pip install` it into a clean venv with no other packages. Then run `python -c "import modelspell; print(modelspell.__all__)"` and `scripts/smoke_installed.py`, which starts an inline `http.server` stub and exercises ordinary completion, two tool turns and OpenRouter preflight before selection. The script first removes the proxy variables from its own environment (as in §12.1), so a CI proxy cannot intercept the localhost request. Runs in CI. |
| K4 | Concurrency: 16 threads call `complete()` against the test server, each with a distinct prompt echoed back in the response. Every result matches its own prompt. (v8) Repeated with one shared `CancelHandle` that is never cancelled. |
| K5 | A `grep`-style test: there are no imports outside the standard library in the `modelspell/` sources, and `urlopen` is not called. |
| K6 | `hash()` succeeds for an instance of every public dataclass type, with its dict-valued fields populated. Equality still compares those fields. |
| K7 | The built wheel contains exactly `modelspell/**`, `METADATA`, `WHEEL`, `RECORD` and `licenses/LICENSE`, and its metadata reports `Name: modelSpell`, the `_version.py` version and `License-Expression: MIT` (§18.2). |

### 12.9 Example and live tests

- `examples/basic.py` (≤ 60 lines) shows: building endpoints; `list_models`; a streamed call that prints reasoning live, then the final text, usage and cost; and a three-message repair-style follow-up.
- `tests/test_live.py`, marked `@pytest.mark.live` and skipped unless its environment variables are set. Each live call is checked independently for valid behaviour; live results are never compared with each other.
  - `MODELSPELL_LIVE_LMSTUDIO_URL` and `MODELSPELL_LIVE_LMSTUDIO_MODEL`: one call each with `reasoning=None`, `"high"` and `"off"`, streamed and non-streamed. A module-scoped fixture discovers the matching `ModelInfo` and asserts it is present. The `"off"` calls and native V2 use that entry; `None` and `"high"` retain the string id. The `"off"` calls assert `Result.response_id is None`, which shows that `store: false` is honoured on the native route. Also `list_models`. Offline live-helper coverage checks ModelInfo object identity, id recording and reasoning-options metadata for supported and extra probes.
  - `OPENROUTER_API_KEY` and `MODELSPELL_LIVE_OPENROUTER_MODEL`: one streamed call with reasoning, asserting `cost is not None`; `list_models`; `list_providers`; and verification V1 (§17).
  - `MODELSPELL_LIVE_LLAMASERVER_URL` and `MODELSPELL_LIVE_LLAMASERVER_MODEL` (added in v6, used only by V2): llama-server as an `openai_compat` server.
  - Verification V2 (§17) for each backend whose variables are set.
  - (v7) No live test asserts anything about model output (M21-3).
  - (v8) The owner checks (§18.4): `test_live_owner_checks_openrouter`, `test_live_owner_checks_lmstudio` (routes `default` and `native`; native passes the discovery fixture's `ModelInfo`) and `test_live_owner_checks_llamaserver`, each skipped unless its variables are set; `MODELSPELL_LIVE_PRESET` selects the preset (default Full). Each prints the record and fails on verdict `fail`, skips on `incomplete`, passes on `pass`.
- `tests/probe_lmstudio.py` (added in v7, M21-6): a diagnostic script, not a test and not run by pytest. It discovers once, passes the matching ModelInfo or falls back to the string id, and records `model_arg: "ModelInfo"` or `"id"` in P-CONFIG. Discovery errors are recorded without preventing requests. It sends a fixed catalogue of requests to LM Studio, one per generation setting, and prints each response with a plain summary for a person to read. Only `outcome == "ok"` answers enter distinct counts, equality or stop tails; each arm reports "k ok of n". If any arm has no ok records, the probe reports only "no usable answers: <first error, 120 chars>". Nothing depends on its output. `tests/test_probe_lmstudio.py` checks offline, with a stand-in for `complete()`, only what it sends and prints: request shapes on both LM Studio routes, order, output format, error and routing-regression handling, argument errors, discovery object identity and fallback, summaries excluding errors, and that its record helper never raises on a malformed record.
  - Print an explicit summary of skipped checks.

### 12.10 Cancellation and owner checks (added in v8)

Order is set by hooks (events the fake sets when it reaches a stage, events a patched standard-library function sets, or events a test sets to release a hold), never by sleeps. A bound is checked by joining the worker thread with a timeout equal to the bound, inside a 30-second watchdog that fails the test as a hang. A case whose precondition cannot be produced on the platform is skipped with its reason, never passed. For `sent=False` a test asserts that the fake recorded no completion-request bytes; for `sent=True` it asserts the flag, plus "the fake read the request" where the fake reads it before holding.

**Fixture extensions** (§12.1): `Reply(hold_headers=True)` reads the request and holds without a status line; `Reply(reset=True)` closes with a TCP reset; `server.reached` and `server.hold_event(i)` are set when a hold begins (any request, or request `i`); `server.connections` counts accepted connections; `TestServer(tls=True)` / `tls_server` serve HTTPS with `tests/fixtures/tls/localhost.{crt,key}` (self-signed, CN and SAN `localhost`, `127.0.0.1`), trusted through `SSL_CERT_FILE`; `silent_listener(tls, rcvbuf)` accepts and never reads; `hooked_send` sets an event before a write larger than 1 MiB through `http.client.HTTPConnection.send`; `held_connect` (a full backlog; skips if the platform completes the connect); `held_resolution` (patched `socket.getaddrinfo`); `two_addresses` (a refused address, a callback, then a live one); `held_proxy` (reads a `CONNECT`, then holds or answers a status).

| ID | Test (`tests/test_cancel.py`) |
|---|---|
| C1 | **Every stage ends promptly, with the right `sent`.** `Cancelled` within 1 s of `cancel()`; `partial.finish_reason == "cancelled"`, `usage`, `cost` `None`. Cases: (a) pre-send → `sent=False`, no connection; (b) resolution held, bound measured from release → `sent=False`, no connection; (c) connect held (may skip) → `False`; (d) TLS handshake → `False`; (e, f) sending 32 MiB to a non-reading peer with a 64 KiB buffer, HTTP and HTTPS → `True`; (g) before headers, HTTP and HTTPS → `True`, the fake read the request, `client_closed`; (h) before the first fragment, HTTP and HTTPS → `True`, `partial.text == ""`; (i) mid-stream on chat, Responses, native over HTTP and chat over HTTPS → `partial.text` equals the two delivered fragments; (j) non-streaming body, HTTP and HTTPS → `True`; (k) held HTTPS proxy tunnel → `False`; (l) cancel between a refused and a live resolved address → `False`, no connection to the live one. |
| C2 | Late cancel leaves the `Result` unchanged; a cancelled handle reused → `Cancelled(sent=False)` with no request; 16 concurrent `cancel()` calls raise nothing; one shared handle ends two concurrent calls; `cancelled` and `repr`. |
| C3 | Errors before cancellation stay as in 0.2.1 (reset mid-stream → `BackendError`; timeout → `RequestTimeout`; refused proxy tunnel → `ConnectError`; connection refused → `ConnectError` naming the URL). After cancellation they become `Cancelled` (a held stream; a held 429 error body). |
| C4 | Callback cancellation unchanged; its exception is the object raised and has `sent is True`. |
| C5 | A callback that cancels its own call on its second fragment: exactly two calls, `partial` equals them, `sent is True`; the same on the reasoning channel only, with `partial.text` holding the text received before that point. |
| C6 | Commit point and callback exceptions: the Responses final-only fallback calling `cancel()` still returns its `Result`; `cancel()` after return has no effect; a failed Responses terminal after an in-callback cancel → `Cancelled` (without cancel → `BackendError`); a callback that cancels then raises `ValueError` or `ConfigError` → that same object propagates. |
| C7 | Validation precedes cancellation: with a cancelled handle, `ConfigError`, `UnsupportedSetting` and the missing OpenRouter key's `AuthError` are raised with no connection; `cancel="x"` → `ConfigError` naming `cancel`. |
| C8 | Additive API: every 0.2.1 parameter of `complete()` keeps its name, kind, default and order; `cancel` is last, keyword-only, default `None`. `Cancelled().sent is None`. |
| C9 | Admission from another thread: with the first callback blocked, `cancel()` returns while it runs; after release, `Cancelled` within 1 s, exactly one callback, `partial` equal to its fragment. |

| ID | Test (`tests/test_owner_checks.py`, the battery of §18.4) |
|---|---|
| O1 | The real `complete()` against a well-behaved fake: Full → eight `pass`, verdict `pass`; the record's JSON lines parse; the key appears nowhere. |
| O2 | A stand-in `complete()` that ignores cancellation: the pre-cancelled checks, `cancel_first_token` and `cancel_mid_stream` `fail`; `cancel_non_stream` `inconclusive` (a delayed normal return); usage checks and `cancel_late` `pass`; verdict `fail`. |
| O3 | Missing usage: OpenRouter → usage checks `fail`, cancellation checks `pass`; `openai_compat` → usage checks `inconclusive`, verdict `incomplete`. |
| O4 | States and verdicts: `AuthError` blocks every check after one call; a `Result` before the trigger, a late `Cancelled(sent=False)`, and final-only text plus reasoning after commit are `inconclusive`; one admitted callback after `cancel()` passes on `cancel_mid_stream`; the verdict function, `MAX_REQUESTS` and the pytest mapping. |
| O5 | Stop during a held non-streaming check → `inconclusive` ("stopped by the owner"), nothing later starts; a call ignoring `cancel` hits the watchdog (`fail`, `stuck`), the late result emits nothing; Stop wakes a trigger wait; `run()` returns within watchdog + cleanup with `cleanup_pending`; Stop during held discovery. |
| O6 | Route selector: `default` → `/v1/responses`; `native` with an id → one discovery request, then `/api/v1/chat` with the discovered id and `model_arg: "ModelInfo"` (`"id"` when missing); a `ModelInfo` → no discovery; a discovery error blocks every check; `native` off LM Studio is refused. |
| O7 | Cost: reported subtotal 0.0025 from three `Result`s, unknown-cost count 3 from the `sent=True` cancellations, labelled incomplete. |

### 12.11 Tool calling (added in v9)

`tests/test_tools.py`, with synthetic fixtures `chat/or_tool_call_synthetic.{json,sse}` (two fragmented calls, interleaved text, streamed `reasoning_details`, a usage-only chunk), `chat/compat_tool_call_synthetic.{json,sse}` (llama-server style, `reasoning_content`, `content: null`) and `responses/resp_tool_call_synthetic.{json,sse}` (reasoning item with `encrypted_content`, message, function call; full Responses event sequence). The fake server records each request's raw bytes (`raw`).

| ID | Test |
|---|---|
| T1 | Preflight: `check_tool_request()` accepts valid route/settings/tools/pin/retry combinations; each refusal (LM Studio `"off"`, `openai_compat` reasoning, unsupported settings, empty/duplicate/non-`ToolDefinition` tools, every OpenRouter pin violation, retry limits) raises the same class and message from `complete_with_tools()` with zero connections; unknown keywords raise `TypeError`; preflight opens no socket; call-specific checks and the missing OpenRouter key precede sending. |
| T2 | `ToolDefinition`: the name rule; malformed parameters (non-mapping, non-object type, non-string keys, non-finite float or `Decimal`, unsupported types, cycles); the definition is a deep, read-only, hashable snapshot. |
| T3 | `ToolOutput` requires non-empty strings; `ToolCall` holds strings verbatim. |
| T4 | `ToolTurn()` raises `TypeError`; attributes, `replay` and `route_identity` are read-only; pickling raises; shallow and deep copies keep `clean`, `tool_calls` and `replay`. |
| T5 | Call and continue on OpenRouter, `openai_compat` and LM Studio Responses, streamed and not: exact calls; route tool format; `store: false` on Responses; `require_parameters: true` added on a copy; the continuation carries history, the replay snapshot and outputs in call order (supplied reversed); OpenRouter `reasoning_details` merged and replayed, else `reasoning`; no reasoning replayed on `openai_compat`; streamed equals non-streamed; narrower function set and a final-answer turn are sent as given. |
| T6 | Repair feedback: unknown names, schema-invalid and malformed JSON arguments are preserved verbatim and answered under their IDs (both routes); exact wire numbers (an integer above 2**53, a 28-digit `Decimal`, `"007"`, nested values, `additionalProperties: false`). |
| T7 | Completed-turn boundary: Chat `length`, filtered and unknown finishes → diagnostic (`tool_calls == ()`, `clean is False`, refused on replay); `stop` clean with or without calls; `[DONE]` without `finish_reason`, `finish_reason` without `[DONE]`, `tool_calls` without calls, extra choices, missing or conflicting IDs, missing index, non-string arguments, duplicate IDs → `ResponseFormatError`; provider errors → `BackendError`; a reset mid-call → `BackendError`. Responses `incomplete` (length and non-length) → diagnostic; missing or non-terminal status, a completed response with an unfinished call item, terminal event/status mismatch, streamed fragments that disagree with the terminal output, a stream ending mid-call → `ResponseFormatError`; done items reconstruct an empty terminal output. |
| T8 | Replay identity: a different model, base URL, reasoning, provider pin or kind is refused with no request; an equivalent policy in a fresh mapping with lists and another key order, an equivalent base URL and a rotated key continue; `1` and `1.0` differ. |
| T9 | Pairing: missing, duplicate, orphaned, unknown and misplaced outputs are refused; IDs reused by a later turn pair within their own turn; `complete()` refuses tool entries before sending; a forged `ToolTurn` is refused. |
| T10 | Stop: cancellation mid-stream exposes no calls (`Cancelled`, `sent=True`, partial text); a pre-cancelled handle sends nothing; callback exceptions propagate. |
| T11 | Mutating `Result` diagnostic data cannot change `replay` or the continuation; copied turns replay; keys are redacted from tool-route errors. |

### 12.12 HTTP 429 recovery (added in v9)

`tests/test_retry.py`. Backoff is observed by patching `_Watch.pause` (cancellation is still honoured); the HTTP-date clock by patching `_http._now`; per-attempt timeouts by recording `OpenerDirector.open`.

| ID | Test |
|---|---|
| L1 | Default: one request for a 429, both entry points and stream modes. |
| L2 | 429→429→success: three requests with byte-identical bodies, routing retained, events `(1,2,1.0,429)`, `(2,3,2.0,429)`; `RetryEvent` fields and immutability. |
| L3–L4 | Exhaustion raises the last redacted 429; three retries wait 1, 2, 4 seconds. |
| L5 | `Retry-After` seconds, future and past dates, invalid and too-long values; the parser. |
| L6 | `max_retry_wait` of 0 and 2.5. |
| L7–L8 | Not retried: 500, 400, 503 with `Retry-After`, malformed body, a streamed 429 error, 401, timeout, a callback raising `BackendError(status=429)`. |
| L9 | Cancellation before send (`sent=False`), during a real backoff wait (woken at once, `sent=True`), during a later attempt, from `on_retry`. |
| L10 | `on_retry` exceptions propagate as the same object, even after it cancelled the handle. |
| L11 | Every attempt gets the full timeout: 900 s by default (beyond 0.1's 120 s), or the caller's. |
| L12 | Concurrent calls keep separate retry state. |
| L13 | Invalid retry arguments make no connection; opting in does not change the body. |

---

## 13. NEL migration (separate change, after v1 ships)

This is not part of the package work. It is recorded so the API is checked against its first consumer. It applies only to `workflows/proforma_v1/model_client.py`.

| NEL concept | Package equivalent |
|---|---|
| `Binding.base_url`, `api_key`, `api_key_env` | `Endpoint(kind, base_url, api_key, api_key_env)` |
| `_is_lmstudio(binding)` (localhost host, or pipeline name starting `lmstudio`) | NEL chooses `kind="lmstudio"` under the same rule; an OpenRouter host → `"openrouter"`; otherwise `"openai_compat"` |
| `reasoning`: `default` / `none` / `low` / `medium` / `high` | `None` / `"off"` / `"low"` / `"medium"` / `"high"` |
| `temperature`, `max_tokens` (always sent) | Pass them explicitly on every call |
| `provider_routing` | `provider=` |
| `timeout_s` | `timeout=` |
| `NEL_MODEL_STREAM` env switch | NEL passes callbacks when streaming is on |
| `_ActivityWriter.reasoning/output` | `on_reasoning` / `on_text` callbacks |
| Activity `finish` event (`finish_reason`, `streamed`, `transport`) | From `Result.finish_reason`, `Result.transport`, and whether callbacks were passed. On `lmstudio_native`, `finish_reason` is now `None` (NEL logged `"stop"`). |
| `Completion(content, usage, generation_id, reasoning, reasoning_details)` | `Result.text`, usage dict (below), `Result.response_id`, `Result.reasoning`, `Result.reasoning_details`. `response_id` is `None` on `lmstudio_native` (`store: false` by default); the ledger records no generation id for those calls. |
| `TruncatedCompletion` | NEL raises it when `Result.truncated` |
| "provider returned an empty completion" | NEL raises it when `not Result.text.strip()` |
| Streaming → non-streaming fallback, Responses → Chat fallback | Dropped. If NEL needs them, it implements them on top of the package. |
| Implicit redirect following | Dropped. A redirecting `base_url` fails with the §9.5 message; configure the final URL. |

The usage dict for NEL's ledger (`scripts/model_usage.record_call`) is rebuilt from the `Result`:

```python
{"prompt_tokens": u.input_tokens, "completion_tokens": u.output_tokens,
 "total_tokens": u.total_tokens, "reasoning_tokens": u.reasoning_tokens,
 "cached_tokens": u.cached_input_tokens, "cache_write_tokens": u.cache_write_tokens,
 "cost_usd": result.cost,
 "cost_details": {"upstream_inference_cost": raw_usage["cost_details"]["upstream_inference_cost"]}}
```

Omit keys whose value is `None`, as NEL's normaliser did. Include `cost_details` only when it is present in `raw_usage`.

NEL's `SECRETS` store, and its injection of keys into child processes, stay in `ui/server.py`. NEL constructs `Endpoint(api_key=SECRETS.get(env) or None, api_key_env=env)`.

---

## 14. Deviations from NEL (complete list)

| # | Deviation | Reason | Test |
|---|---|---|---|
| 1 | No exception on empty text or truncation | Policy belongs to the caller | P2 |
| 2 | No streaming → non-streaming fallback | NEL treated HTTP 400/422 as "streaming unsupported", which re-sends genuinely bad requests and hides their errors. Both target backends stream. | S8 |
| 3 | No Responses → Chat Completions fallback on LM Studio | It was a third calling method, needed only for LM Studio versions before 0.3.29. Raise with a version message instead. | E1 |
| 4 | `None` arguments are omitted from the body | Lets backend defaults apply; NEL parity is achieved by passing values explicitly | R2 |
| 5 | Reasoning tokens and cached tokens are read from Responses-style `*_tokens_details` | Bug fix: NEL missed reasoning tokens on the Responses route | P4 |
| 6 | Mid-stream error chunks and `error` events raise | NEL returned partial text as success | S6 |
| 7 | Streams ending without a completion marker raise | A dropped connection must not look like success | S7 |
| 8 | Native route: `truncated` inferred from output tokens against the effective cap (§6.4); `finish_reason` is `None` | That API reports no stop reason. NEL never detected truncation there and always reported `"stop"`, presenting an inference as a backend fact. | P7 |
| 9 | `reasoning` on `openai_compat` raises `UnsupportedSetting` | NEL silently ignored it, which can cost minutes per call on local models | R3 |
| 10 | `provider` on non-OpenRouter kinds raises | NEL sent it to any Chat Completions server | R5 |
| 11 | Discovery returns structured `ModelInfo`, uses LM Studio's native model list, and lists per-model OpenRouter providers | Needed to find models and per-model providers; NEL returned IDs only and the global provider catalogue | D1, D2 |
| 12 | Discovery failures raise | No UI "notes" in a library | D4 |
| 13 | Transport chosen by explicit `kind`, not by detecting a localhost host | NEL treats any localhost server (e.g. llama-server) as LM Studio | R1 (G7) |
| 14 | Native route sends `store: false` by default; `Result.response_id` is then `None` there | LM Studio stores native chats by default. A stateless library should not leave server-side history, and the route already flattens history, so stored state is never used. | R9, P9 |
| 15 | HTTP redirects are not followed | urllib's default handler forwards `Authorization` to the redirect target and turns POST into GET | E8 |
| 16 | Malformed SSE `data:` events raise `ResponseFormatError` | NEL skipped them, which can return success with text missing | S4 |
| 17 | `ProviderInfo.slug` comes only from `tag`; there is no name-derived fallback | A display name is not a routing identifier | D2 |
| 18 | Responses and native streams stop reading at their terminal event (`response.completed` / `response.incomplete` / `response.failed` with a dict `response`; `chat.end` with a dict `result`), not at the end of the HTTP body | NEL read until the server closed the body. A slow close by the server or a proxy could delay a finished generation or turn it into a timeout. | S13 |
| 19 | Ordinary streamed completions can opt into an SSE idle timeout | Keep-alive comments can prevent the socket timeout from firing when a stream stops delivering data. | S15 |

Unchanged from NEL, on purpose:

- multi-turn flattening on the native route;
- the reasoning-alias selection rule;
- the Responses reasoning-delta matching rule;
- a per-read socket timeout with a 900 s default;
- ModelSpell never adds `previous_response_id`, and sends no `store` field on the Responses route;
- the Chat Completions stream reads until `[DONE]` or the end of the body;
- cost taken from `usage.cost` with no request flag.

---

## 15. Later tool-calling support (superseded in v9 by §21)

Kept as history. 0.4.0 adds tool calling through a separate entry point (§21), so `Message`, `Result` and `complete()` keep their 0.3.0 field contracts; `complete()` still ignores `tool_calls` in a response.

v1 should avoid foreclosing tool calling in a later version. It does **not** promise that tool calling can be added without any API change. For example, assistant turns that carry only tool calls may need `Message.content` to accept `None`, and a later version would introduce that deliberately.

These v1 constraints keep that path open at little cost:

- Do not raise or drop data when `message.content` is `None` and `tool_calls` is present: return `text=""` and ignore the `tool_calls` field. Responses `function_call` items and native `tool_call` items are likewise ignored without error.
- Keep `Result` fields keyword-constructible, so new fields with defaults (for example `tool_calls=()`) can be appended.
- Keep body building and response parsing per route in one place each (§11 suggests the route modules).
- Keep `Message` rejecting unknown keys (§5), so tool fields such as `tool_calls` and `tool_call_id` are added deliberately.
- `reasoning_details` is already kept verbatim. v1 builds nothing on it (no replay, no reconstruction).

---

## 16. Implementation order

1. `errors.py`, `_types.py` with validation (including `field(hash=False)` fields), and the K1 and K6 tests. This fixes the public API first.
2. `_http.py`: the per-call no-redirect opener, request building, error mapping, and redact-then-truncate. Then the test-server fixture (including proxy-variable clearing and the hold-open mode) and tests E1–E9.
3. `_sse.py` (strict about malformed data), `_reasoning.py`, `_usage.py`, with unit tests (S4, P4, P5).
4. `_routes/chat.py`, with R1–R3 for chat, and the P and S tests for the chat fixtures.
5. `_routes/responses.py`, then `_routes/lmstudio_native.py` (`store: false` by default, effective-cap truncation, stopping at the terminal event), each with their R, P and S tests, including R9, P7, P9 and S13.
6. `_complete.py` (validation, dispatch, `extra` merge, effective cap, callbacks, cancellation): R4–R8, S1–S3, S11–S12, K4.
7. `_discovery.py`, with D1–D5.
8. Capture fixtures with the §12.2 procedure where servers are available, and write the fixture coverage table.
9. `examples/basic.py`, packaging, K2, K3, K5, README.
10. Run the full suite. Then run the live suite where servers are available, including V1. Report every skipped live check and verification explicitly.

**v6 (package 0.2.0):** route `FIELDS` and `RANGES`, then `build_body()` taking `settings` (G10–G12); the shared setting checks (R2, R4, R5, R10–R13, R15); `supported_settings()`, `check_settings()` and exports (R14, R16, K1); the developer UI (§18.3, U3, U6–U10, then the manual check list); README, DEVEL, NEWS, design history; V2 against every available backend, classified and applied; full suite and `build_release.py --smoke`.

**v7 (package 0.2.1):** `top_p` in the Responses `FIELDS` and the refusal messages (G13, R10, R14, R16); ModelInfo argument normalisation and conditional native reasoning (M21-7–M21-9, R17); live fixture, V2 metadata and probe discovery/usable-answer summaries with offline tests (§12.9); README, DEVEL, NEWS, design history; LM Studio live checks on models with and without reasoning configuration, including V2 Responses `top_p` through the named argument `accepted`; full suite and `build_release.py --smoke` at release.


**v9 (package 0.4.0):** the 429 transport (prepared-bytes POST, transport-origin marker, `Retry-After`, interruptible pause) with L1–L13; frozen JSON values and exact encoding; tool types, shared validators, route adapters and `complete_with_tools()` with T1–T11 and the K1/K6/C8 updates; the installed-wheel tool smoke; documents and version; VT on every available backend.

**v8 (package 0.3.0):** Phase A, the library: `_cancel.py`, the watched transport in `_http.py`, commit points in `_sse.py` and the routes, admission in the accumulator, `cancel=` in `complete()` (§6.10, §9.6), with C1–C9, S14 and the R1/K1/K4 changes; Phase B, the owner-check battery (§18.4) with O1–O7; Phase C, the developer UI (§18.3) with U11–U16 and the manual check list; Phase D, documents and version. Each phase is gated by the full offline suite.
---

## 17. Implementation-time verification

There are two verifications, V1 and V2. Both run in the live suite (§12.9). Record their outcomes and evidence in `tests/fixtures/README.md`. No verification decides any request default: every default in this spec is fixed.

For 0.2.1, `python -m pytest -m live -s -k "test_live_lmstudio and off"` MUST pass once on a model with
reasoning configuration and once on a model without it (two short requests each), and V2's Responses
record for `top_p` through the named argument MUST be `accepted`. Both were met on 29 October 2026
(`tests/fixtures/README.md`). These are request/response checks (HTTP status,
transport), not checks of model output (M21-3). Native V2 records carry `model_reasoning_options`:
the discovery tuple as a JSON list, or `null` when absent or empty. Their `model` is the id, while
the request receives the same ModelInfo object.

**V1 — OpenRouter discovery-to-routing round trip.**

1. Call `list_providers()` for `MODELSPELL_LIVE_OPENROUTER_MODEL`. Capture the response as a fixture, and record whether every entry has `tag` and `provider_name`.
2. Choose an entry with a non-`None` `slug`. If the model has a provider with two or more endpoints, prefer one of those.
3. Call `complete()` with `provider={"order": [slug], "allow_fallbacks": False}`. Assert that the call succeeds and that `Result.provider` equals that entry's `name`.
4. If a provider has two or more endpoints, record their tags. Distinct tags (for example `x` and `x/turbo`) indicate that `tag` is endpoint-level; identical tags indicate that it is provider-level. `Result.provider` reports only the provider name, so it cannot distinguish variants itself.

No code depends on the outcome. `slug` stays `tag`, passed verbatim, and `None` when `tag` is absent. If the round trip fails, report it; do not add a fallback.

**V2 — backend compatibility of the generation-settings tables (added in v6, before release).** The support and range tables (§6.7, §6.8.2) come from backend documentation checked on 27 October 2026; the llama-server facts come from a secondary source. V2 is a proportionate, opt-in compatibility check against real servers, run in the live suite, with its evidence recorded in `tests/fixtures/README.md`. No code path depends on it at runtime, and no runtime probing or capability cache is added to handle its outcomes.

*What it can establish.* A successful request shows that the backend **accepted** the request, not that a setting was applied. V2 does not try to prove that a sampler changes output. Each check records one outcome: `accepted` (the request succeeded), `refused` (the backend rejected the request with an error attributable to the setting) or, in the summary, `effect_unverified` for every accepted setting whose effect was not observed. Each record carries backend and server version where available, route, model, OpenRouter provider where relevant, the setting and value, the outcome, and the HTTP status or error class.

*Checks*, for each available backend (OpenRouter with a pinned provider, LM Studio native, LM Studio Responses, llama-server as `openai_compat`):

1. Each supported setting once, at a non-default valid value, streaming.
2. For each range in §6.8.2, the boundary value and a value just outside it, through `extra` (bypassing validation). An `accepted` out-of-range value does not by itself change the range.
3. Each unsupported setting on LM Studio Responses and on llama-server, through `extra`. An accepted field is `effect_unverified`, never "ignored" or "applied".
4. On llama-server, `repetition_penalty` and, separately, `repeat_penalty`, through `extra`.

*Classifying a refusal* before it changes anything: (1) **route or schema limitation** — documented, or the same refusal across models (and providers) naming the field; (2) **model or provider limitation** — the refusal names the model/provider or does not recur with another; (3) **unrelated failure** — authentication, availability, rate limits, network.

*What outcomes change:* a route limitation moves the setting to "—" for that route, with the evidence recorded; a model or provider limitation changes nothing in the table and is listed in the README as a known restriction; an unrelated failure is re-run or reported as not completed; ranges change only under §6.8.2's rule; if llama-server accepts `repetition_penalty`, adding it to the `openai_compat` column is the owner's decision, recorded in the design history.

*What V2 never does* (v7, M21-3): decide anything from model output. Sampled text is not reproducible, so a check built on it is a statistical test with a false-pass risk. Live checks record only whether a request was accepted or refused. For 0.2.1, V2's Responses record for `top_p` sent through the named argument must be `accepted` before release.

*Skipped backends* are reported as skipped, with the reason. Their rows ship as documented and are marked **unverified** in the README. A skipped check is never described as verification, and a check against one `openai_compat` server never as verifying others.

**V3 — usage while streaming (added in v8).** OpenRouter documents that full usage is always included in every response and that `stream_options.include_usage` has no effect, so modelSpell sends nothing new on any route (M30-8). The usage rows of the owner checks' Full run on OpenRouter are the evidence. If `stream_usage` fails, classify it with this table (a separate two-call script comparing an unasked request with one carrying `stream_options` through `extra` separates the middle rows):

| Evidence | Action |
|---|---|
| Streamed and non-streamed calls report usage unasked | Expected. No change; record the rows. |
| Unasked streamed omits usage; with `stream_options` it is reported | Send `stream_options.include_usage` on streamed OpenRouter requests (a recorded departure from the goldens), before the release candidate. |
| Neither streamed request reports usage | No request change; record the limitation; README says streamed OpenRouter usage is not reported. |
| Non-streamed omits usage | Not a streaming problem; classify as for V2 (route, model or provider, unrelated); no request change. |

**Owner checks (added in v8).** Run the Full preset (§18.4) once on each available backend before the release candidate and record the record, with its verdict, in `tests/fixtures/README.md`; LM Studio and llama-server are recorded as blocked until they are available. A conclusive `fail` attributable to modelSpell or the battery blocks the release; inconclusive and blocked rows never do. The README claims live verification only for stages whose check passed.

**VT — tool-call round trips (added in v9).** `python -m pytest -m live -s -k vt`, with the live variables of §12.9. For each available configuration (LM Studio Responses at the default reasoning and at `"high"`; OpenRouter with an explicit pin; llama-server as `openai_compat`), streamed and non-streamed: offer two benign functions, require a real call, return its output under the same ID, continue, then send a final-answer request with a narrower function set. Each turn prints one `VT {...}` record with backend, model, stream mode, reasoning, the requested provider, acceptance, `clean`, finish, call names and the reported provider. Request acceptance and model outcome are separate fields; a model that answers without calling verifies nothing and the test skips. On OpenRouter, compare the reported provider name with the matching discovery row, using the attribution rules in [provider refactor v6](model_provider_refactor_v6.md#provider-attribution). A confirmed conflict fails, and missing or ambiguous attribution remains `unverified`. Malformed arguments and unknown names cannot be forged live (replay accepts only parser-built turns), so failure injection is offline (T6, T7). Record the lines in `tests/fixtures/README.md`; mark unavailable configurations blocked. AgentWiz admits only configurations whose VT run passed.

### Definition of done

- All tests in §12.3–§12.8 pass.
- (v9) T1–T11 and L1–L13 pass, the installed wheel passes the tool smoke, and VT has been run or recorded as blocked per configuration. For publication, follow [DEVEL.md](../DEVEL.md#branches-and-releases). The [named OpenRouter gate and AgentWiz retest](model_provider_refactor_v6.md#7-release-acceptance) are historical, not release requirements.
- A captured success-path fixture exists for each route and discovery URL where a server was available. Every synthetic fixture is labelled in the coverage table, with a reason for synthetic success-path fixtures.
- The wheel installs into a clean venv and imports with no other packages present.
- V1 has been run, or is reported as skipped with the reason.
- V2 has run for each available backend, or is reported as skipped with the reason; outcomes classified, applied and recorded; nothing skipped described as verified.
- The §18 release machinery and developer UI exist and their tests (K7, U1–U16) pass; the UI manual check list (§18.3) has been followed once.
- (v8) C1–C9, S14 and O1–O7 pass; the owner checks' Full run has been attempted on OpenRouter and recorded, with no unresolved `fail` attributable to modelSpell or the battery.
- `README.md` documents:
  - the public API and the route table (§6.3);
  - the per-subtask configuration example (§6.6);
  - that §7 bodies are defaults and that `extra` overrides are raw, unvalidated and the caller's responsibility (§6.4);
  - native-route flattening and `store: false` by default, and what `reasoning="off"` changes (§7.3);
  - that Responses-route retention is backend-dependent and undocumented, and that `extra` can carry `store` but its effect on that route is unverified (§7.2);
  - the native truncation heuristic, its false positives and negatives, and `finish_reason=None` (§8.8);
  - the non-streaming timeout consequence (§9.4);
  - the redirect policy (§9.5);
  - the secrecy guarantees and limits (§4.3);
  - the narrow `openai_compat` claim, naming llama-server, vLLM and Ollama only as untested candidates (§1);
  - minimum LM Studio versions (0.3.29 for Responses; 0.4.0 for `reasoning="off"` and `list_models`);
  - a statement that ModelSpell is a controlled adaptation of NEL (§0), and the deviations list (§14);
  - a link to the fixture capture procedure (§12.2);
  - installation from the release wheel pinned by URL and sha256, the naming (`modelSpell` / `modelspell`) and the MIT license (§18);
  - (v6) the support table (§6.7) with rows V2 left unverified marked as such, and any model or provider restrictions V2 found; `supported_settings()` and `check_settings()` with an example of checking settings before starting a streamed response; "sent is not applied" (§6.7.3) including `require_parameters` and what it does and does not establish; that `top_k` and `min_p` on `openai_compat` are extensions and `repetition_penalty` is not sent there; that LM Studio's Responses route takes `temperature`, `max_tokens` and `top_p` (v7), on OpenAI's Responses reference which LM Studio's page refers to, and that the other seven are not sent and their effect through `extra` is unverified; the two behaviour changes for 0.1.0 callers (non-finite numbers, `temperature` route ranges); the per-subtask example with one advanced setting.

---

## 18. Version, release and developer tooling (added in spec v5)

This section governs repository tooling around the package. None of it changes library behaviour, and none of the tooling ships in the wheel.

### 18.1 Version

- The version is single-sourced in `modelspell/_version.py`, which contains exactly one line: `__version__ = "X.Y.Z"`.
- `pyproject.toml` declares `dynamic = ["version"]` and reads it with `[tool.hatch.version] path = "modelspell/_version.py"`.
- `modelspell/__init__.py` imports `__version__` from `_version.py`. It MUST NOT read a text file or package metadata at import, which would break §2.

### 18.2 Release artifact and workflow

- **The install artifact is the wheel** `modelspell-X.Y.Z-py3-none-any.whl`, attached to GitHub release `vX.Y.Z` with its SHA-256 in the release notes. GitHub supplies automatic source archives. The wheel is the supported install channel.
- **Wheel contents** are fixed by `packages = ["modelspell"]`: exactly `modelspell/**`, `METADATA`, `WHEEL`, `RECORD` and `licenses/LICENSE` (K7). The sdist target is restricted to `modelspell/`, `pyproject.toml`, `README.md` and `LICENSE`, so tests, the UI, scripts and docs never ship in either form.
- **`scripts/build_release.py`** builds from `git archive` of `HEAD` or the source specified by `--commit` (uncommitted edits are excluded and reported), requires a `## X.Y.Z` heading in `NEWS.md`, verifies the wheel's contents and metadata exactly, and with `--smoke` installs the wheel into a fresh venv and runs `scripts/smoke_installed.py` (K3). It prints the wheel path and sha256. `--changed-since TAG` exits 1 when any shipped file (`modelspell/`, `pyproject.toml`, `README.md`, `LICENSE`) changed since `TAG`.
- **Branches:** development on `devel`; `main` receives merges from `devel`.
- **`.github/workflows/tests.yml`** runs the offline suite and wheel smoke on pushes to `devel` and `main`, on pull requests, and when called by the release workflow. The matrix covers Python 3.10 and 3.13 on Linux and macOS.
- **`.github/workflows/release.yml`** runs on pushes to `main` and on manual dispatch on `main`. After the test matrix passes, it builds, verifies and smoke-tests the wheel from the tested commit. It checks that `main` still points to that commit, publishes the verified wheel with NEWS-derived notes and a hash-pinned install line, and checks the published wheel's digest. For an already published version, `build_release.py --changed-since vX.Y.Z` requires a version bump if shipped files changed. See the [release checklist](../DEVEL.md#pr-based-release).

### 18.3 Developer test UI

The UI exists to exercise the library by hand. It lives in top-level `ui/`, runs from a checkout with `python -m ui`, and uses only the public API (`complete`, `list_models`, `list_providers`, `supported_settings`, `Endpoint`, the errors). It is exempt from §2's library rules (it prints its address and reads its HTML file), because it is not part of the package.

- **Server:** stdlib `ThreadingHTTPServer` bound to `127.0.0.1` only. A per-launch random token is required on every request: as the `t` query parameter for the page, as the `X-Session-Token` header for API calls. Requests without it get 403.
- **Keys:** write-only, held in the server process's memory, keyed by `(kind, base_url)` after `Endpoint` normalisation, so a key set for one endpoint is never sent to another. Responses report only `key_set`. The `api_key_env` fallback still applies.
- **Page:** input box, optional system prompt, a **request panel** of generation settings, reasoning stream box, output box, Send and Stop, a status line (time, transport, finish reason, truncation, usage, cost, provider) and, in the Result panel, the settings sent followed by the full `Result` as JSON.
- **Settings dialog** (connection only): model source (`kind`), base URL, API key, model ID (with `list_models`), and provider for OpenRouter (with `list_providers`; "Any" sends no `provider`, a chosen endpoint sends `{"order": [slug], "allow_fallbacks": false}`, entries with `slug is None` are disabled). Held once per process, shared by every tab. The header summary shows model source, base URL, model, provider (OpenRouter) and key status.
- **Request panel** (v6): between the input box and Send/Stop. A basic row always visible — reasoning (Backend default, off, low, medium, high; hidden for `openai_compat`), temperature, max tokens — and an *Advanced* `<details>`, collapsed by default, with top-p, top-k, min-p, repetition penalty, presence penalty, frequency penalty, seed and stop sequences (a textarea, one per line). A Reset button clears every field. A one-line note says settings are sent as shown and whether the model applies them is up to the backend.
  - **Blank means not sent; zero is a value.**
  - **What has been set is never hidden:** while collapsed, the summary reads "Advanced (2 set)" or "Advanced (3 set, 1 not sent)".
  - **Which fields are sent:** the page enables only fields in `supported[level]` from `/api/state`, for the saved model source and the reasoning level selected in the panel. Other fields stay visible, disabled and keep their value, labelled "not sent at this reasoning level" (sent at another level of the same source) or "not sent with this model source". Fields re-evaluate when reasoning changes and after the dialog is saved.
  - **Parsing:** blank or whitespace is not sent; number fields use `Number()`, and the page refuses (status-line message, nothing sent) only non-numeric text, non-finite values (e.g. `1e400`, which `JSON.stringify` would turn into `null`), and, for max tokens, top-k and seed, values that are not safe integers. Ranges and integer-versus-decimal for other fields are left to modelSpell. Stop sequences are split on newlines, a trailing `\r` removed, empty lines dropped; none left means not sent. A stop sequence containing a newline cannot be entered.
  - **Per tab, not saved:** generation settings live in the page only; nothing is written to the server or browser storage.
- **Routes:**
  - `GET /api/state` returns the connection settings, `key_set`, `version` and `supported`: for each reasoning level the saved `kind` allows, the sorted names from `supported_settings(kind, level)`; the key `""` stands for `None`. For `openai_compat` only `""` is present. It no longer contains `reasoning` or `max_tokens`.
  - `POST /api/config` takes the connection settings and the write-only key as before; a body containing `reasoning` or `max_tokens` is refused with HTTP 400 ("moved to the request panel; send it with /api/complete") and changes nothing.
  - `POST /api/complete` takes `prompt`, `system` and optional `settings`, an object whose keys are a subset of the eleven page-set generation arguments (`provider` comes from the dialog). A `settings` value that is not an object, or has a key outside the eleven, gets HTTP 400 before streaming and nothing is sent upstream. `null` values and absent keys are not passed, and `reasoning: ""` is treated as `null`; every other value passes to `complete()` unchanged (never converted with `value or None`, which would drop zeros). The server does no value checks; modelSpell's refusals arrive as one `error` event, and nothing is sent upstream. The UI exercises `complete()` directly and reports its validation errors through the stream.
- **Calls:** single-turn, always streamed. Events are newline-delimited JSON: `reasoning` and `text` fragments, then one `result` or one `error`. The `result` event carries `settings_sent`: the generation arguments passed to `complete()` (including the provider pin), non-`null` only. They are what was sent, not a statement of what the model applied.
- **Cross-tab limits.** If another tab changes the model source, a page's `supported` lists are stale until it reloads; its next request may carry a setting the new route refuses, which arrives as an `error` event. No revision checks are made.
- **Stop** (v8): `/api/complete` creates a `CancelHandle` per request, registers it under a random ID and sends `{"type": "started", "id": ...}` first. `POST /api/complete/stop` with `{"id": ...}` cancels that handle (`{"stopping": true}`; `{"already_finished": true}` for an unknown or finished ID; 400 without an ID). The stream then ends with `{"type": "cancelled", "sent": ..., "partial": ...}`, and the status line says "stopped — request not sent" or "stopped — the request may have been sent; the backend may keep generating". Stop therefore acts before the first token. Browser disconnect is unchanged: noticed at the next write, it cancels through the callback. The status line says "usage not reported" when `result.usage` is `null`.
- **Owner checks section** (v8, M30-21): one button, **Run owner checks** (the Full preset), and **Copy record**; other presets under "Other presets"; for LM Studio a route selector. `GET /api/state` adds `presets`, `default_preset` (`"Full"`), `checks_running` and `checks_stuck`. `POST /api/checks` (`preset`, `route`; 400 for an unknown preset or `native` off LM Studio; 409 while the slot is occupied) streams `plan`, `stage`, one `check` per finished check and `done`, with a `progress` event about once a second while a check runs; a failed write stops the battery. `POST /api/checks/stop` stops it. The server holds at most one battery, and its slot stays occupied until every worker thread has exited. The page shows plain statuses only ("Running check 3 of 8: cancel_mid_stream (4.2 s)", "Stopping…", "Done: 7 of 8 passed (incomplete)", "Checks ended; a request is still shutting down…").

| ID | Test (`tests/test_ui.py`) |
|---|---|
| U1 | Missing or wrong token → 403 for the page and every API route; the correct token serves the page. |
| U2 | A stored key is reported only as `key_set`, never returned; it is not sent after switching to another endpoint, is sent again after switching back, and `api_key: ""` clears it. |
| U3 | `/api/complete` events concatenate to `Result.text` and `Result.reasoning`; the request carries the system message and the provider pin from the dialog settings, and reasoning and max tokens from the request's `settings`. |
| U4 | A backend error becomes one `error` event; an invalid configuration → 400. |
| U5 | Closing the browser connection mid-stream cancels the call and closes the upstream connection. |
| U6 | Settings reach the backend under the route's names: OpenRouter with all eleven page-set arguments, each under its wire name; LM Studio with reasoning `off` goes to `/api/v1/chat` with `top_k` and `repeat_penalty`; `null` and absent keys never appear; `settings_sent` equals exactly the non-`null` arguments passed. |
| U7 | `/api/state`'s `supported` equals `supported_settings()` for every allowed level of the saved `kind`; after switching to `openai_compat`, only `""` remains, without `reasoning`. |
| U8 | `settings` not an object or with an unknown key → 400; `top_k` on LM Studio with reasoning `low` → one `error` event naming `UnsupportedSetting`; `temperature: 3` on OpenRouter → one `error` event naming `ConfigError`. The fake backend receives zero requests in each case. |
| U9 | `/api/config` with `reasoning` or `max_tokens` → 400, and `/api/state` is unchanged afterwards. |
| U10 | Zero values survive: `temperature: 0`, `top_k: 0`, `seed: 0` on OpenRouter arrive in the body as `0` and appear in `settings_sent`. |
| U11 | (v8) The new routes (`/api/complete/stop`, `/api/checks`, `/api/checks/stop`) answer 403 without the token. |
| U12 | Stop through the handle: with the fake held before headers, `started` carries an ID; stopping it → `{"stopping": true}`; the stream ends with one `cancelled` event with `sent: true` within 1 s; the fake sees the client close; a second stop → `already_finished`; a missing ID → 400. |
| U13 | Owner-check route (Quick, lowered timings): one `plan`, three `check`, one `done` (with `progress` allowed); `record_jsonl` parses and holds no key; a second run during the first → 409; `checks_running` during the run. |
| U14 | Owner-check Stop during a held non-streaming check: exactly one final `check` for the stopped check (`inconclusive`, "stopped by the owner"), then `done` with `stopped: true`; no later check starts; `checks_running` becomes false once the battery finishes. |
| U15 | `/api/state`'s `presets` match the battery's definitions and `default_preset` is `"Full"`; an empty body runs Full; `native` off LM Studio → 400. |
| U16 | Stuck slot: a stand-in that ignores `cancel` and blocks gives `done.stuck`; `checks_running` and `checks_stuck` stay true and a new run → 409 until it is released. |

The HTML and JavaScript are not tested automatically, and no browser-automation dependency is added. The manual check list in `DEVEL.md` ("Developer test UI", items 1–10 from v8) is followed once after page changes.

### 18.4 Owner checks (added in v8)

`ui/owner_checks.py` (not shipped) is a fixed battery of live checks, using only the public API and the standard library. The developer UI and `pytest -m live` both use it (M30-10).

- **Fixed inputs.** `SHORT` (system "Reply with one short word.", user "Say ok.", `max_tokens=16`); `COUNT` (count from 1 to 300, `max_tokens=1024`); `PADDED` (1,200 numbered filler lines then "Reply with the word ok.", about 83,000 characters, `max_tokens=16`). `timeout` 60 s per call. Timing: first-token trigger 1.5 s, non-streaming trigger 2.0 s, bound 1.0 s, watchdog 90 s, cleanup wait 5 s; discovery timeout 15 s; at most 12 requests per run.
- **Checks.** `stream_usage`, `nonstream_usage`, `cancel_pre_send`, `cancel_first_token`, `cancel_mid_stream` (cancel once the third fragment is delivered), `cancel_non_stream`, `cancel_late`, `cancel_reused`. **Presets:** Quick (3 calls, 3 requests), Cancellation (6, 4), Usage (2, 2), Full (8, 6; the default).
- **Route selector** (M30-18): `default` (`reasoning=None`), or `native` for LM Studio only (`reasoning="off"` with a `ModelInfo`: the caller's, or one found by a preparation stage of one `list_models()` call under the same Stop and watchdog rules).
- **Controller** (M30-16). One run is one `Battery`: a run thread executes the stages; each network operation runs in its own daemon worker thread; triggers are waits in the run thread that also wake on Stop. Each check gets a fresh handle (except `cancel_reused`, which reuses `cancel_late`'s). `stop()` cancels the active handle; the check in progress is recorded `inconclusive` ("stopped by the owner") and nothing later starts. A worker still alive at the watchdog is recorded `fail` ("still running at the watchdog") and the run ends `stuck`. `run()` returns after `done` plus a bounded cleanup wait, reporting `cleanup_pending` if a worker is still alive.
- **Row states:** `pass`, `fail`, `not_applicable`, `inconclusive`, `blocked`; only `pass` passes. `AuthError`, `ConnectError` and `BackendError` with status 402, 404, 429 or 5xx are `blocked`; an `AuthError` or `ConnectError` blocks the rest of the run without sending.
- **Classification of cancellation rows** (M30-20), by one ordered procedure. Pre-cancelled checks pass only on `Cancelled(sent=False)` within the bound. In-flight checks: (1) still running at the watchdog → `fail` (operational); (2) ended with a `Result` → `inconclusive`, unless two or more callbacks on one channel started after `cancel()` returned → `fail`; (3) ended with `Cancelled`: `sent=False` with a callback → `fail`; `sent=False` without → `inconclusive`; two or more callbacks after `cancel()` returned → `fail`; `partial` differing from the delivered fragments per channel → `fail`; `cancel()` to end above the bound → `fail`; for `cancel_first_token`, any callback → `inconclusive`; otherwise `pass`; (4) any other exception → `blocked` or `fail`. Usage rows pass with a `Result` whose callback concatenations match, whose transport matches the route, and which reports input and output tokens; missing usage is `fail` on OpenRouter and `inconclusive` elsewhere.
- **Run verdict** (M30-17): `fail` if any row fails; `pass` only if every applicable row passes and the run was neither stopped nor stuck; otherwise `incomplete`. pytest fails on `fail`, skips on `incomplete` with the rows that did not pass, and passes on `pass`.
- **Record** (OC-6): one `OC-CONFIG {...}` line, one `OC {...}` line per check (state, note, timings, `sent`, callback counts, usage, finish reason, transport, cost, served by, error), a Markdown table and a summary line with the verdict, "k of n passed", the other counts, the **reported cost subtotal** and the **unknown-cost** count (requests that were or may have been sent and reported no cost; M30-19). The key is scrubbed from the record text.
- **Release rule.** Skipped, blocked and inconclusive rows never block a release; a conclusive `fail` attributable to modelSpell or the battery does, until fixed. The README may describe a stage as verified live only if the check covering it passed in the recorded run.

---

## 19. Decisions of package 0.2.1 (added in v7)

From the *modelSpell 0.2.1 technical specification*, version 6. IDs are prefixed `M21-`. The specification's versions 1 to 5 used M21-2, M21-3 and M21-6 for an approach based on effect checks of model output. Version 6 withdrew that approach, and the design history records why.

| ID | Decision | Sections |
|---|---|---|
| M21-1 | `top_p` is sent on the LM Studio Responses route as `top_p`, with the existing value check only. The other seven sampling arguments stay refused there. | §6.7.1, §6.9, §7.2 |
| M21-2 | A route's documentation includes the reference it points to for fields it does not list. LM Studio's Responses page refers to OpenAI's Responses reference, so the generation settings that reference defines (`temperature`, `max_output_tokens`, `top_p`) count as documented. This covers only the named generation settings, not `store`. It replaces the 0.2.1 specification's earlier wording, which excluded references. | §1, §6.7.1, §7.2 |
| M21-3 | No release or support decision depends on model output. Live checks record acceptance and refusal only. Whether a server applies a setting stays unverified and documented as such. | §6.7.3, §12.9, §17 |
| M21-4 | The README says the seven unsent Responses fields are not sent, that LM Studio accepts them (and a made-up field) through `extra`, so acceptance shows nothing, and that OpenAI's reference does not define them. It does not say they are ignored. | README |
| M21-5 | Responses refusal messages suggest `reasoning="off"` only for settings the native route sends, and mark `extra` as effect-unverified. | §6.7.2 |
| M21-6 | `tests/probe_lmstudio.py` is a committed diagnostic with no verdicts. Its offline tests cover only what it sends and prints. | §12.9 |
| M21-7 | `complete()` accepts a `ModelInfo` as `model` and sends its `id`. An additive API change, so 0.2.1 is not API-identical to 0.2.0. | §3, §6.1, §10.1, R17 |
| M21-8 | On the LM Studio native route, a `ModelInfo` with no reasoning options means the body omits `reasoning`. A string model behaves as before. | §7.3, R17 |
| M21-9 | modelSpell still never discovers or caches capabilities itself (M2-16 unchanged). It uses only what the caller passes. `check_settings()` and `supported_settings()` are unchanged, and there is no client-side refusal for options lacking `"off"`. | §6.7, §6.9, §7.3 |

---

## 20. Decisions of package 0.3.0 (added in v8)

From the *modelSpell 0.3.0 technical specification*, version 4. IDs are prefixed `M30-`. Section references in the last column are to that specification; their content is folded into §6.10, §8.10, §9.6, §12.10, §17, §18.3 and §18.4 here.

| ID | Decision | Section |
|---|---|---|
| M30-1 | A public `CancelHandle` with `cancel()` and `cancelled`; `complete(cancel=...)`. Thread-safe, idempotent, never blocks, stays cancelled, no reset, no notification API. One handle may serve calls in turn or concurrently. | 4.1, 4.2 |
| M30-2 | Mechanism: each completion socket is created by modelSpell's watched connection and duplicated; `cancel()` shuts the duplicates down. urllib's opener, with `ProxyHandler` and `_NoRedirectHandler`, is kept. No threads, timers or polling. | 5 |
| M30-3 | One ending through a commit point per route, decided under the handle's lock; before it, end of input and any package error become `Cancelled`; after it, `cancel()` has no effect. | 4.5 |
| M30-4 | `Cancelled.sent`: `False` guarantees no byte of the HTTP request was written (after connect, tunnel and TLS); `True` means it may have been; always `True` for callback cancellation; `None` only on a caller-constructed instance. | 4.4 |
| M30-5 | Streamed fragments are admitted under the lock; none is admitted after cancellation takes effect; at most the one callback already admitted may start or run after `cancel()` returns; `partial` is defined per channel. After the commit point, admission continues. *Revised in version 2.* | 4.6 |
| M30-6 | Name resolution cannot be interrupted; cancellation then takes effect when it returns, before connecting. The bound also excludes time inside an admitted callback. | 4.3 |
| M30-7 | Pre-send errors that do not depend on timing (arguments, input, missing OpenRouter key) take precedence over a cancelled handle. | 4.2 |
| M30-8 | MS-7 resolves to sending nothing new on any route; Section 6.2's table decides what any contrary V-3 evidence leads to. | 2.2, 6 |
| M30-9 | Every completion uses the watched transport, with or without a handle; discovery keeps 0.2.1's opener (MS-6). | 5.1, 7.2 |
| M30-10 | The owner-check battery lives in `ui/owner_checks.py`, uses only the public API, and is used by the UI and by `pytest -m live`. Fixed prompts, caps and timings; eight checks; four presets; five row states, only `pass` passes; `MAX_REQUESTS = 12`. | 9 |
| M30-11 | The developer UI's Stop cancels through a handle via `POST /api/complete/stop`; the UI gains an owner-checks section, progress events and a usage status. | 10 |
| M30-12 | No browser automation for modelSpell's UI (§18.3 unchanged; plan §11.11). | 10.4 |
| M30-13 | HTTPS tests use a committed self-signed certificate, trusted through `SSL_CERT_FILE`. | 8.2 |
| M30-14 | Plan AT-7's "fake that ignores cancellation" is a stand-in for `complete()`, since a server cannot defeat client-side cancellation. A fake server omitting usage tests the usage checks. | 9.10 |
| M30-15 | Registering a socket and initiating its (non-blocking) connect are one step under the handle's lock; completion is awaited with `selectors` and the socket then returns to blocking with `timeout`. *New in version 2.* | 5.1, 5.3 |
| M30-16 | A tooling-only `Battery` controller owns the active check handle, Stop, the watchdog and stuck or abandoned work, including the native route's discovery stage; triggers are waits, not timers; all its threads are daemon threads; `run()` returns after `done` plus a bounded cleanup wait; the UI's slot is held until every worker has exited. *New in version 2; revised in version 3.* | 9.1 |
| M30-17 | Run verdict: `fail` if any row fails; `pass` only if every applicable row passes and the run was not stopped or stuck; otherwise `incomplete`, which pytest reports as skipped. The README claims live verification only for checks that passed. A conclusive `fail` attributable to modelSpell or the battery blocks the release until resolved; nothing else in a live run does. *New in version 2; revised in version 3.* | 9.5, 9.7, 9.8 |
| M30-18 | The battery's route selector (`default`, `native` for LM Studio, using a `ModelInfo` passed in or found by discovery). *New in version 2; revised in version 3.* | 9.2 |
| M30-19 | Owner-check cost is shown as a reported subtotal with a count of possibly billed requests whose cost is unknown; nothing is estimated. *New in version 2.* | 9.6 |
| M30-20 | Live cancellation rows are classified by one ordered procedure that decides first by how the call ended: pre-cancelled checks pass only on `Cancelled(sent=False)`; a `Result` after an in-flight cancellation is `inconclusive` whatever its timing, unless two or more callbacks on one channel started after `cancel()` returned; a `Cancelled` ending keeps the pre-commit admission, `partial` and bound rules; a watchdog expiry is an operational `fail` that Section 9.8 classifies. *New in version 3; revised in version 4.* | 9.3 |
| M30-21 | The owner's workflow is one button (**Run owner checks**, Full by default) and one copy; other presets are secondary; classification of failures is the implementer's, outside the routine UI path; pytest and Appendix A are developer tools. *New in version 3.* | 10.2, 12 |

---

## 21. Client-executed function calling (added in v9)

### 21.1 Entry points

```python
def complete_with_tools(
    endpoint: Endpoint,
    model: str | ModelInfo,
    input: str | Sequence[Message | Mapping[str, str] | ToolTurn | ToolOutput],
    *,
    tools: Sequence[ToolDefinition],
    reasoning=None, max_tokens=None, temperature=None, top_p=None, top_k=None, min_p=None,
    repetition_penalty=None, presence_penalty=None, frequency_penalty=None, seed=None, stop=None,
    provider: Mapping[str, Any] | None = None,
    timeout: float = 900.0,
    on_text=None, on_reasoning=None,
    cancel: CancelHandle | None = None,
    rate_limit_retries: int = 0, max_retry_wait: float = 30.0, on_retry=None,
) -> ToolTurn

def check_tool_request(
    kind, *, tools, reasoning=None, max_tokens=None, temperature=None, top_p=None, top_k=None, min_p=None,
    repetition_penalty=None, presence_penalty=None, frequency_penalty=None, seed=None, stop=None,
    provider=None, rate_limit_retries=0, max_retry_wait=30.0,
) -> None
```

- `complete_with_tools()` sends one model turn: one HTTP POST by default (more only under §6.11). It uses the existing named generation settings, route selection, timeout, text/reasoning callbacks (either enables streaming, §6.2) and `CancelHandle`. It takes **no `extra`**: the transcript, tools and routing policy have one source. Unknown keyword names raise `TypeError`.
- `check_tool_request()` runs the same route, setting, tool-definition, provider-pin and retry-limit validators as `complete_with_tools()`, with the same exception class and message, and needs no endpoint, key, transcript or network. `complete_with_tools()` additionally validates the endpoint, model, timeout, callbacks, `cancel`, `on_retry`, the input (replay identity and output pairing) and the OpenRouter key, all before sending.
- **Order of checks:** kind and reasoning (and the refusal of LM Studio `"off"`); the generation settings of §6.8.4; tools; the provider pin (§21.4); retry limits; then, in `complete_with_tools()` only, timeout, callbacks, `cancel`, `on_retry`, input, key.
- Every request carries a non-empty function list. On a final-answer turn the caller resends the definitions of the preceding tool-call turn with its outputs. If the model returns calls again, they are returned like any other calls; whether to dispatch them is the caller's decision.

### 21.2 Types

| Type | Contract |
|---|---|
| `ToolDefinition(name, description, parameters)` | Frozen dataclass. `name` matches `^[A-Za-z0-9_-]{1,64}$` (full match); `description` is a `str`; `parameters` is a mapping describing an object (a `type` key, if present, must be `"object"`). The schema is validated and deep-snapshotted at construction into read-only mappings and tuples. Accepted values: `str`-keyed mappings, lists or tuples, `str`, `bool`, `None`, `int`, finite `float`, finite `Decimal`. Cycles, non-string keys, non-finite numbers and other types raise `ConfigError`. Snapshots compare equal to the equivalent plain dicts and lists. |
| `ToolCall(id, name, arguments_json)` | Frozen dataclass of strings: the provider's call ID, function name and assembled argument string, verbatim (invalid JSON included). modelSpell never coerces a value, discards an unknown name or invents an ID. |
| `ToolTurn` | Not a dataclass; created only by the response parser (`ToolTurn()` raises `TypeError`). Read-only properties: `result: Result`; `tool_calls: tuple[ToolCall, ...]`, derived from `replay`; `replay`: a tuple of read-only mappings, or `None`; `route_identity`: a read-only mapping (§21.4); `clean: bool`, `True` exactly when `replay` is not `None`. A clean text-only turn has `tool_calls == ()` and can be appended to history. A diagnostic turn has `clean is False`, `replay is None` and `tool_calls == ()`, even when the backend supplied complete-looking calls, and is refused if appended. `copy.copy` and `copy.deepcopy` keep replay eligibility and share the immutable snapshot; pickling raises `TypeError`; reconstruction from saved diagnostics is unsupported. |
| `ToolOutput(call_id, content)` | Frozen dataclass; both non-empty strings. The caller serialises structured results and chooses the error format. |

`Result.truncated` still identifies truncation specifically. Diagnostics (text, reasoning, usage, finish reason, `reasoning_details`) are in `result`, which stays separate from the snapshot: mutating `result.raw_usage` or an item of `result.reasoning_details` cannot change `replay`, `tool_calls` or the continuation.

### 21.3 Transcript and replay

- History order, call order and IDs are preserved. Each assistant tool-call turn is followed by exactly one `ToolOutput` per call ID, in any order, before the next message or the end of input; outputs are serialised in the originating call order. Missing, duplicate, orphaned, unknown and misplaced outputs raise `ConfigError` before sending. IDs are matched within their originating turn only, so an endpoint reusing an ID in a later turn cannot cause a false match.
- A `ToolTurn` in the input must be parser-built (a private seal), clean and from the same route identity (§21.4); otherwise `ConfigError`.
- The continuation serialises exactly `replay`:
  - **Chat Completions:** one assistant message `{"role": "assistant", "content": <text, or null when empty with calls, or "">, "tool_calls": [{"id", "type": "function", "function": {"name", "arguments"}}]}`; on OpenRouter plus the assembled `reasoning_details` when non-empty, otherwise the returned reasoning text as `reasoning` when present; on `openai_compat` (llama-server) no reasoning, which stays in `result` for diagnostics. Outputs are `{"role": "tool", "tool_call_id", "content"}`.
  - **LM Studio Responses:** the terminal output items of types `message`, `function_call` and `reasoning`, verbatim and in order (opaque reasoning fields such as `encrypted_content` included). Outputs are `{"type": "function_call_output", "call_id", "output"}`. Every tool request on this route sends `store: false`; ordinary `complete()` requests keep their 0.3.0 body.
- Streamed OpenRouter `reasoning_details` fragments are assembled in arrival order: consecutive fragments with the same integer `index` and `type` are merged (`text`, `summary`, `data` and `signature` concatenated; other fields filled when absent); others are kept as separate items. OpenRouter does not document whether fragments of one block share an index; VT is the evidence.
- Tool definitions are sent as `{"type": "function", "function": {"name", "description", "parameters"}}` on Chat Completions and `{"type": "function", "name", "description", "parameters"}` on Responses. Tool request bodies are encoded by modelSpell's own JSON writer: identical to `json.dumps` for ordinary values, and exact for `int` and finite `Decimal` (its decimal string). The numbers on the wire are verifiable; provider-side numeric interpretation is backend-dependent; validating actual arguments against the schema is the caller's.

### 21.4 Route identity and the OpenRouter pin

`route_identity` holds `kind`, `base_url` (scheme and host lower-cased, default port and trailing slash removed), `model` (the ID sent), `transport` (`chat_completions` or `responses`), `reasoning` and `provider` (the effective policy, or `None`). Identities are compared as JSON values: mapping key order is ignored, lists and tuples are the same array, array order and scalar types are kept (`true` ≠ `1` ≠ `1.0`). The key is not part of the identity, so key rotation does not invalidate replay; checking the actual destination and its trust on every send is the caller's.

Every OpenRouter tool request, including the first, needs an explicit pin, checked by preflight and completion alike: `provider.order` with exactly one non-empty slug (a base provider slug, which may match several endpoints of that provider, or a qualified slug), `provider.allow_fallbacks is False`, `provider.only` absent or exactly that one slug, no `provider.ignore` entry equal to the slug or its base provider (case-insensitive), and `require_parameters` absent or `True`. The policy uses the same snapshot rules as the tool schema and preserves finite `Decimal` values in the exact tool encoder. modelSpell sends a copy with `require_parameters: true` added when absent; the rest of the caller's policy is preserved and the caller's mapping is never changed. Discovery of whether a provider supports tools stays the caller's (M2-16).

### 21.5 Terminal rules: when calls are released

Calls are released, and replay is enabled, only after a structurally valid response with a clean finish.

| Route | Clean | Diagnostic turn | Error |
|---|---|---|---|
| Chat Completions | explicit `finish_reason` `stop` (with or without calls) or `tool_calls` (at least one call); streaming also requires `[DONE]` | any other explicit `finish_reason` (`length`, `content_filter`, unknown) | `error` finish or error object → `BackendError`; missing `finish_reason`, `finish_reason` without `[DONE]`, `tool_calls` without a call → `ResponseFormatError`; neither → `BackendError` ("stream ended before completion") |
| Responses | `status == "completed"`, streaming with a matching `response.completed` event; every function-call item that reports a status reports `completed` | `status == "incomplete"` (truncation or another reason) | `failed`/`cancelled` → `BackendError`; missing or non-terminal status, event/status mismatch, a completed response with an unfinished call item → `ResponseFormatError`; no terminal event → `BackendError` |

Assembly. Chat Completions assembles calls for choice 0 by call `index`, in index order; any other choice, or more than one, is `ResponseFormatError`; usage-only chunks (`choices: []`) are valid. A fragment without a valid index, conflicting `id` or `name` fragments, non-string argument fragments, a call without an ID or name, and duplicate IDs in one turn are `ResponseFormatError`. Responses tracks function-call items by `output_index` and item `id` (distinct from `call_id`) and reconciles the streamed `added`/`done` items and argument deltas with the terminal output; any disagreement is `ResponseFormatError`. When the terminal output is empty, the `output_item.done` items form the output, and a call item without one means the stream ended mid-call (`ResponseFormatError`). A provider's structurally complete call with malformed argument JSON is returned for the caller to validate. A stream that ends mid-call never yields a call.

Text emitted alongside calls belongs to the same turn; callbacks may display it and reasoning as progress. Tool-call fragments pass the admission point of §6.10, so cancellation ends the call with `Cancelled` and exposes no calls; the caller re-checks Stop before dispatch and before each later request. Multiple complete calls are returned in order; dispatch order and budgets are the caller's.

### 21.6 Backends

Support is never inferred from discovery hints (`ModelInfo.supports_tools`, LM Studio's `trained_for_tool_use`) or from an HTTP 200; VT (§17) is the evidence, per recorded model, route, server version or provider pin, stream mode and reasoning setting. Known unsupported routes fail before sending; modelSpell never changes route, model, reasoning or stream mode to recover a tool call.

| Backend | Route | Notes |
|---|---|---|
| OpenRouter | Chat Completions | pin and `require_parameters` (§21.4); reasoning replay (§21.3). A provider refusing the required parameters is an explicit error. |
| LM Studio | `/v1/responses` with `store: false` and stateless replay | `reasoning="off"` (the native route) raises `UnsupportedSetting` for tool turns. If stateless Responses fails in VT, a separately verified Chat Completions design is needed before claiming LM Studio support. |
| llama-server (`openai_compat`) | Chat Completions | depends on server build, model and tool-capable chat template; reasoning is not replayed in 0.4.0. |

### 21.7 Not in 0.4.0

A public forced-tool selector, parallel execution control, provider-hosted tools, server-managed conversation (`previous_response_id`), structured answer generation (AgentWiz MS-21), and execution, authorisation or schema validation of calls (all the caller's).

---

## 22. Decisions of package 0.4.0 (added in v9)

From the *modelSpell 0.4.0 proposal*, version 4 (11 November 2026). IDs are prefixed `M40-`.

| ID | Decision | Section |
|---|---|---|
| M40-1 | Tool calling is a separate entry point, `complete_with_tools()` returning `ToolTurn`, with preflight `check_tool_request()`. `Message`, `Result` and `complete()` keep their 0.3.0 contracts; `complete()` refuses tool entries. | §21.1 |
| M40-2 | The tool API takes named settings only (no `extra`). | §21.1 |
| M40-3 | `ToolTurn` is parser-built, read-only and sealed; `tool_calls` derives from the immutable `replay` snapshot; diagnostic turns have no calls and cannot be replayed; copies keep eligibility; pickling is unsupported. | §21.2, §21.3 |
| M40-4 | Schemas are deep-snapshotted; ints and `Decimal` are encoded exactly by modelSpell's JSON writer on tool requests. | §21.2, §21.3 |
| M40-5 | Replay requires the same route identity, compared as typed JSON; key rotation is allowed. | §21.4 |
| M40-6 | OpenRouter tool requests require a single-slug pin with fallbacks off; `require_parameters: true` is added on a copy and `false` refused. | §21.4 |
| M40-7 | Calls are released only on a clean finish (§21.5 table); contradictions and missing terminal information are `ResponseFormatError`; other explicit non-clean finishes are diagnostic turns. | §21.5 |
| M40-8 | LM Studio tool turns use stateless Responses with `store: false`; `reasoning="off"` is refused for tool turns. llama-server reasoning is not replayed; OpenRouter replays `reasoning_details`, else `reasoning`. | §21.3, §21.6 |
| M40-9 | Opt-in HTTP 429 recovery on both entry points: 0–3 retries, nominal 1/2/4 s or a longer valid `Retry-After`, a cumulative `max_retry_wait`, the full timeout per attempt, an interruptible wait, `RetryEvent` before each wait. Only transport 429s are retried. Default behaviour is unchanged. | §6.11 |
| M40-10 | The body is prepared once and every attempt sends the same bytes. | §6.11 |
| M40-11 | Live tool evidence (VT) records acceptance and model outcome separately; live failure injection is impossible by design (sealed turns), so it is offline. | §17, §12.11 |
