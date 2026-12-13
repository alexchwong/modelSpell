"""ChatGPT plan exercise: sign in, status, models, a plain turn, a tool round trip, Stop and sign-out.

Uses only modelSpell's public API (needs `modelSpell[chatgpt]`). It is the owner's live acceptance
helper (DEVEL.md, 0.4.2 L01–L06), not an agent: modelSpell never executes the tool; this script does,
for one read-only synthetic function. Inputs are synthetic. Local registration IDs and a manually
requested fallback URL are displayed only in a private interactive terminal.

    python examples/chatgpt_plan.py --state-dir ~/.config/modelspell-trial [--storage session]
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import sys
from pathlib import Path

import modelspell
from modelspell import (CancelHandle, Cancelled, ConnectError, Endpoint, Message, ModelSpellError,
                        RequestTimeout, ToolDefinition, ToolOutput, complete, complete_with_tools, list_models)
from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError, ChatGPTRequestError, USAGE_SETTINGS_URL

EVIDENCE = {"item-007": "blue", "item-008": "green"}  # synthetic, non-sensitive
READ_EVIDENCE = ToolDefinition("read_evidence", "Read the recorded colour of one synthetic item.", {
    "type": "object", "properties": {"item": {"type": "string", "description": "e.g. item-007"}},
    "required": ["item"], "additionalProperties": False})


def record(step: str, **fields) -> None:
    print(json.dumps({"step": step, **fields}, sort_keys=True), flush=True)


def choose_profile(accounts: ChatGPTAccounts, profile_id: str | None):
    profiles = accounts.list_profiles()
    if profile_id is not None:
        profile = next((profile for profile in profiles if profile.id == profile_id), None)
        if profile is None:
            raise ValueError("the requested profile was not found")
        return profile
    if profiles:
        raise ValueError("select an existing registration with --profile-id or use a fresh state directory")
    return None


def timing_fields(attempt):
    """Record only the public timing observations supported by the installed wheel."""
    fields = {}
    offset = getattr(attempt, "clock_offset_seconds", None)
    if type(offset) is int and -3600 <= offset <= 3600:
        fields["clock_offset_seconds"] = offset
    recheck = getattr(attempt, "time_recheck", None)
    if isinstance(recheck, str) and recheck in ("not_run", "waiting", "rechecked", "interrupted"):
        fields["time_recheck"] = recheck
    return fields


def private_terminal():
    return sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()


def finish_sign_in(attempt):
    record("sign_in", app=APP_NAME, phase="starting_browser")
    try:
        opened = attempt.open_browser()
        record("sign_in", phase="browser_opened" if opened else "browser_unavailable")
        if not opened:
            if not private_terminal():
                raise TrialOutcome("blocked", "browser_unavailable")
            print("Show the private sign-in URL here? [y/N] ", end="", file=sys.stderr, flush=True)
            if input().strip().lower() != "y":
                raise TrialOutcome("blocked", "browser_unavailable")
            print(attempt.authorization_url, file=sys.stderr, flush=True)
        record("sign_in", phase="waiting")
        return attempt.wait()
    finally:
        if attempt.state in ("pending", "received"):
            attempt.cancel()


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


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
        arguments = json.loads(call.arguments_json, object_pairs_hook=_unique_object)
    except ValueError:
        arguments = None
    if call.name != READ_EVIDENCE.name or arguments != {"item": requested_item}:
        return {"tool": "invalid_call", "calls": 1}
    evidence = {"colour": EVIDENCE[requested_item]}
    output = ToolOutput(call.id, json.dumps(evidence))
    final = complete_with_tools(endpoint, model, [*history, turn, output], tools=[READ_EVIDENCE])
    try:
        answer = json.loads(final.result.text, object_pairs_hook=_unique_object)
    except ValueError:
        answer = None
    return {"tool": "called", "calls": 1, "second_turn_clean": final.clean and not final.tool_calls,
            "json_ok": answer == {"item": requested_item, **evidence}}


def stop_exercise(endpoint: Endpoint, model: str) -> dict:
    handle, pieces = CancelHandle(), []

    def on_text(text: str) -> None:
        pieces.append(text)
        if len(pieces) == 1:
            handle.cancel()

    try:
        result = complete(endpoint, model, "Count slowly from one to two hundred, one number per line.",
                          on_text=on_text, cancel=handle)
    except Cancelled as exc:
        return {"stop": "cancelled", "sent": exc.sent, "partial_chars": len(exc.partial.text) if exc.partial else 0}
    return {"stop": "completed_before_cancel", "text_chars": len(result.text)}  # a race, not a cancellation pass


APP_NAME = "modelSpell trial"
STEPS = ("identity", "plan", "catalog", "plain", "tools", "stream", "stop")
IDENTITY_DETAILS = {
    "signing_keys_unavailable": "Check connectivity to the sign-in service.",
    "signing_key_or_signature_rejected": "Report the signing check to the maintainer.",
    "issuer_mismatch": "Report the issuer check to the maintainer.",
    "audience_mismatch": "Report whether this was a new or returning registration.",
    "authorized_party_mismatch": "Report the authorized-party check to the maintainer.",
    "nonce_invalid": "Start a fresh sign-in on the same registration.",
    "token_expired": "Compare UTC clocks before retrying.",
    "token_not_yet_valid": "The token appears early relative to Linux. The cause is uncertain. "
    "Check time synchronization and compare Windows and Linux UTC if using WSL2.",
    "token_invalid": "Report the validation failure to the maintainer.",
}
STORAGE_DETAILS = {
    "storage_dependencies_missing": "Install modelSpell[chatgpt] in the active environment.",
    "session_bus_unavailable": "Check the Linux user session and D-Bus.",
    "secret_service_unavailable": "Check that Linux Secret Service is running.",
    "collection_locked": "Unlock your Linux Secret Service collection.",
    "storage_unavailable": "Check Linux Secret Service access.",
}
BLOCKED = frozenset({
    "secure_storage_unavailable", "signed_out", "plan_permission_missing", "renewal_uncertain",
    "renewal_persist_failed", "renewal_temporarily_unavailable", "reauthorization_required",
    "incomplete_sign_out", "session_busy", "consent_denied", "sign_in_cancelled", "sign_in_expired",
    "sign_in_timeout", "not_eligible", "temporarily_unavailable", "usage_limit", "rate_limited",
})
FAILURES = frozenset({
    "identity_invalid", "identity_mismatch", "invalid_callback", "invalid_grant", "sign_in_finished",
    "discovery_invalid", "token_exchange_failed", "token_response_invalid", "state_write_failed",
    "unusable_record", "unauthorized", "authorization_context", "policy_restricted", "incomplete",
    "interrupted", "invalid_user", "route_not_supported", "unsupported_capability", "model_unavailable",
})
ACTIONS = {
    "secure_storage_unavailable": "Check secure storage or explicitly restart with --storage session for sign-in only.",
    "state_directory_missing": "Use the original private state directory.",
    "select_profile": "Pass the intended registration with --profile-id.",
    "unknown_profile": "Choose an ID listed for this app and storage mode.",
    "already_signed_in": "Use --verify-saved for an existing secure login.",
    "plan_permission_missing": "Request explicit plan consent through the owning app.",
    "incomplete_sign_out": "Finish sign-out before signing in again.",
    "renewal_uncertain": "Sign in again on the selected registration.",
    "renewal_persist_failed": "Check secure storage and sign in again.",
    "reauthorization_required": "Sign in again on the selected registration.",
    "signed_out": "Use --auth-only for the selected registration.",
    "browser_unavailable": "Start an interactive private terminal and retry.",
    "cancelled": "Start a fresh attempt when ready.",
    "transport_unavailable": "Check connectivity and service availability.",
    "dependencies_missing": "Install modelSpell[chatgpt] in the active environment.",
    "configuration": "Check the private state directory and local setup.",
    "empty_catalog": "No usable models are listed for this account.",
    "model_unlisted": "Choose an exact listed slug.",
}


class TrialOutcome(Exception):
    def __init__(self, outcome, reason):
        self.outcome, self.reason = outcome, reason


def safe_error(exc):
    if isinstance(exc, TrialOutcome):
        return exc.outcome, exc.reason, None
    if isinstance(exc, (ChatGPTAuthError, ChatGPTRequestError)):
        reason = exc.reason if isinstance(exc.reason, str) and exc.reason in BLOCKED | FAILURES else "operation_failed"
        details = {"identity_invalid": IDENTITY_DETAILS, "secure_storage_unavailable": STORAGE_DETAILS}
        diagnostic = getattr(exc, "diagnostic", None)
        diagnostic = diagnostic if isinstance(diagnostic, str) and diagnostic in details.get(reason, {}) else None
        transport = isinstance(exc, (ConnectError, RequestTimeout))
        return ("blocked" if reason in BLOCKED or transport else "failed"), reason, diagnostic
    if isinstance(exc, (Cancelled, KeyboardInterrupt, EOFError)):
        return "blocked", "cancelled", None
    if isinstance(exc, (ConnectError, RequestTimeout)):
        return "blocked", "transport_unavailable", None
    if isinstance(exc, modelspell.ConfigError):
        reason = "dependencies_missing" if str(exc).startswith("ChatGPT sign-in needs the optional dependencies:") else "configuration"
        return "blocked", reason, None
    return "failed", "operation_failed", None


def recovery_message(reason, diagnostic):
    detail = (IDENTITY_DETAILS | STORAGE_DETAILS).get(diagnostic)
    action = ACTIONS.get(reason, "" if detail else "Check this step and report the fixed reason if it persists.")
    return " ".join(filter(None, (detail, action)))


EXPECTED_ERRORS = (ModelSpellError, ValueError, OSError, EOFError, KeyboardInterrupt, TrialOutcome)


def show_profiles(accounts):
    if private_terminal():
        try:
            for profile in accounts.list_profiles():
                print(f"profile id for --profile-id: {profile.id}", file=sys.stderr, flush=True)
        except EXPECTED_ERRORS:
            pass  # preserve the original result


def auth_only(accounts, profile):
    if profile is not None:
        state = accounts.status(profile).credential_state
        if state in ("ready", "renewal_needed"):
            raise TrialOutcome("blocked", "already_signed_in")
        if state not in ("signed_out", "reauthorization_required", "renewal_uncertain"):
            raise TrialOutcome("blocked", "plan_permission_missing" if state == "identity_only" else state)
    return accounts.start_sign_in(profile=profile, label="Trial account" if profile is None else None)


def verify(args, mode, state_dir):
    exercise_inference = args.allow_inference
    scope = (STEPS if exercise_inference else STEPS[:2] if args.auth_only else STEPS[:3])
    steps = dict.fromkeys(STEPS, "not_run")
    active = "identity"
    outcome, reason, diagnostic = "passed", None, None
    attempt = None
    try:
        if args.verify_saved and (not Path(state_dir).is_dir() or not any(Path(state_dir).iterdir())):
            raise TrialOutcome("blocked", "state_directory_missing")
        with ChatGPTAccounts(APP_NAME, state_dir=state_dir, storage=args.storage) as accounts:
            profiles = accounts.list_profiles()
            profile = next((p for p in profiles if p.id == args.profile_id), None)
            if args.profile_id is not None and profile is None:
                raise TrialOutcome("blocked", "unknown_profile")
            if args.auth_only:
                try:
                    if profiles and profile is None:
                        raise TrialOutcome("blocked", "select_profile")
                    attempt = auth_only(accounts, profile)
                    profile = finish_sign_in(attempt)
                finally:
                    show_profiles(accounts)
            status = accounts.status(profile)
            record("L01_status", signed_in=status.signed_in, plan_access_granted=status.plan_access_granted,
                   credential_state=status.credential_state, storage=status.storage, local_status=args.verify_saved)
            if not status.signed_in:
                raise TrialOutcome("blocked", status.credential_state)
            steps[active] = "passed"
            active = "plan"
            if not status.plan_access_granted:
                raise TrialOutcome("blocked", "plan_permission_missing")
            steps[active] = "passed"
            if args.verify_saved:
                active = "catalog"
                endpoint = Endpoint(kind="chatgpt_plan", profile=profile)
                available = [entry.id for entry in list_models(endpoint)]
                record("L02_catalog", listed=available)
                if not available:
                    raise TrialOutcome("blocked", "empty_catalog")
                steps[active] = "passed"
                if exercise_inference:
                    active = "plain"
                    if args.model not in available:
                        raise TrialOutcome("blocked", "model_unlisted")
                    result = complete(endpoint, args.model, "Reply with a short greeting.")
                    if result.finish_reason != "stop" or result.truncated or not result.text.strip():
                        raise TrialOutcome("failed", "plain_invalid")
                    steps[active] = "passed"
                    active = "tools"
                    tool = tool_round_trip(endpoint, args.model)
                    if not (tool.get("json_ok") and tool.get("second_turn_clean")):
                        raise TrialOutcome("failed", "tool_invalid")
                    steps[active] = "passed"
                    active = "stream"
                    fragments = []
                    stream = complete(endpoint, args.model, "Say hello in five words.", on_text=fragments.append)
                    if stream.finish_reason != "stop" or stream.truncated or not any(s.strip() for s in fragments):
                        raise TrialOutcome("failed", "stream_invalid")
                    steps[active] = "passed"
                    active = "stop"
                    stopped = stop_exercise(endpoint, args.model)
                    if stopped["stop"] == "completed_before_cancel":
                        raise TrialOutcome("inconclusive", "completed_before_cancel")
                    if not stopped.get("sent") or not stopped.get("partial_chars"):
                        raise TrialOutcome("failed", "stop_without_text")
                    steps[active] = "passed"
    except EXPECTED_ERRORS as exc:
        outcome, reason, diagnostic = safe_error(exc)
        if getattr(exc, "partial", None) is not None and not isinstance(exc, Cancelled):
            outcome = "failed"
        steps[active] = outcome
        action_reason = "transport_unavailable" if isinstance(exc, (ConnectError, RequestTimeout)) else reason
        record("error", reason=reason, diagnostic=diagnostic, message=recovery_message(action_reason, diagnostic))
    record("summary", mode=mode, storage=args.storage, requested=scope, outcome=outcome,
           reason=reason, diagnostic=diagnostic, steps=steps, **timing_fields(attempt))
    return {"passed": 0, "failed": 1, "blocked": 3, "inconclusive": 3}[outcome]


class TrialParser(argparse.ArgumentParser):
    def error(self, message):
        super().error("invalid or conflicting options; see --help")


class Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            parser.error("repeat")
        setattr(namespace, self.dest, values)


def main() -> int:
    parser = TrialParser(description=__doc__.splitlines()[0], allow_abbrev=False,
                         epilog="Without a mode flag, selecting a model runs the full legacy inference exercise.")
    parser.add_argument("--state-dir", required=True, action=Once, help="private trial directory")
    parser.add_argument("--storage", choices=("secure", "session"), action=Once, help="credential storage (default: secure)")
    parser.add_argument("--profile-id", action=Once, help="select the intended existing registration")
    parser.add_argument("--model", action=Once, help="exact slug from the account catalog")
    parser.add_argument("--sign-out", action="store_true", help="sign out at the end of the legacy exercise")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--auth-only", action="store_true", help="sign in without catalog or inference")
    modes.add_argument("--verify-saved", action="store_true", help="check saved secure login without a browser")
    parser.add_argument("--allow-inference", action="store_true", help="opt in to inference with --verify-saved and --model")
    args = parser.parse_args()
    args.storage = args.storage or "secure"
    if (args.auth_only and (args.model is not None or args.sign_out or args.allow_inference)
            or args.allow_inference and not args.verify_saved
            or args.verify_saved and (not args.profile_id or args.storage != "secure" or args.sign_out
                                      or args.allow_inference != (args.model is not None) or args.model == "")):
        parser.error("invalid mode options")
    for name in ("OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        if os.environ.get(name):
            print(f"unset {name} first: this trial must not have an API-key billing path", file=sys.stderr)
            return 2
    mode = "auth_only" if args.auth_only else "verify_saved" if args.verify_saved else "legacy"
    record("environment", modelspell=modelspell.__version__, python=platform.python_version(),
           platform=sys.platform, storage=args.storage, mode=mode,
           action="sign_in" if args.auth_only else "catalog_and_inference" if args.allow_inference
           else "catalog" if args.verify_saved else "interactive_exercise")
    if mode != "legacy":
        return verify(args, mode, os.path.abspath(os.path.expanduser(args.state_dir)))
    return legacy(args)


def legacy(args):
    state_dir = os.path.abspath(os.path.expanduser(args.state_dir))
    attempt = None
    try:
        with ChatGPTAccounts(APP_NAME, state_dir=state_dir, storage=args.storage) as accounts:
            profile = choose_profile(accounts, args.profile_id)
            if profile is None or not accounts.status(profile).signed_in:
                attempt = accounts.start_sign_in(profile=profile, label="Trial account" if profile is None else None)
                profile = finish_sign_in(attempt)
            status = accounts.status(profile)
            record("L01_status", signed_in=status.signed_in, plan_access_granted=status.plan_access_granted,
                   credential_state=status.credential_state, storage=status.storage, **timing_fields(attempt))
            attempt = None
            if private_terminal():
                print(f"profile id for --profile-id: {profile.id}", file=sys.stderr)
            if not status.plan_access_granted:
                print("Signed in, but plan usage was not granted. Stopping.")
                return 1
            endpoint = Endpoint(kind="chatgpt_plan", profile=profile)
            models = list_models(endpoint)
            available = [entry.id for entry in models]
            model = args.model
            record("L02_catalog", listed=available, selected=model if model in available else None)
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
    except EXPECTED_ERRORS as exc:
        _, reason, diagnostic = safe_error(exc)
        record("error", reason=reason, diagnostic=diagnostic, message=recovery_message(reason, diagnostic),
               **timing_fields(attempt))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
