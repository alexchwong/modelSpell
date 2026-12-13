# Test fixtures

Two classes (spec §12.2): **captured** (raw bodies from a real server) and **synthetic** (hand-written, `synthetic` in the file name). Both are permanent.

## Status at implementation (20 Oct 2026)

No backend was reachable from the implementation environment (no LM Studio instance, no `OPENROUTER_API_KEY`, and openrouter.ai blocked by the sandbox network allowlist), so **every fixture below is synthetic**, including the success paths. Shapes follow the backends' documented formats; the native-route fixtures are seeded from NEL's `workflows/proforma_v1/tests/test_lmstudio_reasoning_none.py` (commit `7075a47`) and adapted to `store: false` (no `response_id`). Replacing success-path fixtures with captures is optional, not a defect (§12.2).

The S2 pairs (`<stem>.json` + `<stem>.sse`) were generated from one canonical response each, so both encode the same text, reasoning, usage and finish state.

## Capture procedure

Streaming (drop `-N` and write `<case>.json` for non-streaming; for LM Studio use the local URL and omit the auth header):

```sh
curl -sS -N https://openrouter.ai/api/v1/chat/completions \
  -H "Authorization: Bearer $OPENROUTER_API_KEY" -H "Content-Type: application/json" \
  -d @request.json > tests/fixtures/chat/<case>.sse
grep -cF "$OPENROUTER_API_KEY" tests/fixtures/chat/<case>.sse   # must print 0
```

Check every captured file for the key before committing it. Add a row below with backend, version and date.

## ChatGPT plan (0.4.2, 11 Dec 2026)

All ChatGPT plan data is synthetic and generated at test time by `tests/chatgpt_fake.py`: RSA signing
keys, ID tokens, invented subjects (`user-1`, `user-a`), emails (`person@example.test`), client IDs
(`oaiapp_synthetic…`), model slugs (`gpt-test`) and scripted SSE events shaped after OpenAI's
documentation for the Sign in with ChatGPT open-source flow (retrieved 9–11 Dec 2026). Nothing was
captured from a live account; no file under `fixtures/` was added. Live acceptance L01–L06 has not
run against a qualifying candidate. The owner reported a partial WSL2 attempt on 0.4.2 that reached
browser consent, then failed with `identity_invalid` in session mode. The CLI and UI also encountered
secure-storage blockers. Catalog, inference and secure persistence were unobserved. Record Linux and
WSL2 qualification separately when the owner authorizes those runs.

The v3.1 cases generate tokens with specified issued-at or not-before leads and a separately
controlled synthetic service Date. The installed-wheel sign-in and consuming rotation cases use
a real +8-second issued-at lead and measure the five-second recovery with the monotonic clock.
Controlled UTC steps and refusal cases run without modifying the host clock. Chromium intercepts
external navigation and delivers the synthetic callback to the real local listener.

## Coverage

