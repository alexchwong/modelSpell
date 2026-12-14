# Developer guide

This file is for repository maintenance. See [installation and UI startup](README.md) and the [Python API reference](docs/api.md); the
behavioural contract is `docs/modelspell_v1_spec_v9.md`, with the 0.4.2 ChatGPT plan route specified by
`docs/modelspell_0.4.2_chatgpt_plan_spec_v1.1.md` (which supersedes v9 only where it says so), with time recovery and storage selection specified by the [approved v3.1 amendment](https://github.com/alexchwong/modelSpell/blob/dd2f91ef50497b31a7916f5755a67e64f1d89986/docs/modelSpell_chatgpt_frictionless_auth_v3.1.md.txt). Agent operating rules are in
`.clinerules`. Nothing in this guide, `.clinerules`, `tests/`, `ui/`, `scripts/`, `examples/`
or `docs/` ships in the release wheel.

The [ChatGPT persistence amendment](docs/modelspell_chatgpt_login_diagnostics_amendment_v1.md#persistent-login-and-saved-connections) updates storage, selection and recovery. See the maintained amendments for current behavior.

## Quick start

From the repository root:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e '.[dev]'           # pytest and the dependency-free base routes

python -m pytest -m "not live"   # offline suite; never makes live provider calls
python -m ui                     # developer test UI in your browser
python scripts/build_release.py --smoke   # build, verify and smoke-test the release wheel
```

On Linux, use `python -m pip install -e '.[dev,chatgpt]'` to include the optional
ChatGPT plan tests. Use `python -m pip install -e '.[chatgpt]'` if you only need the
subscription helper, not pytest. The extra installs dependencies; it does not sign you in.

## Contents

- [Repository layout](#repository-layout)
- [Library invariants](#library-invariants)
- [Tests](#tests)
- [ChatGPT plan live acceptance: sign in and choose a Codex or GPT model](#chatgpt-plan-live-acceptance-042-l01l06)
- [Owner checks](#owner-checks)
- [Developer test UI](#developer-test-ui)
- [Changing behaviour](#changing-behaviour)
- [Branches and releases](#branches-and-releases)
- [NEWS entries](#news-entries)

## Repository layout

| Path | Ships in wheel | Purpose |
|---|---|---|
| `modelspell/` | yes | The library. Import name `modelspell`; distribution name `modelSpell`. |
| `modelspell/_version.py` | yes | Single source of the version (`__version__ = "X.Y.Z"`). |
| `modelspell/chatgpt.py` | yes | 0.4.2 public submodule: ChatGPT sign-in, storage, renewal, sign-out. The only module that may load the optional packages, and only inside functions. |
| `modelspell/_plan.py`, `modelspell/_routes/chatgpt_plan.py` | yes | Standard-library profile handle, plan errors and fixed destinations; the dedicated plan Responses route. |
| `pyproject.toml`, `README.md`, `LICENSE` | metadata | Packaging, wheel description, MIT license. |
| `tests/` | no | Offline suite, fixtures (including the test TLS certificate in `tests/fixtures/tls/`), golden request bodies, opt-in live suite, and the LM Studio probe diagnostic (`tests/probe_lmstudio.py`). |
| `ui/` | no | Developer test UI (`python -m ui`) and the owner-check battery (`ui/owner_checks.py`). |
| `scripts/build_release.py` | no | Builds and verifies the release wheel. |
| `scripts/smoke_installed.py` | no | Smoke test run against an installed wheel (K3, `--smoke`). |
| `scripts/smoke_installed_chatgpt.py` | no | Smoke test of the installed wheel with its `chatgpt` extra (`--smoke-extra`, 0.4.2 A02). |
| `scripts/verify_provider_refactor.py`, `scripts/provider_live.py` | no | Optional specialized OpenRouter live diagnostics and report triage; not publication prerequisites. |
| `examples/` | no | Basic LM Studio use, OpenRouter batch selection and the ChatGPT plan exercise (`chatgpt_plan.py`). |
| `examples/chatgpt_session.py` | no | Minimal downstream session sign-in through the public API. |
| `docs/` | no | [API reference](docs/api.md), [integration guide](docs/dependency_integration.md), spec v9, the 0.4.2 ChatGPT plan spec v1.1, the OpenRouter provider refactor v6, superseded specs v6–v8 and design history. |
| `.clinerules` | no | Agent operating rules; process detail lives in this guide. |
| `.gitattributes` | no | Line-ending policy (`* text=auto eol=lf`). |
| `.github/workflows/` | no | `tests.yml` (push, PR) and `release.yml` (push to `main`). |

The wheel's contents are fixed by `[tool.hatch.build.targets.wheel] packages = ["modelspell"]`.
The sdist target is restricted to the same files, so a stray `python -m build` cannot ship tests
or the UI. `build_release.py` verifies the wheel contains exactly `modelspell/**`, metadata and
`LICENSE`.

## Library invariants

Changes under `modelspell/` must keep these; tests enforce most of them.

- **Standard library only in the base.** No runtime dependencies (K5). The single exception is the
  documented optional submodule `modelspell/chatgpt.py`, which may import `jwt`, `oauthlib`,
  `keyring`, `secretstorage` and `jeepney`, only inside functions, only from the `chatgpt` extra. K5 enforces
  all three conditions; the wheel's METADATA may carry only extra-conditional requirements.
- **No side effects.** No printing, logging, file I/O, network at import, or module-level mutable
  state (§2, K2). This is why the version lives in a `.py` file rather than a text file read at
  import, and why the UI lives outside the package. Importing `modelspell.chatgpt` is equally inert;
  its state directory and Secret Service are touched only by explicitly invoked `ChatGPTAccounts`
  operations and by authorized `chatgpt_plan` dispatch, never by base imports, legacy routes or
  offline preflight.
- **One HTTP request per `complete()` or `complete_with_tools()` call by default.** On
  `chatgpt_plan`, a necessary token renewal may precede the one inference request; it never
  authorizes replaying a model request, and plan inference retries are always zero. The only
  retry is the opt-in HTTP 429 loop in `_complete._post` (spec v9 §6.11): it retries only an
  error carrying `_http.py`'s private transport-429 marker, resends the bytes encoded once, and
  waits through `_Watch.pause`. No route or streaming fallback, no redirect following; requests
  go through the per-call `_NoRedirectHandler` opener, never `urlopen` (§6.3, §9.5).
- **Tool turns are sealed.** Only the route parsers, through `ToolTurn._make`, create a
  `ToolTurn`; `tool_calls` derives from the frozen `replay`; tool bodies are encoded by
  `_json.dumps` (exact ints and `Decimal`), ordinary bodies by `json.dumps` exactly as in 0.3.0
  (the goldens). Do not add a public constructor or a pickling path (spec v9 §21.2).
- **Every completion request goes through the watched opener**, whose connections register and
  initiate each connection attempt atomically (spec v8 §9.6); discovery uses the plain one. A
  `CancelHandle` never holds its lock while caller code runs.
- **Every exception the package raises is built through `Call.error()` in `_http.py`**, which
  redacts the key before truncating. Low-level failures are raised `from None` (§9.3, E5).
- **The public API is exactly `modelspell.__all__`** (K1), plus the documented submodule
  `modelspell.chatgpt` and its `__all__` (0.4.2). Field changes to public dataclasses update the
  spec and the K1 snapshot together.
- **ChatGPT plan destinations are fixed** (`https://api.openai.com/v1`, `https://auth.openai.com`).
  Tests reach the synthetic server only through the private `modelspell._plan._resolve_url` seam
  and the private Secret Service seams in `modelspell.chatgpt`; never add a public host, JWKS,
  insecure-transport or token-getter override to simplify a test.

### Overloaded `provider` terminology

`provider` has different meanings depending on context:

- In `complete()`, `check_completion()` and `check_settings()`, `provider` is an OpenRouter routing
  mapping, such as `{"order": ["deepinfra/turbo"], "allow_fallbacks": False}`.
- `Result.provider` is the provider string reported by the response, not a routing mapping or
  necessarily the endpoint slug requested by the caller.
- `ProviderInfo.name` is a display name; `ProviderInfo.slug` is the endpoint tag used for routing.
  Do not derive a slug from the display name or assume they are interchangeable.
- The UI connection setting `provider` stores a selected endpoint slug and is converted into a
  routing mapping before calling `complete()`.
- In V2 evidence, `provider` records the requested endpoint pin, while `served_by` records
  `Result.provider` from the response.

Keep evidence metadata separate from completion arguments in helper interfaces. Flattening both
into one keyword namespace can collide on `provider`; a metadata parameter named `provider` can
also consume the routing argument instead of forwarding it. Prefer explicit metadata mappings
and internal names such as `provider_slug` for endpoint identifiers. Preserve the public API and
wire-field names; their context and types distinguish their meanings.

## Tests

```bash
python -m pytest                        # everything offline, incl. UI server and wheel install (K3)
python -m pytest tests/test_stream.py   # one area
python -m pytest -m live -s             # live checks; see below
```

Test IDs (R1, P7, S13, …) match the spec's §12 tables; keep them in test names or comments when
adding cases. Tool calling is T1–T11 (`tests/test_tools.py`, spec v9 §12.11) and HTTP 429
recovery L1–L13 (`tests/test_retry.py`, §12.12); both use the fake server's `raw` request bytes,
and retry tests observe backoff by patching `_Watch.pause`, never by sleeping. Cancellation is C1–C9 (`tests/test_cancel.py`, spec v8 §12.10), usage while
streaming S14, the owner-check battery O1–O7 (`tests/test_owner_checks.py`) and the UI's Stop and
owner-check routes U11–U16.

`tests/test_completion_config.py` covers the ordinary preflight, shared timeout and retry bounds,
policy normalization and the importable `examples/batch_selection.py`. The existing request
goldens and settings cases also exercise preflight. K3 runs `check_completion()` from the
installed wheel before OpenRouter selection.

K4's echo server uses an explicit connection backlog of 64 for its 16 concurrent clients,
so accept-loop scheduling on busy CI runners does not exhaust the small default backlog.
Worker failures report their index and request phase in the main test thread. Each request
has a 10-second timeout; workers share one 30-second join deadline. Server teardown runs
in `finally` and joins the serving thread. Both the ordinary and shared-handle echo checks
remain required; no connection-error retries are added.

Consumer integration tests for scriptSpell or AgentWiz are optional downstream live or
offline tests, not modelSpell publication prerequisites.

**ChatGPT plan tests (0.4.2, A01–A21).** `tests/test_chatgpt_preflight.py` runs on the base
install (it builds profiles from a synthetic session-mode registration) and checks the endpoint,
settings and optional-import boundary in subprocesses that block the optional packages.
`tests/test_chatgpt_auth.py` and `tests/test_chatgpt_route.py` need the `chatgpt` extra and use
`tests/chatgpt_fake.py`: one loopback server standing in for both OpenAI origins, generated RSA
signing keys, invented identities and a fake Secret Service (in memory, or a JSON file for the
cross-process rotation test, which uses separate processes). They skip visibly without the extra;
with `MODELSPELL_REQUIRE_CHATGPT_EXTRA=1` (set on the Ubuntu CI jobs) a missing extra fails
instead. Nothing in these fixtures was captured from a live account.

**Frictionless authentication v3.1.** The offline auth suite includes controlled UTC steps and a
real five-second renewal recheck with a rotating synthetic credential. `scripts/build_release.py
--smoke --smoke-extra` runs the corresponding signed-token sign-in from the installed wheel, verifies
session operations with storage clients and service probes blocked, and runs both example entry points.
Use the complete committed candidate and record its source SHA, wheel SHA-256 and resolved dependencies.
The installed smoke uses symlinked virtual environments on POSIX, including with relocatable Python.
Run the tests and wheel smoke on Linux Python 3.10 and 3.13. Repeat the auth, route and verification suites
in a separate full-extra environment with `PyJWT[crypto]==2.8.0`. The macOS matrix retains its base-only
tests and base-wheel smoke. [Acceptance criteria](https://github.com/alexchwong/modelSpell/blob/dd2f91ef50497b31a7916f5755a67e64f1d89986/docs/modelSpell_chatgpt_frictionless_auth_v3.1.md.txt#-6-acceptance-criteria-for-implementation)

**Cancellation tests** order stages with hooks, never sleeps: events the fake sets when it reaches
a stage (`server.reached`, `server.hold_event(i)`), and events set by patched standard-library
functions (`socket.getaddrinfo`, `socket.socket.connect_ex`, `http.client.HTTPConnection.send`).
The `held_connect` fixture skips (never passes) on a platform that cannot hold a TCP connect.
HTTPS cases use the self-signed certificate in `tests/fixtures/tls/`, trusted through
`SSL_CERT_FILE`. It is test-only; regenerate it in that folder with

```bash
openssl req -x509 -newkey rsa:2048 -nodes -keyout localhost.key -out localhost.crt -days 36500 \
  -subj /CN=localhost -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
```

**Live checks** (`tests/test_live.py`) run only when their variables are set, and each call is
checked on its own:

| Backend | Variables |
|---|---|
| LM Studio | `MODELSPELL_LIVE_LMSTUDIO_URL` (e.g. `http://localhost:1234/v1`), `MODELSPELL_LIVE_LMSTUDIO_MODEL` |
| OpenRouter | `OPENROUTER_API_KEY`, `MODELSPELL_LIVE_OPENROUTER_MODEL` (`author/slug`); optional `MODELSPELL_LIVE_OPENROUTER_PROVIDER` (provider slug from `list_providers`; default: first listed provider with a slug) |
| llama-server (V2 and owner checks, as `openai_compat`) | `MODELSPELL_LIVE_LLAMASERVER_URL` (including `/v1`), `MODELSPELL_LIVE_LLAMASERVER_MODEL` |
| Owner checks | `MODELSPELL_LIVE_PRESET` (`Quick`, `Cancellation`, `Usage`, `Full`; default `Full`) |

The LM Studio model may have reasoning configuration or none: native tests pass its `ModelInfo`
from a module-scoped discovery fixture; Responses tests retain the string id. Native V2 records carry
`model_reasoning_options`. When a change touches LM Studio's native request, run
`python -m pytest -m live -s -k "test_live_lmstudio and off"` once with a model that has reasoning
configuration and once with one that has none (two short requests each), and record both in
`tests/fixtures/README.md`. These checks concern HTTP acceptance and transport, not model output.
The probe is a diagnostic and is never part of a release check.
The probe also discovers once, passes the matching entry (or falls back to the id), and reports
only usable answers in its summaries, including each arm's ok count.

**Tool round trips (VT, spec v9 §17)** use the same variables:
`python -m pytest -m live -s -k vt`. Each turn prints a `VT {...}` line for optional
diagnostics. A model that answers without calling skips
(nothing verified). On OpenRouter set `MODELSPELL_LIVE_OPENROUTER_PROVIDER` to a provider that
supports tools; a reported provider that differs from the pin fails. Malformed arguments and
unknown names cannot be injected live (replay accepts only parser-built turns); they are covered
offline by T6 and T7. `tests/test_live_helpers.py` runs the VT harness against the fake.

Run verification V1 with
`python -m pytest -m live -s tests/test_live.py::test_live_v1_discovery_to_routing_round_trip`
and retain the printed evidence when useful for diagnosis.

**Verification V2** (spec v8 §17) checks the generation-settings tables against real servers
before a release that changes them. Run `python -m pytest -m live -s -k v2`. Each call prints one
`V2 {...}` JSON line with backend, version, route, model, provider, setting, value and outcome.

OpenRouter accounts with privacy settings or guardrails should pin an allowed provider with
`MODELSPELL_LIVE_OPENROUTER_PROVIDER`. Its value must exactly match a slug returned by
`list_providers`; an invalid value fails without falling back to another provider. OpenRouter
records include `pin_source` (`env` or `first_listed`). Discovery does not guarantee that account
guardrails allow a listed provider.

A run in which no supported setting is accepted fails after all probes have printed. Re-run it;
it verifies nothing and must not be recorded as verification evidence. This acceptance check
uses only supported-setting probes, not `extra` probes, which may legitimately be refused.
Partial unrelated failures still need human classification even when the acceptance check passes.

The V2 attempt helper takes evidence in an explicit `meta` mapping, separate from completion
arguments, so the evidence's provider slug cannot collide with or consume request routing.
Offline regression checks in `tests/test_live_helpers.py` cover supported-setting and `extra`
probes on all routes, including provider forwarding and printed evidence. Run them with
`python -m pytest tests/test_live_helpers.py`; they require no live credentials.

- `accepted` means the request succeeded; it never means the setting was applied
  (`effect_unverified`). `refused` is a 4xx attributable to the request; `unrelated` is auth,
  availability, rate limiting or network, and changes nothing (re-run it).
- A refused *supported* setting fails the test. Classify it before release as a route limitation
  (same refusal across models/providers, or documented: move the setting to "—" for that route),
  a model or provider limitation (record it; the API reference lists it; the table does not change), or
  unrelated. Ranges change only on the evidence rule in spec v8 §6.8.2.
- Retain records when useful for diagnosis. A backend that was
  not available is recorded as skipped with the reason, and its API reference rows stay marked
  unverified; never describe a skipped check, or one `openai_compat` server, as verification.

Live checks record acceptance and refusal only, never model behaviour: sampled output is not
reproducible, so no release, table or API reference claim is decided from it (spec v8 §17, M21-3).

**LM Studio probe (a diagnostic, not a test).** `tests/probe_lmstudio.py` sends one small set of
requests per generation setting to LM Studio and prints what came back, with a plain summary and
reading hints. It gives no verdicts, pytest does not run it, and nothing depends on its output.

```bash
python tests/probe_lmstudio.py --reasoning off 2>&1 | tee probe-off.txt   # native route
python tests/probe_lmstudio.py --reasoning low 2>&1 | tee probe-low.txt   # Responses route
```

It uses the LM Studio live variables, or `--url` and `--model`; `--help` lists the options.
`tests/test_probe_lmstudio.py` checks offline only what it sends and prints.

**Fixtures.** `tests/fixtures/README.md` holds the capture procedure and the coverage table. All
current fixtures are synthetic. When you capture a real response, check it for your key
(`grep -cF "$OPENROUTER_API_KEY" <file>` must print 0) and add a row with backend, version and date.

### ChatGPT plan live acceptance (0.4.2 L01–L06)

This is the owner walkthrough for **ChatGPT subscription** sign-in and model selection. It is
separate from the developer UI's [generic Owner checks](#owner-checks), which cover the other sources.
Run only with the account owner's authorization and non-sensitive synthetic inputs.

**Choose the install for the test.** For a checkout smoke test, install `-e '.[chatgpt]'` with
`python -m pip` in the checkout's `.venv`. For formal acceptance, build from the committed source
with `python scripts/build_release.py --smoke --smoke-extra`, record its commit and SHA-256, and
install the **same checksummed wheel with `[chatgpt]`** into a clean `.venv` on native Linux and
then Windows 11 with WSL2. Pass the absolute wheel path with `[chatgpt]` appended as one quoted
argument to `python -m pip install`. Verify the hash on both hosts and record `python -m pip freeze`.
Run the helper from the matching checkout with the wheel environment active, not an editable install.

### Trial CLI modes and output

Run from the matching checkout with the intended `.venv` active. To use an editable checkout,
install `python -m pip install -e '.[dev,chatgpt]'`. Verify `python -m pip show modelSpell` before
testing. In the commands below, `unset` and the directory assignment typically print nothing.
The helper flushes a JSON `environment` record immediately, reports browser launch and waiting,
then reports identity and plan access separately. **modelSpell trial** is the app name on new
CLI registrations. Approve in the browser, return to the CLI after callback receipt and inspect
its result. The receipt page and consent email only establish their respective steps.

| Mode | Permissions and outcome |
| --- | --- |
| `--auth-only` | Owner-operated login with secure or explicit session storage. No catalog or model call. |
| `--verify-saved --profile-id ID` | File or secure credentials. Lists the catalog once, can renew when due, and never prompts or opens a browser. |
| `--verify-saved --profile-id ID --model SLUG --allow-inference` | Adds up to five model calls using that exact listed slug. Authorize usage separately. |
| `--verify-all --allow-inference --sign-out --storage file` | Fresh persistent trial, automatic selection, inference, restart checks and sign-out. |
| Legacy invocation | Selecting a model runs the full inference exercise. `--sign-out` is available at the end. |

The new modes end with a JSON `summary`. Exit 0 means all requested checks passed, 1 means a
check failed, 2 means invalid usage or an unsafe environment, and 3 means blocked or inconclusive.
Keep unrelated API-key variables unset. Use full flag names. Profile IDs appear only in a private
interactive terminal. Keep them and any fallback authorization URL out of shared evidence. If the
browser launcher fails, the helper offers to show the URL only in a private terminal on explicit
request. Copy it into a browser on the same machine. On WSL2, verify the Windows browser can
return to the WSL2 loopback listener. Keep the listener local.

For unattended verification after one manual browser login, use a new private directory:

```bash
unset OPENAI_API_KEY OPENROUTER_API_KEY
.venv/bin/python examples/chatgpt_plan.py --state-dir "$(mktemp -d)" \
    --storage file --verify-all --allow-inference --sign-out
```

Three fresh processes sign in and save the selection, restore and exercise it, then verify
sign-out. This uses plan allowance (normally four or five inference requests). The terminal and JSON
summary cover streaming, Stop, tool continuation, login/model restoration, logout persistence,
remote revocation and subscription inference. R8 (`subscription_inference`) exercises the first
one or two distinct catalog IDs, without inferring product access from their names. One valid
completion suffices when only one ID is available. An empty catalog is blocked. The summary
reports `model_results` by ID and `additional_model` separately (`not_run` if absent). An
attempted second call that fails or is blocked still affects R8. Unconfirmed remote revocation
is inconclusive. R9 requires a separate run on native Linux when using WSL2. For R10
repeat with `--storage secure` and an unlocked Secret Service; no file fallback. Unselected
platform/storage checks are `not_run`, not passes. Keep the trial directory for recovery if
cleanup fails. The following manual steps remain available for individual checks.

1. **L01 — Sign in and grant access.** With authorization for a new registration, run:

   ```bash
   unset OPENAI_API_KEY OPENROUTER_API_KEY
   trial_dir="$(mktemp -d)"
   python examples/chatgpt_plan.py --state-dir "$trial_dir" --auth-only
   ```

   Check `L01_status` for `signed_in: true` and `plan_access_granted: true`. If the attempt
   failed after registration, select the printed local ID and retry with `--auth-only --profile-id ID`
   in the same app and directory. This uses the profile's recorded mode. Fresh trials default to file.
   If initialization left no registration, specify a mode on retry. Use `--storage secure` to test
   Secret Service deliberately. If secure storage is blocked,
   install the extra in the active venv and check the Linux user bus, Secret Service and collection
   lock as indicated. Record any unresolved prerequisite. On a separate private Linux filesystem, use `--storage file` for persistent verification without Secret Service. For a session smoke test use
   `--storage session` and separate private state. Session credentials clear on exit. Registration
   metadata and remote consent may remain. Session mode cannot verify restart persistence.

   Save the private ID from a successful persistent sign-in and verify reuse in a separate process:

   ```bash
   read -r -p 'Local trial profile ID: ' profile_id
   python examples/chatgpt_plan.py --state-dir "$trial_dir" --verify-saved --profile-id "$profile_id"
   ```

   For authorized L02–L04 in one invocation, set `model` to an exact returned slug, then add
   `--model "$model" --allow-inference` to that command. Check the summary for each step. The
   legacy commands below still support interactive selection and the original L02–L05 records.

2. **L02 — Select a listed model and verify a plain turn.** For the legacy exercise run
   `python examples/chatgpt_plan.py --state-dir "$trial_dir" --profile-id "$profile_id"`.
   At `Choose a listed model slug:`, paste an exact ID from `L02_catalog`. You can also pass
   a known ID with `--model`; the helper checks it against the current catalog before inference.
   For a usable greeting, check `L02_plain` for nonzero
   `text_chars`; the helper reports length, not the reply. A catalog entry alone is not a pass.
3. **L03–L04 — Check tools, streaming and Stop.** `L03_tool` must show `json_ok: true` and
   `second_turn_clean: true` for the synthetic `read_evidence` round trip. Check `L04_callbacks`
   for nonzero `fragments` and `L04_stop` for `stop: "cancelled"`. A skipped tool call or
   `completed_before_cancel` does not verify that check. Inspect the records, not just the exit code.
4. **L05 — Restart, check inference, and sign out.** In the same shell, with the same directory, launch
   a new process using the private profile ID printed in step 1:

   ```bash
   read -r -p 'Trial profile ID: ' profile_id
   python examples/chatgpt_plan.py --state-dir "$trial_dir" --profile-id "$profile_id" --sign-out
   ```

   Verify the signed-in profile is reused **without** a browser sign-in. Choose a different
   listed ID if available, otherwise reuse the original and record second-model coverage as
   not run. Check `L02_plain` again. The helper reaches sign-out only
   after the inference exercises finish; do not infer cleanup if `L05_sign_out` is missing.
   To clean up without inference, use the matching mode and run this in the same private shell
   after authorizing sign-out for the selected secure registration:

   ```bash
   python -I - "${trial_dir:?}" "${profile_id:?}" <<'PY'
   import sys
   from modelspell.chatgpt import ChatGPTAccounts
   with ChatGPTAccounts("modelSpell trial", state_dir=sys.argv[1], storage="secure") as accounts:
       profile = next((p for p in accounts.list_profiles() if p.id == sys.argv[2]), None)
       if profile is None:
           raise SystemExit("The selected trial registration was not found.")
       result = accounts.sign_out(profile)
       print(result.local_cleared, result.restart_safe, result.remote_confirmed)
   PY
   ```

   To check a returning sign-in afterward, use `--auth-only --profile-id "$profile_id"` with separate
   authorization. See the [sign-out notes](docs/api.md#chatgpt-plan-optional).
   Record `local_cleared`, `restart_safe` and `remote_confirmed` separately and follow the
   helper's revocation instructions if remote confirmation is missing. Record renewal as not run
   unless its timing allowed it. Never delete the owner's normal credentials.
5. **L06 — Save sanitized evidence.** Record the commit, wheel SHA-256, Python/OS/WSL and
   dependency versions, storage backend, selected models, route, completion/tool/cancellation/sign-out
   outcomes and safe error codes per platform and storage mode. Omit tokens, authorization URLs
   and profile/account identifiers. A missing host, secure store, grant or model is blocked or
   not run, never passed. Don't exhaust the plan allowance to test quota handling; offline faults cover it.

## Owner checks

For ChatGPT subscription sign-in and Codex/GPT selection, use [ChatGPT plan live acceptance](#chatgpt-plan-live-acceptance-042-l01l06) instead.

The owner checks are a fixed battery of live checks in `ui/owner_checks.py`, built only on
modelSpell's public API. The developer UI and `pytest -m live` run the same code. Prompts, token
caps and timings are constants, so records compare across runs.

| Preset | Checks | Calls | Requests |
|---|---|---|---|
| Quick | `stream_usage`, `cancel_first_token`, `cancel_mid_stream` | 3 | 3 |
| Cancellation | `cancel_pre_send`, `cancel_first_token`, `cancel_mid_stream`, `cancel_non_stream`, `cancel_late`, `cancel_reused` | 6 | 4 |
| Usage | `stream_usage`, `nonstream_usage` | 2 | 2 |
| Full (default) | all eight, each once | 8 | 6 |

- **Route selector.** `default` sends `reasoning=None` (LM Studio: Responses). `native` (LM Studio
  only) sends `reasoning="off"` and passes a `ModelInfo`: the caller's, or one found by a single
  `list_models()` call in a preparation stage (one extra request, shown in the guard).
- **Row states** are `pass`, `fail`, `not_applicable`, `inconclusive` and `blocked`; only `pass`
  counts as passed. Auth, connection, 402, 404, 429 and 5xx failures are `blocked`; an auth or
  connection failure ends the run. Live cancellation rows are classified by what the public API can
  prove: a `Result` after an in-flight `cancel()` is `inconclusive` (the call may have committed
  first) unless two or more callbacks on one channel started after `cancel()` returned.
- **Run verdict:** `fail` if any row fails; `pass` only if every applicable row passes and the run
  was neither stopped nor stuck; otherwise `incomplete`.
- **Running.** In the UI: choose the backend and model in Model settings, click **Run owner
  checks**, then **Copy record**. From pytest: `python -m pytest -m live -s -k owner_checks`, with
  the live variables above and `MODELSPELL_LIVE_PRESET`. pytest prints the record, fails on `fail`,
  skips an `incomplete` run with the rows that did not pass, and passes only on `pass`. A stuck call
  becomes a `fail` row with `cleanup_pending`, never a hung test.
- **Cost.** The record shows a *reported cost subtotal* (the sum of `Result.cost` where reported)
  and an *unknown cost* count: requests that were sent or may have been sent and reported no cost
  (every `Cancelled` with `sent=True`). Nothing is estimated; with any unknown-cost request the
  subtotal is labelled incomplete.
- **Recording.** Retain a concise live result summary, with unavailable backends recorded as blocked and the reason. The API reference may say
  a stage is "verified live" only if the check covering it passed in the recorded run.
- Classifying a `fail` row (modelSpell defect, battery defect, backend limitation) is the
  implementer's job, not part of the routine run. A conclusive `fail` attributable to modelSpell or
  the battery blocks the release until resolved; inconclusive and blocked rows never do.

## Developer test UI

```bash
python -m ui [--port N] [--no-browser] [--chatgpt-state-dir PATH] [--chatgpt-storage file|secure|session]
```

It prints a `http://127.0.0.1:<port>/?t=<token>` address and opens it. The server:

- binds to `127.0.0.1` only and requires the per-launch token on every request, so other web
  pages in your browser cannot drive it or spend API credit;
- holds API keys in memory only, keyed by `(kind, base_url)`, so a key is never sent to a
  different endpoint and is never returned to the page (environment-variable fallback still
  applies, e.g. `OPENROUTER_API_KEY`);
- always streams, and shows the full `Result` as JSON under the output.

**ChatGPT subscription.** Install `.[dev,chatgpt]`, launch the UI and choose **ChatGPT subscription** in Model settings. State lives in `modelspell-ui` under absolute `XDG_CONFIG_HOME` or `~/.config`. Use `--chatgpt-state-dir` with an absolute private directory to isolate a trial. **Remember me** prefers an unlocked Linux Secret Service for new logins, otherwise showing the file disclosure before sign-in. Uncheck for this session only. Existing saved connections keep their storage. The account selector appears only for two or more profiles. Account labels prefer verified email, then name, then the registration label. For a locked saved account, local status can still offer sign-out or cleanup. After unlock, **Try again** rechecks availability and restores the saved binding locally without fetching the catalog. Verify that Send works after closing settings and that switching drafts during retry preserves the new choice. `--chatgpt-storage file|secure|session` sets the draft mode. A valid saved binding still controls Send. Save remembers the account and model for file or secure mode. Saving a session connection or selecting another model source clears the previous preference. Restart uses local state and Send uses the exact restored model through `complete()`. See the [dependency guide](docs/dependency_integration.md#remembering-a-chatgpt-connection).

**Model settings vs generation settings.** The *Model settings* dialog holds what identifies the
model and how to reach it: model source, model ID, and the source's account or endpoint settings. These are
shared by every tab. Saved ChatGPT selections can survive restart in persistent modes. Every generation setting lives in the **request
panel** under the input and is sent with each request: reasoning, temperature and max tokens
always visible; top-p, top-k, min-p, repetition/presence/frequency penalty, seed and stop sequences
under *Advanced* (collapsed, with a count such as "Advanced (3 set, 1 not sent)").

- Generation settings are **per tab and per request, and never saved**: nothing goes to the
  server or browser storage, and a reload clears them. Saving settings is AgentWiz's job.
- A blank field is not sent (backend default); `0` is a value and is sent.
- Fields modelSpell does not send on the current route (from `supported` in `/api/state`, i.e.
  `supported_settings()`) are **disabled and not sent**, but keep their value; they are labelled
  "not sent at this reasoning level" or "not sent with this model source".
- The page refuses only what JavaScript/JSON would change silently: non-numeric text, non-finite
  numbers (`1e400`) and non-safe integers for max tokens, top-k and seed. Everything else, ranges
  included, is left to modelSpell, whose error arrives as an `error` event. The UI does not call
  the offline preflights. It exercises `complete()` directly and keeps the independent owner checks.
- **"Settings sent"** in the Result panel (`settings_sent` in the `result` event, including the
  provider pin) records what was sent, not what the model applied.
- **Stop sequences** are one per line; a stop sequence containing a newline cannot be entered.
- **Cross-tab limits.** If another tab changes the model source, a page's `supported` lists are
  stale until it reloads; its next request may carry a setting the new route refuses, which
  arrives as an `error` event (nothing is dropped). ChatGPT checks the saved connection ID at dispatch and asks a stale tab to reload its connection.
- `/api/config` refuses `reasoning` and `max_tokens` with HTTP 400 (they moved to the request
  panel). `/api/complete` refuses a `settings` value that is not an object, or has an unknown key,
  with HTTP 400 before streaming.

**Stop.** The page's Stop posts the request's ID (from the stream's first event,
`{"type": "started", "id": ...}`) to `POST /api/complete/stop`, which cancels that request's
`CancelHandle`. It acts at any stage, including prompt processing before the first token; the
stream then ends with one `{"type": "cancelled", "sent": ..., "partial": ...}` event and the status
line says "stopped — request not sent" or "stopped — the request may have been sent; the backend
may keep generating". If the stop request itself fails, the page closes the connection, which the
server notices at its next write (as before). The status line says "usage not reported" when a
result carries no usage.

**Owner checks section.** One button, **Run owner checks**, runs the Full preset against the
model settings above; **Copy record** copies the record. Other presets are under "Other presets",
and for LM Studio a route selector (Responses or native). `POST /api/checks` streams `plan`,
`stage` (preparation, native route only), one `check` per finished check, and `done`; while a check
runs, the handler writes a `progress` event about once a second, and a failed write of any event
stops the battery, so a closed browser is noticed within about a second. `POST /api/checks/stop`
stops the run. The server holds one battery; its slot stays occupied (409 for a new run) until every
worker thread has exited, which can be later than `done` when a call is stuck. `/api/state`
reports `presets`, `default_preset`, `checks_running` and `checks_stuck`. Starting generic owner checks for a saved ChatGPT connection returns HTTP 400. Stop remains available for an earlier run.

`tests/test_ui.py` covers the HTTP contract (U1–U16: token, key handling, event stream, discovery,
disconnect → cancel, per-request settings, `supported`, refusals, zero values, Stop through the
handle, the owner-check routes, Stop, presets and the stuck slot). The HTML/JS is not tested
automatically in pytest. After changing the page, run this manual check list once, against a real backend
or a fake one:

1. On LM Studio, switch reasoning between off and low, and watch the advanced fields enable and
   disable.
2. Set top-k, collapse Advanced, and see "1 set". Then switch to low and see "1 set, 1 not sent".
3. Send with temperature and seed set, and find both under "Settings sent" in the Result panel.
4. Enter `1e400` as temperature, and see the page refuse it without sending.
5. Enter temperature 3 on OpenRouter, and see modelSpell's `ConfigError`.
6. Reset, and see every field blank.
7. Against a backend held before its first token (a large prompt on a local model, or the fake),
   Stop shows "stopped — the request may have been sent" within a second.
8. Open "Owner checks": Full is selected; read the guard; click **Run owner checks** against the
   fake; watch the status and table fill; Copy record and paste it somewhere. Then choose Quick
   under "Other presets", run it, and reload: the selector is back on Full.
9. Against a backend that reports no usage (the `openai_compat` fake), the status line says
   "usage not reported".
10. Close the tab during a run; reopen the page: `checks_running` is false within a few seconds,
    and a new run starts.

### ChatGPT UI acceptance

Run `python -m pytest tests/test_ui.py tests/test_ui_chatgpt.py tests/test_chatgpt_persistence.py` with `.[dev,chatgpt]`. The ChatGPT tests use the synthetic OpenAI and Secret Service fixtures, verify local authorization and cancellation, and cover registration reuse, storage, discovery, streamed dispatch, and the sign-out/Save race.

On Ubuntu Python 3.13 run the headless chooser, retry, stale-status, storage recovery and streaming checks
with the dedicated test-only pin. Dependency installation may require system package privileges. The browser uses generated
identities, matches the synthetic popup navigation, and drives the actual loopback callback.
See the distinct [CLI walkthrough](#chatgpt-plan-live-acceptance-042-l01l06) for the reported WSL2
failure. Real acceptance is pending. Check the effective mode printed at startup and in settings
when launching with a storage flag. Without a flag, the launch banner points to the chooser.

```bash
.venv/bin/python -m pip install -r scripts/requirements-chatgpt-browser.txt
.venv/bin/python -m playwright install --with-deps --no-shell chromium
.venv/bin/python scripts/check_chatgpt_browser.py
```

The same required step runs on the Ubuntu 3.13 PR and devel jobs. The release-called jobs
skip browser setup and execution. The usual offline pytest and wheel smoke still run there.
For local testing with a provisioned Chromium, pass `--chromium /absolute/path/to/chromium`.

For a browser check, start the real `UIServer` and the `FakeOpenAI` and `FakeKeyring` from `tests/chatgpt_fake.py` in the same scratch Python process. Install the fakes before opening the page. Block `auth.openai.com` in the check browser and complete authorization locally with `fake.browser(ui.chatgpt.sign_in.attempt)`. Keep the local launch URL private.

1. Select ChatGPT and verify its controls, a separate browser tab with no opener or outbound UI-token referrer, and **Open authorization** on the same pending attempt. Complete the synthetic callback and confirm the original page updates without reload. Verify Cancel and expiry return the controls to a usable state.
2. Reopen the dialog while sign-in or a catalog request is pending. Switch mode while a catalog request is pending. Confirm late results leave the current draft and saved connection alone. Exercise an empty catalog and a previously chosen model that disappears.
3. Save a model, send against the fake, and use Stop. Verify reasoning **off** and generic owner checks are unavailable. Restart with the same file or fake secure store. Verify the exact model is restored with no provider requests at startup or catalog preflight on Send. Sign out and check all three outcomes. Repeat with session mode and verify that restart requires sign-in.

With explicit account and inference authorization, repeat the real UI flow with file storage on Linux and WSL2, and with secure storage where qualified. Choose a listed model and use non-sensitive prompts to check streaming and Stop. Restart and verify both sign-in and model restoration, then sign out and verify cleanup after restart. Record the checkout, platform, browser, storage, model, and outcomes. Verify the loopback browser handoff on WSL2 before claiming support there. The [L01–L06 library acceptance](#chatgpt-plan-live-acceptance-042-l01l06) remains separate.

## Changing behaviour

The spec is the contract. A behaviour change updates, in the same change:

1. `docs/modelspell_v1_spec_v9.md` (or a new spec version), including §14 if it deviates from NEL;
2. the tests named in the spec for that behaviour;
3. `docs/api.md` where it documents the behaviour;
4. `NEWS.md` under the next version;
5. `docs/modelspell_design_history.md`, if the change records a design decision.

A setting is sent on a route only if the route's documentation defines it, directly or through
the reference that documentation points to for fields it does not list (spec v8 §7.2, M21-2).

## Branches and releases

Work happens on `devel`. `main` only receives merges from `devel`. `tests.yml` runs on pushes to
both and on pull requests, and exposes `workflow_call` for the release workflow. Its four-job
matrix runs Python 3.10 and 3.13 on `ubuntu-latest`, Python 3.10 on `macos-15-intel`, and
Python 3.13 on `macos-15` (Apple Silicon). Current `actions/python-versions` builds of Python
3.10 are available for Intel macOS, not ARM64; the split covers both Mac architectures without
pinning an old interpreter patch. Explicit macOS image labels make OS-image migrations deliberate.

Each job has a 20-minute timeout, creates `.venv` with the selected Python, installs
`-e '.[dev]'` using `.venv/bin/python -m pip`, and runs `.venv/bin/python -m pytest -m "not live"`.
The Ubuntu jobs install `-e '.[dev,chatgpt]'` and set `MODELSPELL_REQUIRE_CHATGPT_EXTRA=1`, so the
ChatGPT plan tests are required there, never silently skipped; the macOS jobs keep the base install,
so the legacy suite and the base-wheel smoke also run without the extra. CI holds no ChatGPT
credentials, OAuth session, OpenAI key or OpenRouter key; installing dependencies is not inference.
Skip reasons remain visible (`-rs` in the pytest configuration). In particular, a skipped
`held_connect` fixture means connect-stage cancellation was not verified on that runner;
do not treat it as a pass or add blanket macOS skips. CI explicitly excludes live tests, even if credentials are present.

Each job also runs `.venv/bin/python scripts/build_release.py --smoke` as a required step; the
Ubuntu jobs run `scripts/build_release.py --smoke --smoke-extra`, which also installs the same
built wheel with its resolved `chatgpt` extra into a second clean venv and drives the synthetic
sign-in, discovery, plain, tool and sign-out flow, printing the dependency versions as provenance.
This verifies the committed wheel and its clean-venv installation even if the suite's K3/K7
test skips because wheel building is unavailable; build failures fail the job instead.
The release workflow waits for all four test jobs and checks out the same `main` commit
they tested. Publication stops if `main` has advanced. For a manual run, select `main`.

### Release acceptance: offline and live tests only

There are exactly two testing categories:

- **Offline:** unit and simulated-server tests, packaging verification, installed-wheel smoke
  tests, and tests of release tooling. Run `.venv/bin/python -m pytest -m "not live"`
  and `.venv/bin/python scripts/build_release.py --smoke --smoke-extra` (the extra smoke resolves
  the `chatgpt` dependencies from the package index).
- **Live:** tests against real backends, including discovery, settings, streaming, cancellation
  and tool round trips. Configure the variables described above and run
  `.venv/bin/python -m pytest -m live -s`. Existing completed live results may be reused
  for the same library payload; do not repeat paid calls merely for a documentation or CI change.

An observed modelSpell functionality failure blocks release until fixed and retested.
Unavailable backends and provider/account limitations are recorded as untested or blocked,
not passed. An entirely skipped live run is not live validation. The maintainer records a
concise result summary in the PR; sanitized logs may be attached when useful. No manual
transcript copying, downstream application certification, or separate approval battery is required.
AgentWiz and scriptSpell testing is optional downstream work, not a modelSpell release gate.
Specific throughput, ZDR availability, model choice and price caps are test configurations,
not additional publication requirements. Test routing functionality within offline or live tests.

`scripts/verify_provider_refactor.py` remains an optional specialized live diagnostic harness.
Its historical named gate and triage reports are not required by the release workflow.
Do not fabricate reports to represent live tests performed outside that harness.

#### Owner-confirmed live acceptance — 0.4.2

**December 14, 2026 — WSL2, file storage, ChatGPT subscription.** After manual browser
sign-in, the owner ran `--verify-all` through the public API. Discovery and inference succeeded
with `gpt-6.3-astra`. R1–R7 passed: streaming, cancellation, tool continuation, login and model
restoration after restart, persistent logout and API-confirmed remote revocation.

The original summary was **blocked** (7 passed, 1 blocked, 2 not run). R8 (`both_families`)
required a separate ID containing `codex`. [GPT-6.3 Astra](https://openai.com/index/introducing-gpt-6-3-astra/)
is available in both ChatGPT and Codex; the ID alone cannot establish product coverage.
The observed completion satisfies revised R8 without a rerun. No second distinct model was
verified. Native Linux (R9) and secure storage (R10) were not run. No functionality failure
was observed. Reuse this evidence only for the same shipped library payload.

### PR-based release

1. Work on `devel`. Finalize the intended library payload, version in
   `modelspell/_version.py`, and matching `NEWS.md` section. A new version is required only
   for shipped-file changes after that version has already been published. The release check
   counts `modelspell/`, `pyproject.toml`, `README.md` (wheel description) and `LICENSE` as
   payload. Maintainer-only docs, tests and workflow changes require neither a bump nor a
   NEWS entry.
2. Complete offline and live testing as above. Record their results and any unavailable
   coverage in the PR. The release owner may confirm already-completed live tests; CI does
   not rerun paid live calls. Do not merge with a known modelSpell functionality blocker.
3. Commit and push `devel`, then open the PR targeting `main`:

   ```bash
   version=$(.venv/bin/python -c 'from modelspell import __version__; print(__version__)')
   git push origin devel
   gh pr create --base main --head devel --title "Release modelSpell $version" \
     --body-file /tmp/modelspell-release-pr.md
   ```

   Write the PR body first: include version, offline outcome, live outcome/date and any
   skipped coverage.
4. Wait for required offline CI and merge the PR. No draft release, manually staged wheel,
   named provider-gate JSON, or downstream retest is needed. Publication is triggered by
   the merge to `main` and waits for all four offline CI jobs.
5. The release job builds from its tested commit, verifies package contents and installation,
   hashes that exact wheel, and publishes it with NEWS-derived notes and a hash-pinned
   install line. It verifies the downloaded published wheel against that hash. These are
   offline artifact checks, not a third testing category. A conflicting existing tag or
   changed payload under an already-published version stops publication.
6. Check the release workflow and published install line. Never move a published tag or
   replace an already-published version's payload. Never upload credentials or unsafe logs.

### Recovery when a release PR already merged

Fix documentation/workflow issues on `devel` and merge a follow-up PR. If the version is already
published, keep its payload unchanged; a payload change requires a new version. Reuse completed
live tests for the same library payload. The follow-up merge triggers publication automatically.
If a manual retry is needed, select current `main`:

```bash
gh workflow run release.yml --ref main
gh run list --workflow release.yml --limit 5
```

If `main` advances while publication is running, dispatch again on current `main`.
For 0.4.0, the owner confirmed live tests completed on November 15, 2026; do not rerun them
for the documentation/workflow recovery. This records the owner's confirmation, not a
claim that the release agent independently observed those results.

## NEWS entries

Add user-visible changes under the intended version heading in `NEWS.md`, newest version first.
Each bullet holds one change in no more than 20 words. Describe what users see, not
implementation detail. Changes to tests, the UI or tooling do not need entries.
