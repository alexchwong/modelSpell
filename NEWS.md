# NEWS

## 0.4.2

- ChatGPT reauthorization can recover file or secure storage after an interrupted sign-in leaves an uncommitted credential.

- ChatGPT reauthorization detects removed credentials, and retrying an unlocked vault restores the saved connection.

- Fresh ChatGPT logins default to file storage. Secure mode requires Linux Secret Service and refuses malformed credentials before renewal.

- ChatGPT file storage remembers login without Secret Service. The developer UI restores the saved account and model.

- Added optional ChatGPT subscription access, account-scoped credentials, in-page storage selection, and bounded rechecks for premature identity tokens.

## 0.4.1

- `complete()` adds optional `idle_timeout` for streams stalled on keep-alives; `check_completion()` validates it offline.

## 0.4.0

- Added `choose_provider()` for OpenRouter-managed routing, manual pins, and automatic Cheapest, Balanced or Fastest selection.
- Added offline `check_completion()` for ordinary targets, generation settings, provider policies and transport options.
- Timeouts require (0, 1,000,000] seconds. Retry waits allow zero with the same upper bound.
- Ordinary OpenRouter policies now reject non-string keys and unsupported numeric subclasses.
- Ordinary OpenRouter policies accept nested mappings and tuples, converting finite decimals to floats.
- Integer generation settings that exceed Python's active JSON digit limit raise `ConfigError` before sending.
- New `complete_with_tools()`: offer functions, receive complete calls, return results under the original call IDs.
- New `ToolDefinition`, `ToolCall`, `ToolTurn` and `ToolOutput`; `ToolTurn.replay` shows exactly what continuation sends.
- Tool calls are returned only on clean completion. Truncated and unfinished turns cannot be replayed.
- New `check_tool_request()` checks route, settings, tools, provider pin and retry limits without a network call.
- OpenRouter tool requests need a single-provider pin with fallbacks off; `require_parameters` is sent as true.
- LM Studio tool turns use `/v1/responses` with `store: false`; `reasoning="off"` is refused for them.
- `complete()` and `complete_with_tools()` accept `rate_limit_retries`, `max_retry_wait` and `on_retry` to retry HTTP 429.
- Retries are off by default; each attempt resends identical bytes with the full timeout; Stop interrupts the wait.
- New `RetryEvent(attempt, next_attempt, delay, status)`, passed to `on_retry` before each wait.
- `complete()` refuses `ToolTurn` and `ToolOutput` entries with a `ConfigError` naming `complete_with_tools()`.

## 0.3.0
- `complete()` accepts `cancel=CancelHandle()`; `cancel()` from any thread ends the call at any stage, including before the first token.
- `Cancelled` gains `sent`: `False` means no part of the request was written before cancellation took effect.
- Cancellation refuses new streamed fragments; an admitted callback may still run; a `cancel()` after the terminal event keeps the `Result`.

## 0.2.1
- `complete()` accepts a `ModelInfo` from `list_models()`; then `reasoning="off"` works on LM Studio models without reasoning configuration.
- `top_p` is now sent on LM Studio's Responses route (reasoning default, low, medium, high), as OpenAI's Responses reference defines.
- Refusals on that route suggest `reasoning="off"` only where it helps, and mark `extra` as effect-unverified.

## 0.2.0
- `complete()` adds `top_p`, `top_k`, `min_p`, `repetition_penalty`, `presence_penalty`, `frequency_penalty`, `seed` and `stop`.
- Each setting is sent under the route's field name; LM Studio native sends `repeat_penalty`.
- Settings a route does not support raise `UnsupportedSetting` before sending; nothing is dropped silently.
- New `supported_settings(kind, reasoning)` lists the generation arguments modelSpell sends on a route.
- New `check_settings(kind, ...)` runs `complete()`'s setting checks without a key or network call.
- Setting values are checked before sending, including documented per-route ranges for `temperature`.
- Infinite or NaN numeric settings now raise `ConfigError` instead of sending invalid JSON.
- `temperature` above 1 on LM Studio's native route, or above 2 on OpenRouter, now raises.

## 0.1.0
- First release: one `complete()` call for LM Studio, OpenRouter and OpenAI-compatible servers.
- Returns answer, reasoning, normalised token usage and OpenRouter cost in one `Result`.
- Optional streaming through `on_text` / `on_reasoning` callbacks, with cancellation by raising `Cancelled`.
- LM Studio `reasoning="off"` uses the native chat API, flattens history and sends `store: false`.
- Model discovery on all servers; per-model provider discovery on OpenRouter for provider pinning.
- API keys stay in memory, are redacted from every package error, and never follow redirects.
- No runtime dependencies; Python 3.10 or later.
- Released as a wheel on GitHub releases; pin it by URL and sha256.