| File | Class | Case | Why synthetic |
|---|---|---|---|
| chat/or_text_synthetic.{json,sse} | synthetic | OpenRouter text; S2 pair; `:` comment; final usage chunk (S5) | no OpenRouter key |
| chat/or_reasoning_synthetic.{json,sse} | synthetic | text + `reasoning_details` (text + encrypted) mirrored in `reasoning`; S2 pair | no OpenRouter key |
| chat/or_reasoning_field_synthetic.sse | synthetic | text + `reasoning` field only | no OpenRouter key |
| chat/or_length_usage_synthetic.json | synthetic | `finish_reason=length`; cost, `cost_details`, cached + cache-write + reasoning tokens | no OpenRouter key |
| chat/or_midstream_error_synthetic.sse | synthetic | mid-stream error chunk | not producible on demand |
| chat/or_error_only_synthetic.sse | synthetic | error-only stream | not producible on demand |
| chat/or_malformed_synthetic.sse | synthetic | malformed `data:` event | not producible on demand |
| chat/or_no_completion_synthetic.sse | synthetic | disconnect before `finish_reason`/`[DONE]` | not producible on demand |
| chat/compat_text_synthetic.{json,sse} | synthetic | openai_compat text, no usage; S2 pair | no openai_compat server |
| chat/compat_reasoning_content_synthetic.json | synthetic | `reasoning_content`; `usage.cost` ignored | no openai_compat server |
| responses/resp_text_synthetic.{json,sse} | synthetic | text; S2 pair | no LM Studio |
| responses/resp_reasoning_synthetic.{json,sse} | synthetic | reasoning deltas; `output_tokens_details.reasoning_tokens`; S2 pair | no LM Studio |
| responses/resp_incomplete_synthetic.json | synthetic | `incomplete` / `max_output_tokens` | no LM Studio |
| responses/resp_failed_synthetic.{json,sse} | synthetic | `failed` | not producible on demand |
| responses/resp_final_only_synthetic.sse | synthetic | completion event only, no deltas (S9) | not producible on demand |
| responses/resp_no_completion_synthetic.sse | synthetic | disconnect before `response.completed` | not producible on demand |
| native/native_text_synthetic.{json,sse} | synthetic | text, no `response_id`; progress events interleaved; S2 pair | no LM Studio |
| native/native_reasoning_synthetic.{json,sse} | synthetic | text + reasoning; S2 pair | no LM Studio |
| native/native_error_synthetic.sse | synthetic | `error` event followed by `chat.end` | not producible on demand |
| native/native_no_stats_synthetic.json | synthetic | no `stats` | not producible on demand |
| native/native_cap_synthetic.{json,sse} | synthetic | output exactly at the cap (1500); S2 pair | not producible on demand |
| native/native_no_end_synthetic.sse | synthetic | disconnect before `chat.end` | not producible on demand |
| discovery/openrouter_models_synthetic.json | synthetic | `/models` (trimmed; duplicate id; entry without id) | openrouter.ai unreachable from the build environment |
| discovery/openrouter_endpoints_synthetic.json | synthetic | `/endpoints`: `tag` with `/`, mixed-case `tag`, no `tag`, no name | no OpenRouter key |
| discovery/lmstudio_models_synthetic.json | synthetic | loaded LLM, unloaded LLM, embedding | no LM Studio |
| discovery/compat_models_synthetic.json | synthetic | generic `/models` (`id`/`slug`/string rows, duplicate) | no openai_compat server |
| chat/or_tool_call_synthetic.{json,sse} | synthetic | 0.4.0 tool turn: two calls fragmented by index, interleaved text, streamed `reasoning_details` fragments (same index), usage-only chunk, cost; T5 pair | no OpenRouter key in the build environment |
| chat/compat_tool_call_synthetic.{json,sse} | synthetic | 0.4.0 llama-server-style tool turn: `content: null`, `reasoning_content`, one call; T5 pair | no llama-server in the build environment |
| responses/resp_tool_call_synthetic.{json,sse} | synthetic | 0.4.0 Responses tool turn: reasoning item with `encrypted_content`, message, `function_call` (`id` ≠ `call_id`); full event sequence with argument deltas; T5 pair | no LM Studio in the build environment |
| tls/localhost.{crt,key} | test certificate | self-signed, CN and SAN `localhost`, `127.0.0.1`, 100-year validity; HTTPS cancellation tests (C1, spec v8 §12.10); not a response fixture | — |

## Verification V1 (§17)

**Not run** — no `OPENROUTER_API_KEY` available at implementation time. Run `pytest -m live -s tests/test_live.py::test_live_v1_discovery_to_routing_round_trip` and record the printed entries, chosen slug, and outcome here.

## Verification V2 (spec v7 §17)

V2 records whether a backend **accepts** each setting, never whether it applies it (spec v7 §17, M21-3).

Run with `python -m pytest -m live -s -k v2` (variables in `DEVEL.md`). Paste each printed `V2 {...}` line, then classify every `refused` record as a route limitation, a model or provider limitation, or an unrelated failure, and record what (if anything) changed.

