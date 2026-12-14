# Use ModelSpell as a Python dependency

## Install a pinned release

Choose a release from the [ModelSpell releases](https://github.com/alexchwong/modelSpell/releases). Copy the wheel URL and SHA-256 from its **Install** notes. Replace `RELEASE_WHEEL_URL` and `SHA256` below with those exact values. The distribution name is `modelSpell` and the Python import is `modelspell`.

For the dependency-free base library, add this to your application's `pyproject.toml`:

```toml
[project]
dependencies = ["modelSpell @ RELEASE_WHEEL_URL#sha256=SHA256"]
```

The equivalent `requirements.txt` line is:

```text
modelSpell @ RELEASE_WHEEL_URL#sha256=SHA256
```

For built-in ChatGPT subscription sign-in, use `modelSpell[chatgpt] @ RELEASE_WHEEL_URL#sha256=SHA256` in place of the base requirement. For optional sign-in, keep the base requirement and add an application extra:

```toml
[project.optional-dependencies]
chatgpt = ["modelSpell[chatgpt] @ RELEASE_WHEEL_URL#sha256=SHA256"]
```

Users then install `your-app[chatgpt]`. To try a verified wheel in a separate wheel-only environment, use the same release URL and hash.

```bash
python -m pip install "modelSpell[chatgpt] @ ${RELEASE_WHEEL_URL}#sha256=${SHA256}"
``` If your application uses Hatchling, enable direct references in its `pyproject.toml`:

```toml
[tool.hatch.metadata]
allow-direct-references = true
```

Use a release that includes the ChatGPT API introduced in the 0.4.2 code. Check the release notes for available versions and platform evidence. The extra installs authentication and storage dependencies. Standard API-key calls, including calls to GPT models using an OpenAI API key, use the base library. See the [installation notes](api.md#installation-and-integration).

## Make a base library request

This example uses a running LM Studio server. Choose a model from the returned catalog before calling `complete()`.

```python
from modelspell import Endpoint, complete, list_models

endpoint = Endpoint(kind="lmstudio")
models = list_models(endpoint)
for model in models:
    print(model.id)
model_id = input("Model ID: ").strip()
if model_id not in {model.id for model in models}:
    raise ValueError("Choose a listed model")
print(complete(endpoint, model_id, "Reply with a short greeting.").text)
```

## Add ChatGPT subscription sign-in

### Own the account manager and choose a registration

Give each app a stable, user-visible name and an absolute, private configuration directory dedicated to that app. The CLI uses `modelSpell trial` and the UI uses `modelSpell developer UI`. For a new registration the manager sends the app name as a hint. OpenAI controls how it appears on the consent screen. Keep the established name when reopening a directory because modelSpell verifies its app binding.

Fresh state defaults to `file`. Show the plaintext and WSL2 disclosure from `storage_options()` before file sign-in. Applications can specify `storage="secure"` to require a Linux D-Bus session, Secret Service and its unlocked collection. Use `check_secure_storage()` when presenting that choice and after the user retries. Keep the selected mode if the vault becomes unavailable. File and session operations need no vault. Session credentials stay in memory and require sign-in after restart, even when registration metadata survives.

```python
from pathlib import Path

from modelspell.chatgpt import ChatGPTAccounts

state_dir = Path.home() / ".config" / "my-app"
# Choose "secure" to require Linux Secret Service or "session" for process memory.
storage = "session"
accounts = ChatGPTAccounts("My App", state_dir=state_dir, storage=storage)
profiles = {profile.id: profile for profile in accounts.list_profiles()}
# Keep one manager per used mode for the application's lifetime.
# Use accounts.close() at shutdown to clear session credentials.
```

List registrations with `accounts.list_profiles()`. When you have an exact ID, call `resolve_storage(app, state_dir=state_dir, profile_id=profile_id)` before opening a manager in the returned mode. Then call `accounts.resolve_profile(profile_id)`. This works independently of enumeration. Without an exact target, require an explicit mode when the directory has mixed modes, session-only history or initialization without registrations. A handle belongs to the manager that issued it. See the [UI server](../ui/server.py) for an example.

### Authorize in the browser

Use the existing profile when the user selects **Sign in again**. A profile-less attempt creates a registration, so expose it only for an explicit first sign-in or add-account action. A user who has signed in without granting plan access can choose **Grant access**, which starts a new attempt with `reconsent=True` for that same registration.

```python
def begin_sign_in(accounts, selected_profile, *, grant_access=False):
    if grant_access and selected_profile is None:
        raise ValueError("Choose an existing account to grant access")
    return accounts.start_sign_in(profile=selected_profile, reconsent=grant_access)

# After the user chooses a sign-in action:
# attempt = begin_sign_in(accounts, selected_profile)
# if attempt.open_browser():
#     profile = attempt.wait()  # Run this in a worker when the UI must stay responsive.
# else:
#     attempt.cancel()  # Or offer the pending attempt in a trusted local browser control.
```

The callback signals that the user returned. `wait()` completes the exchange and returns the new handle. Keep `authorization_url` private. It can carry sensitive authorization state and an ID-token hint. A local browser app can send it in a protected top-level redirect to the library's authorization destination, with an isolated tab and no referrer. Offer **Cancel** through `attempt.cancel()` while `wait()` runs. Use the returned handle after sign-in or renewal that requires reauthorization.

See `Handler._chatgpt_login()`, `ChatGPTUI.authorization()`, `ChatGPTUI.finish_sign_in()`, and `ChatGPTUI.cancel()` in [the UI server](../ui/server.py), and `openChatGPTAuthorization()` and `pollChatGPTSignIn()` in [the browser UI](../ui/index.html). For a command-line example using the public API, see [examples/chatgpt_plan.py](../examples/chatgpt_plan.py).

Poll the public attempt from your UI while the worker waits. The optional fields are also readable
after the attempt ends. Older wheels can omit them.

```python
def timing(attempt):
    offset = getattr(attempt, "clock_offset_seconds", None)
    stage = getattr(attempt, "time_recheck", "not_run")
    return offset, stage

# "waiting" means Checking token time. "rechecked" means the second verification began.
# Only the completed wait and accounts.status(profile) establish success and grant.
```

An offset is the service's apparent UTC difference from Linux, in seconds. Positive means Linux
appears behind. A missing estimate carries no advice. A value of ±3600 represents at least an hour.
Compare Windows and Linux UTC and check synchronization if running on WSL2. If the service
returns a slightly premature identity, the manager can recheck the same token and trusted key
once after five seconds without another exchange. A clock step clears stale advice. The recheck
uses current UTC, the usual leeway and the original access-token lifetime.

Run the repository-only example with the pinned wheel installed and a private, absolute state path.
The example needs a working system browser opener. If it fails, use the verification CLI's opt-in
private-terminal handoff. [Session example](../examples/chatgpt_session.py) · [Verification CLI](../examples/chatgpt_plan.py)

```bash
trial_state="$(mktemp -d)"
python examples/chatgpt_session.py "$trial_state" --new
```

For a return on the same registration, supply that registration's private profile ID in place of
`--new`. The example makes no plan calls.

### Load models and send on explicit user action

Check both sign-in state and the grant. Load the account's catalog and offer the listed IDs to the user. A listed model can still be refused for account, workspace, or service reasons. Use the same profile for discovery and inference. ChatGPT subscription calls use the fixed plan endpoint and the profile.

```python
from modelspell import CancelHandle, Endpoint, complete, list_models

def chatgpt_models(accounts, profile):
    status = accounts.status(profile)
    if not status.signed_in or not status.plan_access_granted:
        raise ValueError("Sign in and grant ChatGPT plan access first")
    endpoint = Endpoint(kind="chatgpt_plan", profile=profile)
    return endpoint, list_models(endpoint)

def send_chatgpt(endpoint, selected_model_id, prompt, *, on_text, cancel: CancelHandle):
    return complete(endpoint, selected_model_id, prompt, on_text=on_text, cancel=cancel)
```

Call `send_chatgpt()` only after the user picks a model and chooses to send. Create a `CancelHandle()` for that request. While the worker is streaming, connect Stop to `cancel.cancel()` and handle `modelspell.Cancelled`. The exception's `sent` value indicates whether the backend may have received the request. See `Handler._models()`, `Handler._chatgpt_config()`, and `Handler._complete()` in [the UI server](../ui/server.py), and `loadChatGPTModels()`, the Save handler, and `send()` in [the browser UI](../ui/index.html).

### Handle errors and sign out

Use `account_guidance(status=accounts.status(profile), model_selected=True)` to render controls. On failure call `account_guidance(error=exc)` for allowlisted guidance. Show local sign-out cleanup, restart safety and remote confirmation separately. Never show raw exceptions or authorization data in reports.


### Remembering a ChatGPT connection

Use the application’s stable name and absolute private state directory for all operations. Save an explicit selection with `accounts.save_connection(profile, model)`. Check `preference_updated` and tell the user if the current selection might be lost on restart. A saved reference grants no access by itself.

```python
from modelspell import Endpoint
from modelspell.chatgpt import ChatGPTAccounts, connection_info

app = "My App"
saved = connection_info(app, state_dir=state_dir).saved
if saved is not None:
    with ChatGPTAccounts(app, state_dir=state_dir, storage=saved.storage) as accounts:
        binding = accounts.restore_connection(saved)
        if binding is not None:
            endpoint = Endpoint(kind="chatgpt_plan", profile=binding.profile)
            model = binding.reference.model
            # Use endpoint and model with complete() after the user chooses Send.
```

Restore does local validation without a catalog call or automatic sign-in. Handle failures through `account_guidance`. After verified reauthorization of the same registration, call restore again to obtain a fresh handle. When a model is refused as unavailable, drop only its selection and ask for a new model. Call `clear_connection(app, state_dir=state_dir, match=binding.reference)` after sign-out or when removing that selection. Keep the directory private and use the Linux filesystem on WSL2.

If an interrupted sign-in leaves an uncommitted credential for the same registration, reauthorization can recover the profile while that credential remains unchanged. Save the model again to create a new binding.

On sign-out, disable that account's active connection and call `accounts.sign_out(profile)`. Inspect `local_cleared`, `restart_safe`, and `remote_confirmed` separately. Retry incomplete local cleanup and show when remote revocation is unconfirmed. Close the manager at application shutdown. The library handles credential storage and renewal, while the app owns account choice, request context, and user actions. See `Handler._chatgpt_sign_out()` and `ChatGPTUI.close()` in [the UI server](../ui/server.py).

The local developer UI shows one way to orchestrate the public API. It lives in the repository, and its HTTP routes and private helpers are specific to that UI. Use the [public Python API](api.md#public-api) when integrating your own application.
