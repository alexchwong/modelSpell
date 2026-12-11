"""ChatGPT plan exercise: sign in, status, models, a plain turn, a tool round trip, Stop and sign-out.

Uses only modelSpell's public API (needs `modelSpell[chatgpt]`). It is the owner's live acceptance
helper (DEVEL.md, 0.4.2 L01–L06), not an agent: modelSpell never executes the tool; this script does,
for one read-only synthetic function. Inputs are synthetic. Prints no token or account identifier.

    python examples/chatgpt_plan.py --state-dir ~/.config/modelspell-trial [--storage session]
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import threading

import modelspell
from modelspell import (CancelHandle, Cancelled, Endpoint, Message, ToolDefinition, ToolOutput, complete,
                        complete_with_tools, list_models)
from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError, ChatGPTRequestError, USAGE_SETTINGS_URL

EVIDENCE = {"item-007": "blue", "item-008": "green"}  # synthetic, non-sensitive
READ_EVIDENCE = ToolDefinition("read_evidence", "Read the recorded colour of one synthetic item.", {
    "type": "object", "properties": {"item": {"type": "string", "description": "e.g. item-007"}},
    "required": ["item"], "additionalProperties": False})


def record(step: str, **fields) -> None:
    print(json.dumps({"step": step, **fields}, sort_keys=True))


def choose_profile(accounts: ChatGPTAccounts, profile_id: str | None):
    profiles = accounts.list_profiles()
    if profile_id is not None:
        profile = next((profile for profile in profiles if profile.id == profile_id), None)
        if profile is None:
            raise ValueError("the requested profile was not found")
        if accounts.status(profile).signed_in:
            return profile
        attempt = accounts.start_sign_in(profile=profile)
    else:
        if profiles:
            raise ValueError("select an existing registration with --profile-id or use a fresh state directory")
        attempt = accounts.start_sign_in(label="Trial account")
    if not attempt.open_browser():
        print("Open this URL in your browser on this computer:\n" + attempt.authorization_url)
    else:
        print("Your browser has been opened for ChatGPT sign-in.")
    return attempt.wait()


def tool_round_trip(endpoint: Endpoint, model: str) -> dict:
    requested_item = "item-007"
    history = [Message("system", 'Answer only with JSON of the form {"item": str, "colour": str}.'),
               Message("user", f"Use read_evidence to find the colour of {requested_item}.")]
    turn = complete_with_tools(endpoint, model, history, tools=[READ_EVIDENCE])
    if not turn.tool_calls:
        return {"tool": "not_called", "text_chars": len(turn.result.text)}
    if not turn.clean or len(turn.tool_calls) != 1:
        return {"tool": "invalid_call", "calls": len(turn.tool_calls)}
    (call,) = turn.tool_calls
    try:
        arguments = json.loads(call.arguments_json)
    except ValueError:
        arguments = None
    if call.name != READ_EVIDENCE.name or arguments != {"item": requested_item}:
        return {"tool": "invalid_call", "calls": 1}
    evidence = {"colour": EVIDENCE[requested_item]}
    output = ToolOutput(call.id, json.dumps(evidence))
    final = complete_with_tools(endpoint, model, [*history, turn, output], tools=[READ_EVIDENCE])
    try:
        answer = json.loads(final.result.text)
    except ValueError:
        answer = None
    return {"tool": "called", "calls": 1, "second_turn_clean": final.clean and not final.tool_calls,
            "json_ok": answer == {"item": requested_item, **evidence}}


def stop_exercise(endpoint: Endpoint, model: str) -> dict:
    handle, pieces = CancelHandle(), []

    def on_text(text: str) -> None:
        pieces.append(text)
        if len(pieces) == 1:
            threading.Thread(target=handle.cancel).start()

    try:
        result = complete(endpoint, model, "Count slowly from one to two hundred, one number per line.",
                          on_text=on_text, cancel=handle)
    except Cancelled as exc:
        return {"stop": "cancelled", "sent": exc.sent, "partial_chars": len(exc.partial.text) if exc.partial else 0}
    return {"stop": "completed_before_cancel", "text_chars": len(result.text)}  # a race, not a cancellation pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--state-dir", required=True, help="a fresh private directory for this trial")
    parser.add_argument("--storage", choices=("secure", "session"), default="secure")
    parser.add_argument("--profile-id", help="reuse a listed registration (after a restart)")
    parser.add_argument("--model", help="the selected slug from the account catalog")
    parser.add_argument("--sign-out", action="store_true", help="sign out at the end")
    args = parser.parse_args()
    for name in ("OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        if os.environ.get(name):
            print(f"unset {name} first: this trial must not have an API-key billing path", file=sys.stderr)
            return 2
    record("environment", modelspell=modelspell.__version__, python=platform.python_version(),
           platform=platform.platform(), storage=args.storage)
    state_dir = os.path.abspath(os.path.expanduser(args.state_dir))
    try:
        with ChatGPTAccounts("modelSpell trial", state_dir=state_dir, storage=args.storage) as accounts:
            profile = choose_profile(accounts, args.profile_id)
            status = accounts.status(profile)
            record("L01_status", signed_in=status.signed_in, plan_access_granted=status.plan_access_granted,
                   credential_state=status.credential_state, storage=status.storage)
            print(f"profile id for --profile-id: {profile.id}")
            if not status.plan_access_granted:
                print("Signed in, but plan usage was not granted. Stopping.")
                return 1
            endpoint = Endpoint(kind="chatgpt_plan", profile=profile)
            models = list_models(endpoint)
            available = [entry.id for entry in models]
            model = args.model
            record("L02_catalog", listed=available, selected=model)
            if model is None and available and sys.stdin.isatty():
                model = input("Choose a listed model slug: ").strip()
            if model not in available:
                print("Pass an available catalog slug with --model.", file=sys.stderr)
                return 1
            result = complete(endpoint, model, "Reply with a short greeting.")
            record("L02_plain", transport=result.transport, finish=result.finish_reason, text_chars=len(result.text),
                   usage=None if result.usage is None else result.usage.total_tokens)
            tool_evidence = tool_round_trip(endpoint, model)
            record("L03_tool", **tool_evidence)
            streamed = []
            complete(endpoint, model, "Say hello in five words.", on_text=streamed.append)
            record("L04_callbacks", fragments=len(streamed))
            record("L04_stop", **stop_exercise(endpoint, model))
            if args.sign_out:
                outcome = accounts.sign_out(profile)
                record("L05_sign_out", local_cleared=outcome.local_cleared, restart_safe=outcome.restart_safe,
                       remote_confirmed=outcome.remote_confirmed, reason=outcome.reason)
                if not outcome.remote_confirmed:
                    print(f"Remote revocation was not confirmed; you can disconnect the app at {USAGE_SETTINGS_URL}")
            return 0 if tool_evidence.get("json_ok") and tool_evidence.get("second_turn_clean") else 1
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (ChatGPTAuthError, ChatGPTRequestError) as exc:
        record("error", type=type(exc).__name__, reason=exc.reason, code=exc.code, status=exc.status)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