| Backend | Version | Route | Model / provider | Status |
|---|---|---|---|---|
| OpenRouter | n/a (hosted) | chat_completions | qwen/qwen3-coder-next, pinned `parasail/bf16` (first listed), no fallbacks, no `require_parameters` | **run 27 Oct 2026** |
| LM Studio | 0.4.21 (Build 2) | lmstudio_native | qwen3.8-27b | **run 28 Oct 2026** |
| LM Studio | 0.4.21 (Build 2) | responses | qwen3.8-27b | **run 28 Oct 2026** |
| LM Studio | not captured | responses (0.2.1) | qwen3-coder-next, qwen3.8-27b | **run 29 Oct 2026** |
| LM Studio | not captured | lmstudio_native (0.2.1, `reasoning="off"` with `ModelInfo`) | qwen3-coder-next, qwen3.8-27b | **run 29 Oct 2026** |
| llama-server (`openai_compat`) | b9910-f5525f7e7 | chat_completions | qwen3-coder-next | **run 28 Oct 2026** |

OpenRouter, 27 Oct 2026: all 10 supported settings `accepted` (served by Parasail), effect unverified.
Range probes through `extra`: boundary values accepted (temperature 2, repetition_penalty 2,
presence_penalty and frequency_penalty -2 and 2); values just outside refused with HTTP 400 by
OpenRouter itself (`provider_name: null`), naming the parameter and limit. Classification: expected
refusals of out-of-range values, not route limitations. No change to the support or range tables.
An earlier run the same day (qwen/qwen3.8-27b, `darkbloom/fp4`) was unrelated throughout: HTTP 404,
every provider removed by the account's zero-data-retention guardrails. It verifies nothing.

LM Studio native (reasoning "off"), 28 Oct 2026: all 6 supported settings `accepted`, effect
unverified. Range probe through `extra`: temperature 1 accepted; 1.01 refused with HTTP 400 by
LM Studio's request validation (`param: temperature`, `code: too_big`). Classification: expected
refusal of an out-of-range value. No table change.

LM Studio Responses (reasoning "low"), 28 Oct 2026: `max_tokens` and `temperature` `accepted`.
The 8 settings modelSpell does not send on this route were all `accepted` when forced through
`extra`; whether LM Studio applies or silently drops them is not established. No table change
(spec v6 §6.8.2: acceptance alone is not evidence). Package 0.2.1 adds `top_p` to this route on
documentation (spec v7 §7.2, M21-2), not on this acceptance; see the 0.2.1 run below.

llama-server, 28 Oct 2026: all 9 supported settings `accepted`, effect unverified. Probes through
`extra`: `repetition_penalty` and `repeat_penalty` both `accepted`. Source check at f5525f7
(tools/server/server-schema.cpp): every name modelSpell sends is a schema field (`max_tokens` is an
alias of `n_predict`); `repeat_penalty` is a field with no aliases; fields outside the schema are
ignored without error. So `repetition_penalty` is accepted and silently ignored. Classification: no
route limitation; M2-3's exclusion of `repetition_penalty` on `openai_compat` confirmed. No table
change. This verifies llama-server only, not other `openai_compat` servers.

### 0.2.1 live checks (29 Oct 2026)

Run on 29 Oct 2026 against LM Studio on the owner's machine (LM Studio version not captured: V2
records `version: null`) with `qwen3-coder-next` (unsloth, Q4_K_M, gguf; no reasoning configuration)
and `qwen3.8-27b` (reasoning configuration). These are acceptance and transport checks only (M21-3).

**`top_p` on the Responses route (M21-1), from the 0.2.1 working copy at `9232d7d`.** The record
`setting: "top_p", via: "argument"` is `accepted` for both models, so the release condition is met. The
seven unsent settings were again `accepted` through `extra`, which shows nothing (M21-4). The
`af5a0d1` change leaves Responses request bodies unchanged for a string model (R17d, offline).

`qwen3-coder-next`, `python -m pytest -m live -s -k v2_lmstudio_responses`:

```
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3-coder-next", "provider": null, "setting": "max_tokens", "value": 64, "via": "argument", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3-coder-next", "provider": null, "setting": "temperature", "value": 0.7, "via": "argument", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3-coder-next", "provider": null, "setting": "top_p", "value": 0.9, "via": "argument", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3-coder-next", "provider": null, "setting": "frequency_penalty", "value": 0.5, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3-coder-next", "provider": null, "setting": "min_p", "value": 0.05, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3-coder-next", "provider": null, "setting": "presence_penalty", "value": 0.5, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3-coder-next", "provider": null, "setting": "repetition_penalty", "value": 1.1, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3-coder-next", "provider": null, "setting": "seed", "value": 42, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3-coder-next", "provider": null, "setting": "stop", "value": ["\n\n\n\n"], "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3-coder-next", "provider": null, "setting": "top_k", "value": 20, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
```

`qwen3.8-27b`, `python -m pytest -m live -s -k lmstudio` (9 passed), both routes:

```
V2 {"backend": "lmstudio", "version": null, "route": "lmstudio_native", "model": "qwen3.8-27b", "provider": null, "setting": "max_tokens", "value": 64, "via": "argument", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "lmstudio_native", "model": "qwen3.8-27b", "provider": null, "setting": "min_p", "value": 0.05, "via": "argument", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "lmstudio_native", "model": "qwen3.8-27b", "provider": null, "setting": "repetition_penalty", "value": 1.1, "via": "argument", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "lmstudio_native", "model": "qwen3.8-27b", "provider": null, "setting": "temperature", "value": 0.7, "via": "argument", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "lmstudio_native", "model": "qwen3.8-27b", "provider": null, "setting": "top_k", "value": 20, "via": "argument", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "lmstudio_native", "model": "qwen3.8-27b", "provider": null, "setting": "top_p", "value": 0.9, "via": "argument", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "lmstudio_native", "model": "qwen3.8-27b", "provider": null, "setting": "temperature", "value": 1, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "lmstudio_native", "model": "qwen3.8-27b", "provider": null, "setting": "temperature", "value": 1.01, "via": "extra", "outcome": "refused", "status": 400, "error": "BackendError", "detail": "provider returned HTTP 400 for 'qwen3.8-27b' at http://localhost:1234/api/v1/chat: {\n  \"error\": {\n    \"message\": \"Number must be less than or equal to 1\",\n    \"type\": \"invalid_request\",\n    \"code\": \"too_big\",\n    \"param\": \"temperature\"\n  }\n}"}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3.8-27b", "provider": null, "setting": "max_tokens", "value": 64, "via": "argument", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3.8-27b", "provider": null, "setting": "temperature", "value": 0.7, "via": "argument", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3.8-27b", "provider": null, "setting": "top_p", "value": 0.9, "via": "argument", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3.8-27b", "provider": null, "setting": "frequency_penalty", "value": 0.5, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3.8-27b", "provider": null, "setting": "min_p", "value": 0.05, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3.8-27b", "provider": null, "setting": "presence_penalty", "value": 0.5, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3.8-27b", "provider": null, "setting": "repetition_penalty", "value": 1.1, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3.8-27b", "provider": null, "setting": "seed", "value": 42, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3.8-27b", "provider": null, "setting": "stop", "value": ["\n\n\n\n"], "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
V2 {"backend": "lmstudio", "version": null, "route": "responses", "model": "qwen3.8-27b", "provider": null, "setting": "top_k", "value": 20, "via": "extra", "outcome": "accepted", "effect": "effect_unverified", "status": 200, "served_by": null}
```

Classification: `temperature` 1.01 on the native route refused by LM Studio's validation (`too_big`),
an expected out-of-range refusal. No table change.

**`reasoning="off"` with a `ModelInfo` (M21-7, M21-8), from `af5a0d1`.** `python -m pytest -m live -s
-k "test_live_lmstudio and off"` (one streamed and one non-streamed native call with the model's
`ModelInfo`): **2 passed** for `qwen3-coder-next`, which LM Studio refused before the change, and
**2 passed** for `qwen3.8-27b`.

**Model limitation, 29 Oct 2026, before `af5a0d1`.** LM Studio refused every native-route request
for `qwen3-coder-next` (HTTP 400, `param: reasoning`, "does not expose reasoning configuration"),
while `qwen3.8-27b` passed. Classified as a model limitation (spec v7 §17). Resolved in 0.2.1 by M21-8
for callers that pass the model's `ModelInfo`; with a string model, LM Studio still refuses it.

### History

**Attempted, not verified (27 Oct 2026).** An OpenRouter run with `qwen/qwen3.8-27b` pinned to
`darkbloom/fp4` returned HTTP 404 for all 22 requests. Account guardrails (zero data retention)
removed every provider. All records are `unrelated`, and the run verifies nothing. OpenRouter
therefore stays **not verified**. The skipped rows below retain the original implementation
environment's status; this unsuccessful attempt does not replace them with verification.

**Not run** (27 Oct 2026, package 0.2.0) — no LM Studio instance, no `OPENROUTER_API_KEY` and no llama-server were available in the implementation environment. Every backend is therefore **skipped**, every row of the support and range tables (spec v6 §6.7, §6.8.2) ships as documented, and the README marks them unverified. Nothing here may be described as verification until the checks below are run.

## Usage while streaming (V3, spec v8 §17)

**Recorded 2 November 2026** (00:32 UTC) from the usage rows of the owner's Full run on OpenRouter below: model `qwen/qwen3.8-27b`, no provider pin (served by `PrimeIntellect`), modelSpell 0.3.0, Python 3.13.13, Linux.

- `stream_usage`: **pass**. The streamed request carried no `stream_options`, and usage arrived unasked: 62 input, 16 output (13 reasoning) tokens, cost $0.000004.
- `nonstream_usage`: **pass**. 62 input, 16 output (15 reasoning) tokens, cost $0.000004.

**V3 row applied:** the first, "streamed and non-streamed calls report usage unasked". As OpenRouter documents, so M30-8 stands: no request change, and Appendix B of the 0.3.0 technical specification is not applied.

| Backend | Route | Status |
|---|---|---|
| OpenRouter | chat_completions | **verified live** 2 Nov 2026 (`qwen/qwen3.8-27b`, served by `PrimeIntellect`); usage reported unasked, streamed and non-streamed |
| LM Studio | responses, lmstudio_native | blocked — backend unavailable until AgentWiz 0.2.0 (plan D72); verified offline only (S14, C1i) |
| llama-server | chat_completions (`openai_compat`) | blocked — backend unavailable until AgentWiz 0.2.0 (plan D72) |

## Owner checks (0.3.0)

The battery is `ui/owner_checks.py` (spec v8 §18.4). Paste the copied record (Markdown table, `OC-CONFIG` and `OC` lines, verdict) here, one subsection per backend and run. A stage may be described as verified live in the README only if its check passed in the recorded run; inconclusive and blocked rows are acceptable and do not block the release.

| Backend | Route | Preset | Verdict | Record |
|---|---|---|---|---|
| OpenRouter | default (chat_completions) | Full | **pass** (8 of 8), 2 Nov 2026 | below |
| LM Studio | default (responses) | Full | blocked — backend unavailable until AgentWiz 0.2.0 (plan D72) | — |
| LM Studio | native (lmstudio_native) | Full | blocked — backend unavailable until AgentWiz 0.2.0 (plan D72) | — |
| llama-server | default (`openai_compat`) | Full | blocked — backend unavailable until AgentWiz 0.2.0 (plan D72) | — |

### OpenRouter, Full, 2 November 2026

Run from the developer UI (Phase H2), with model `qwen/qwen3.8-27b` and no provider pin. Every request was served by `PrimeIntellect`. The run used the default timings (first-token trigger 1.5 s, non-streaming trigger 2.0 s, bound 1.0 s, watchdog 90 s).

| check | state | elapsed (s) | cancel→end (s) | sent | usage in/out | finish | cost | note |
|---|---|---|---|---|---|---|---|---|
| stream_usage | pass | 1.37 |  | True | 62/16 | length | 0.000004 |  |
| nonstream_usage | pass | 1.13 |  | True | 62/16 | length | 0.000004 |  |
| cancel_pre_send | pass | 0.00 | 0.001 | False |  | cancelled |  |  |
| cancel_first_token | pass | 1.50 | 0.002 | True |  | cancelled |  |  |
| cancel_mid_stream | pass | 1.25 | 0.001 | True |  | cancelled |  |  |
| cancel_non_stream | pass | 2.00 | 0.001 | True |  | cancelled |  |  |
| cancel_late | pass | 1.87 |  | True | 62/16 | length | 0.000004 |  |
| cancel_reused | pass | 0.00 | 0.001 | False |  | cancelled |  |  |

Verdict: pass · 8 of 8 passed · reported cost subtotal (incomplete) $0.000011 · unknown cost: 3

```
OC-CONFIG {"utc": "2026-11-02T00:32:27Z", "modelspell": "0.3.0", "python": "3.13.13", "platform": "linux", "kind": "openrouter", "route": "default", "transport": "chat_completions", "base_url": "https://openrouter.ai/api/v1", "model": "qwen/qwen3.8-27b", "model_arg": "id", "provider_pin": null, "preset": "Full", "timing": {"first_token_after": 1.5, "non_stream_after": 2.0, "bound": 1.0, "watchdog": 90.0, "cleanup": 5.0}, "timeout": 60.0, "padded_chars": 82847}
OC {"check": "stream_usage", "state": "pass", "note": "", "elapsed_s": 1.368, "cancel_to_end_s": null, "sent": true, "callbacks_before_cancel": 16, "callbacks_after_cancel": 0, "input_tokens": 62, "output_tokens": 16, "reasoning_tokens": 13, "finish_reason": "length", "transport": "chat_completions", "cost": 3.768e-06, "served_by": "PrimeIntellect", "error": null, "status": null}
OC {"check": "nonstream_usage", "state": "pass", "note": "", "elapsed_s": 1.131, "cancel_to_end_s": null, "sent": true, "callbacks_before_cancel": 0, "callbacks_after_cancel": 0, "input_tokens": 62, "output_tokens": 16, "reasoning_tokens": 15, "finish_reason": "length", "transport": "chat_completions", "cost": 3.768e-06, "served_by": "PrimeIntellect", "error": null, "status": null}
OC {"check": "cancel_pre_send", "state": "pass", "note": "", "elapsed_s": 0.001, "cancel_to_end_s": 0.001, "sent": false, "callbacks_before_cancel": 0, "callbacks_after_cancel": 0, "input_tokens": null, "output_tokens": null, "reasoning_tokens": null, "finish_reason": "cancelled", "transport": "chat_completions", "cost": null, "served_by": null, "error": "Cancelled", "status": null}
OC {"check": "cancel_first_token", "state": "pass", "note": "", "elapsed_s": 1.503, "cancel_to_end_s": 0.002, "sent": true, "callbacks_before_cancel": 0, "callbacks_after_cancel": 0, "input_tokens": null, "output_tokens": null, "reasoning_tokens": null, "finish_reason": "cancelled", "transport": "chat_completions", "cost": null, "served_by": null, "error": "Cancelled", "status": null}
OC {"check": "cancel_mid_stream", "state": "pass", "note": "", "elapsed_s": 1.254, "cancel_to_end_s": 0.001, "sent": true, "callbacks_before_cancel": 7, "callbacks_after_cancel": 0, "input_tokens": null, "output_tokens": null, "reasoning_tokens": null, "finish_reason": "cancelled", "transport": "chat_completions", "cost": null, "served_by": null, "error": "Cancelled", "status": null}
OC {"check": "cancel_non_stream", "state": "pass", "note": "", "elapsed_s": 2.002, "cancel_to_end_s": 0.001, "sent": true, "callbacks_before_cancel": 0, "callbacks_after_cancel": 0, "input_tokens": null, "output_tokens": null, "reasoning_tokens": null, "finish_reason": "cancelled", "transport": "chat_completions", "cost": null, "served_by": null, "error": "Cancelled", "status": null}
OC {"check": "cancel_late", "state": "pass", "note": "", "elapsed_s": 1.871, "cancel_to_end_s": null, "sent": true, "callbacks_before_cancel": 16, "callbacks_after_cancel": 0, "input_tokens": 62, "output_tokens": 16, "reasoning_tokens": 17, "finish_reason": "length", "transport": "chat_completions", "cost": 3.768e-06, "served_by": "PrimeIntellect", "error": null, "status": null}
OC {"check": "cancel_reused", "state": "pass", "note": "", "elapsed_s": 0.001, "cancel_to_end_s": 0.001, "sent": false, "callbacks_before_cancel": 0, "callbacks_after_cancel": 0, "input_tokens": null, "output_tokens": null, "reasoning_tokens": null, "finish_reason": "cancelled", "transport": "chat_completions", "cost": null, "served_by": null, "error": "Cancelled", "status": null}
```

**Reading the record.**

- **Every stage the battery covers passed, so each may be described in the README as verified live on OpenRouter** (spec v8 §18.4). These are: before sending, with a fresh and a reused handle (`sent=False`, no request); before the first token on the padded prompt of about 83,000 characters (no callback, `sent=True`); mid-stream (seven fragments delivered, none after `cancel()`); during a non-streamed body; and a late `cancel()` that leaves the `Result` unchanged.
- **cancel() to end** took 1–2 ms on every in-flight check, against the 1.0 s bound.
- **Cost.** The reported subtotal of $0.000011 covers the three requests that returned a `Result`. The three in-flight cancellations were sent and report no cost, so the subtotal is incomplete (unknown cost: 3). The padded first-token request, in particular, may have been billed for its prompt.
- **Token cap and reasoning counts.** The usage rows ended with `finish_reason: length`: the 16-token cap was reached while the model was reasoning. The check verifies that usage is reported, not what the answer says. The provider also reported more reasoning tokens than output tokens in `cancel_late` (17 against 16). That is the provider's own count, passed through unchanged.
- **Scope.** This covers one model and one provider on OpenRouter. LM Studio (both routes) and llama-server remain verified offline only until AgentWiz 0.2.0.

## Probe observations (informal)

Observations of model output are information only. Model output is not reproducible, so nothing in
the support tables, a release or the README is decided from them (spec v7 §17, M21-3).

**28 Oct 2026**, uncommitted script, LM Studio Responses route, reasoning "low", `qwen3.8-27b`,
non-streaming, token cap 1500. The LM Studio version, engine, quantisation and presets were not
recorded. Fields under test went through `extra`.

- A made-up field (`zz_not_a_field`) was accepted.
- `top_p=0.01`: three identical answers; the baseline gave three different answers.
- `top_k=1`, `min_p=0.99` and `seed=42`: three different answers each.
- `stop=["17"]`: counting continued to 30.
- The penalty probes had a blank baseline at temperature 0, so nothing could be compared.

Full answers are in Appendix A of the *modelSpell 0.2.1 technical specification* (v6). Later output
of `tests/probe_lmstudio.py` may be kept under `tests/fixtures/evidence/` with the date, LM Studio
version, engine and model; it is informal and nothing cites it.

## Tool round trips (VT, spec v9 §17) — 0.4.0

Run `python -m pytest -m live -s -k vt` with the live variables. Paste every `VT {...}` line here with
the date, the backend version or provider pin, and the classification. A configuration is admitted for
AgentWiz adaptive runs only when its VT run passed (a real call, a result-aware continuation and the
narrowed final-answer request accepted, in both stream modes). Request acceptance and the model's
behaviour are separate fields; a model that answered without calling verifies nothing.

| Backend | Route | Reasoning | Stream modes | Status |
|---|---|---|---|---|
| LM Studio | responses (`store: false`, stateless replay) | default, `high` | both | blocked — no LM Studio in the 0.4.0 build environment (11 Nov 2026) |
| OpenRouter | chat_completions, pinned, `require_parameters: true` | default | both | blocked — no OpenRouter key in the 0.4.0 build environment (11 Nov 2026) |
| llama-server | chat_completions (`openai_compat`) | server/template default | both | blocked — no llama-server in the 0.4.0 build environment (11 Nov 2026) |

Offline coverage: T1–T11 (`tests/test_tools.py`), L1–L13 (`tests/test_retry.py`), the VT harness
against the fake (`tests/test_live_helpers.py`), and the installed-wheel tool smoke. None of these is
live verification.


### OpenRouter provider refactor v6

Optional specialized live diagnostics use `.venv/bin/python scripts/verify_provider_refactor.py`.
It retains the exact tested wheel, report and independent triage records by run ID.
The owner confirmed live tests completed on November 15, 2026. This confirmation does not
backfill historical captures or a harness report. AgentWiz retesting is not a release
requirement. The older captures above remain historical observations.
