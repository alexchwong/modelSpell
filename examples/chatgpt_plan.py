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
import multiprocessing
import os
import platform
import sys
from pathlib import Path

import modelspell
from modelspell import (CancelHandle, Cancelled, ConnectError, Endpoint, Message, ModelSpellError,
                        RequestTimeout, ToolDefinition, ToolOutput, complete, complete_with_tools, list_models)
from modelspell.chatgpt import (ChatGPTAccounts, ChatGPTAuthError, ChatGPTRequestError, USAGE_SETTINGS_URL,
                                account_guidance, check_secure_storage, connection_info, resolve_storage, storage_options)

EVIDENCE = {"item-007": "blue", "item-008": "green"}  # synthetic, non-sensitive
READ_EVIDENCE = ToolDefinition("read_evidence", "Read the recorded colour of one synthetic item.", {
    "type": "object", "properties": {"item": {"type": "string", "description": "e.g. item-007"}},
    "required": ["item"], "additionalProperties": False})


def record(step: str, **fields) -> None:
    print(json.dumps({"step": step, **fields}, sort_keys=True), flush=True)


def choose_profile(accounts: ChatGPTAccounts, profile_id: str | None):
    if profile_id is not None:
        try:
            return accounts.resolve_profile(profile_id)
        except modelspell.ConfigError:
            raise ValueError("the requested profile identifier is invalid") from None
    if "sign_in" not in account_guidance(profile_count=len(accounts.list_profiles())).actions:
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
BLOCKED = frozenset({
    "secure_storage_unavailable", "file_storage_unavailable", "signed_out", "plan_permission_missing", "renewal_uncertain",
    "renewal_persist_failed", "renewal_temporarily_unavailable", "reauthorization_required",
    "storage_choice_required", "unknown_profile", "incomplete_sign_out", "session_busy", "consent_denied", "sign_in_cancelled", "sign_in_expired",
    "sign_in_timeout", "not_eligible", "temporarily_unavailable", "usage_limit", "rate_limited",
})
ACTIONS = {
    "storage_choice_required": "Pass --storage file, --storage secure or --storage session.",
    "persistent_storage_required": "Saved verification requires file or secure storage.",
    "state_directory_missing": "Use the original private state directory.",
    "select_profile": "Pass the intended registration with --profile-id.",
    "already_signed_in": "Use --verify-saved for an existing persistent login.",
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
    outcome, reason, diagnostic = _classify_error(exc)
    if getattr(exc, "partial", None) is not None and not isinstance(exc, Cancelled):
        outcome = "failed"
    return outcome, reason, diagnostic


def _classify_error(exc):
    if isinstance(exc, TrialOutcome):
        return exc.outcome, exc.reason, None
    if isinstance(exc, (ChatGPTAuthError, ChatGPTRequestError)):
        guidance = account_guidance(error=exc)
        reason, diagnostic = guidance.reason, guidance.diagnostic
        transport = isinstance(exc, (ConnectError, RequestTimeout))
        return ("blocked" if reason in BLOCKED or transport else "failed"), reason, diagnostic
    if isinstance(exc, (Cancelled, KeyboardInterrupt, EOFError)):
        return "blocked", "cancelled", None
    if isinstance(exc, (ConnectError, RequestTimeout)):
        return "blocked", "transport_unavailable", None
    if isinstance(exc, modelspell.ConfigError):
        guidance = account_guidance(error=exc)
        return "blocked", guidance.reason, guidance.diagnostic
    return "failed", "operation_failed", None


def recovery_message(reason, diagnostic):
    if reason in ACTIONS:
        return ACTIONS[reason]
    return account_guidance(error=ChatGPTAuthError(reason=reason, diagnostic=diagnostic)).message


EXPECTED_ERRORS = (ModelSpellError, ValueError, OSError, EOFError, KeyboardInterrupt, TrialOutcome)


def show_profiles(accounts, profile_id=None):
    if private_terminal():
        try:
            profiles = (accounts.resolve_profile(profile_id),) if profile_id is not None else accounts.list_profiles()
            for profile in profiles:
                print(f"profile id for --profile-id: {profile.id}", file=sys.stderr, flush=True)
        except EXPECTED_ERRORS:
            pass  # preserve the original result


def start_trial_sign_in(accounts, profile, *, reuse_signed_in=False):
    if profile is not None:
        status = accounts.status(profile)
        guidance = account_guidance(status=status)
        if reuse_signed_in and status.signed_in:
            return None
        if "list_models" in guidance.actions:
            raise TrialOutcome("blocked", "already_signed_in")
        if "reauthorize" not in guidance.actions:
            reason = "plan_permission_missing" if "grant_access" in guidance.actions else guidance.reason
            raise TrialOutcome("blocked", reason)
    return accounts.start_sign_in(profile=profile, label="Trial account" if profile is None else None)


def verify(args, mode, state_dir):
    exercise_inference = args.allow_inference
    scope = (STEPS if exercise_inference else STEPS[:2] if args.auth_only else STEPS[:3])
    steps = dict.fromkeys(STEPS, "not_run")
    active = "identity"
    outcome, reason, diagnostic = "passed", None, None
    attempt = None
    try:
        prepare_trial(args, mode, state_dir)
        with ChatGPTAccounts(APP_NAME, state_dir=state_dir, storage=args.storage) as accounts:
            profile = None
            if args.profile_id is not None:
                profile = accounts.resolve_profile(args.profile_id)
            if args.auth_only:
                try:
                    if profile is None and accounts.list_profiles():
                        raise TrialOutcome("blocked", "select_profile")
                    attempt = start_trial_sign_in(accounts, profile)
                    profile = finish_sign_in(attempt)
                finally:
                    show_profiles(accounts, args.profile_id)
            status = accounts.status(profile)
            record("L01_status", signed_in=status.signed_in, plan_access_granted=status.plan_access_granted,
                   credential_state=status.credential_state, storage=status.storage, local_status=args.verify_saved)
            if not status.signed_in:
                raise TrialOutcome("blocked", status.credential_state)
            steps[active] = "passed"
            active = "plan"
            if "list_models" not in account_guidance(status=status).actions:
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
        steps[active] = outcome
        action_reason = "transport_unavailable" if isinstance(exc, (ConnectError, RequestTimeout)) else reason
        record("error", reason=reason, diagnostic=diagnostic, message=recovery_message(action_reason, diagnostic))
    record("summary", mode=mode, storage=args.storage, requested=scope, outcome=outcome,
           reason=reason, diagnostic=diagnostic, steps=steps, **timing_fields(attempt))
    return {"passed": 0, "failed": 1, "blocked": 3, "inconclusive": 3}[outcome]


CHECKS = ("stream", "stop", "tools", "login_restart", "model_restart", "logout_restart",
          "remote_revocation", "subscription_inference", "native_linux", "secure_storage")
PHASE_CHECK = {"login": "login_restart", "exercise": "login_restart", "logout": "logout_restart"}


def representatives(entries):
    # A product name is not a model capability. Preserve catalog order.
    return list(dict.fromkeys(entry.id for entry in entries if entry.id.strip()))[:2]


def exercise_models(endpoint, models, steps):
    primary = models[0]
    turns = []
    for model in models:
        streaming = model == primary
        fragments = []
        try:
            result = complete(endpoint, model, "Say hello in five words.",
                              on_text=fragments.append if streaming else None)
            valid = result.finish_reason == "stop" and not result.truncated and bool(result.text.strip())
            turns.append("passed" if valid else "failed")
            if streaming:
                steps["stream"] = "passed" if valid and any(t.strip() for t in fragments) else "failed"
                record("L04_callbacks", fragments=len(fragments))
        except EXPECTED_ERRORS as exc:
            outcome, reason, _ = safe_error(exc)
            record("error", model=model, reason=reason)
            turns.append(outcome)
            if streaming:
                steps["stream"] = outcome
    steps["subscription_inference"] = next(
        (status for status in ("failed", "blocked", "inconclusive") if status in turns), "passed")
    for name, exercise in (("stop", stop_exercise), ("tools", tool_round_trip)):
        try:
            evidence = exercise(endpoint, primary)
            if name == "stop":
                if evidence["stop"] == "completed_before_cancel":
                    steps[name] = "inconclusive"
                    continue
                valid = evidence.get("sent") and evidence.get("partial_chars")
            else:
                valid = evidence.get("json_ok") and evidence.get("second_turn_clean")
            steps[name] = "passed" if valid else "failed"
        except EXPECTED_ERRORS as exc:
            steps[name], reason, _ = safe_error(exc)
            record("error", check=name, reason=reason)
    return dict(zip(models, turns))


def trial_phase(phase, directory, storage, state, pipe):
    """Run in a fresh interpreter. Keep identifiers on the private parent pipe."""
    steps = state["steps"]
    active = PHASE_CHECK[phase]
    try:
        with ChatGPTAccounts(APP_NAME, state_dir=directory, storage=storage) as accounts:
            if phase == "login":
                # spawn redirects stdin to /dev/null. Restore only the original private
                # terminal for the existing browser-launch fallback during login.
                terminal = state.pop("terminal", None)
                if terminal is not None:
                    sys.stdin = os.fdopen(terminal.detach())
                profile = finish_sign_in(start_trial_sign_in(accounts, choose_profile(accounts, None)))
                state["id"] = profile.id
                status = accounts.status(profile)
                if not status.plan_access_granted or status.storage != storage:
                    raise TrialOutcome("blocked", "plan_permission_missing")
                active = "subscription_inference"
                models = representatives(list_models(Endpoint(kind="chatgpt_plan", profile=profile)))
                state["models"] = models
                record("L02_catalog", selected=models)
                if not models:
                    raise TrialOutcome("blocked", "empty_catalog")
                active = "model_restart"
                saved = accounts.save_connection(profile, models[0])
                if not saved.preference_updated:
                    raise TrialOutcome("failed", "selection_not_saved")
                state["reference"] = saved.reference
                return

            profile = accounts.resolve_profile(state["id"])
            if phase == "logout":
                status = accounts.status(profile)
                clean = (state.get("cleared") and not status.signed_in and status.credential_state == "signed_out")
                ref = connection_info(APP_NAME, state_dir=directory).saved
                if ref:
                    try:
                        clean = clean and accounts.restore_connection(ref) is None
                    except ChatGPTAuthError as exc:
                        clean = clean and exc.reason == "signed_out"
                steps[active] = "passed" if clean else "failed"
                return

            try:
                status = accounts.status(profile)
                if not status.signed_in or not status.plan_access_granted or status.storage != storage:
                    raise TrialOutcome("failed", "login_not_restored")
                steps[active] = "passed"
                active = "model_restart"
                if "reference" in state:
                    try:
                        restored = accounts.restore_connection(state["reference"])
                        selected = state["models"][0]
                        if not restored or restored.reference.model != selected:
                            raise TrialOutcome("failed", "model_not_restored")
                        profile = restored.profile
                        steps[active] = "passed"
                    except EXPECTED_ERRORS as exc:
                        steps[active], reason, _ = safe_error(exc)
                        record("error", check=active, reason=reason)
                if state.get("models"):
                    endpoint = Endpoint(kind="chatgpt_plan", profile=profile)
                    state["results"] = exercise_models(endpoint, state["models"], steps)
            finally:
                try:
                    result = accounts.sign_out(profile)
                    state["cleared"] = result.local_cleared and result.restart_safe
                    steps["remote_revocation"] = "passed" if result.remote_confirmed else "inconclusive"
                    record("L05_sign_out", local_cleared=result.local_cleared, restart_safe=result.restart_safe,
                           remote_confirmed=result.remote_confirmed)
                except EXPECTED_ERRORS as exc:
                    steps["remote_revocation"], reason, _ = safe_error(exc)
                    record("error", check="sign_out", reason=reason)
    except EXPECTED_ERRORS as exc:
        steps[active], reason, diagnostic = safe_error(exc)
        record("error", check=active, reason=reason, diagnostic=diagnostic)
    finally:
        pipe.send(state)
        pipe.close()


def run_phase(phase, directory, storage, state):
    ctx = multiprocessing.get_context("spawn")
    if phase == "login" and private_terminal():
        from multiprocessing.reduction import DupFd
        state = dict(state, terminal=DupFd(sys.stdin.fileno()))
    reader, writer = ctx.Pipe(duplex=False)
    with reader, writer:
        child = ctx.Process(target=trial_phase, args=(phase, directory, storage, state, writer))
        child.start()
        writer.close()
        try:
            result = reader.recv()
        finally:
            child.join()
        if child.exitcode:
            raise TrialOutcome("failed", "child_failed")
        return result


def verify_all(args):
    directory = Path(args.state_dir).expanduser().absolute()
    state = {"steps": dict.fromkeys(CHECKS, "not_run")}
    secure = args.storage == "secure"
    active = "secure_storage" if secure else "login_restart"
    native = sys.platform == "linux" and "microsoft" not in platform.release().lower() and not os.getenv("WSL_INTEROP")
    try:
        if directory.exists() and (not directory.is_dir() or any(directory.iterdir())):
            raise TrialOutcome("blocked", "fresh_directory_required")
        prepare_trial(args, "verify_all", str(directory))
        for phase in ("login", "exercise", "logout"):
            active = PHASE_CHECK[phase]
            state = run_phase(phase, directory, args.storage, state)
            if "id" not in state:
                break
    except EXPECTED_ERRORS as exc:
        outcome, reason, diagnostic = safe_error(exc)
        record("error", reason=reason, diagnostic=diagnostic)
        state["steps"][active] = outcome
    steps = state["steps"]

    def aggregate(names):
        values = [steps[name] for name in names]
        return next((v for v in ("failed", "blocked", "inconclusive") if v in values),
                    "blocked" if "not_run" in values else "passed")

    if secure and steps["secure_storage"] == "not_run":
        steps["secure_storage"] = aggregate(CHECKS[3:6])
    outcome = aggregate(CHECKS[:8] + (("secure_storage",) if secure else ()))
    if native:
        steps["native_linux"] = outcome
    for n, (name, value) in enumerate(steps.items(), 1):
        print(f"R{n:<2} {name:<20} {value.upper()}", file=sys.stderr)
    results = state.get("results", {})
    additional = list(results.values())[1] if len(results) == 2 else "not_run"
    print(f"    additional_model     {additional.upper()}", file=sys.stderr)
    record("summary", mode="verify_all", storage=args.storage, outcome=outcome, steps=steps,
           model_results=results, additional_model=additional)
    return 0 if outcome == "passed" else 1 if outcome == "failed" else 3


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
    options = {option.id: option for option in storage_options()}
    parser.add_argument("--storage", choices=tuple(options), action=Once,
                        help="file for fresh state, recorded mode for an exact profile. Mixed or empty initialized "
                             "state requires a choice. secure requires Linux Secret Service.")
    parser.add_argument("--profile-id", action=Once, help="select the intended existing registration")
    parser.add_argument("--model", action=Once, help="exact slug from the account catalog")
    parser.add_argument("--sign-out", action="store_true", help="sign out after legacy or --verify-all exercise")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--auth-only", action="store_true", help="sign in without catalog or inference")
    modes.add_argument("--verify-saved", action="store_true", help="check saved persistent login without a browser")
    modes.add_argument("--verify-all", action="store_true", help="fresh persistent trial with restart and logout checks")
    parser.add_argument("--allow-inference", action="store_true", help="authorize verification inference")
    args = parser.parse_args()
    if (args.auth_only and (args.model is not None or args.sign_out or args.allow_inference)
            or args.verify_all and (not args.sign_out or not args.allow_inference or args.storage not in ("file", "secure")
                                    or args.profile_id is not None or args.model is not None)
            or args.allow_inference and not (args.verify_saved or args.verify_all)
            or args.verify_saved and (not args.profile_id or (args.storage is not None and not options[args.storage].persistent)
                                      or args.sign_out
                                      or args.allow_inference != (args.model is not None) or args.model == "")):
        parser.error("invalid mode options")
    for name in ("OPENAI_API_KEY", "OPENROUTER_API_KEY"):
        if os.environ.get(name):
            print(f"unset {name} first: this trial must not have an API-key billing path", file=sys.stderr)
            return 2
    if args.verify_all:
        return verify_all(args)
    mode = "auth_only" if args.auth_only else "verify_saved" if args.verify_saved else "legacy"
    if mode != "legacy":
        return verify(args, mode, os.path.abspath(os.path.expanduser(args.state_dir)))
    return legacy(args)


def prepare_trial(args, mode, state_dir):
    if args.verify_saved and (not Path(state_dir).is_dir() or not any(Path(state_dir).iterdir())):
        raise TrialOutcome("blocked", "state_directory_missing")
    args.storage = resolve_storage(APP_NAME, state_dir=state_dir, storage=args.storage, profile_id=args.profile_id)
    option = next(option for option in storage_options() if option.id == args.storage)
    if args.verify_saved and not option.persistent:
        raise TrialOutcome("blocked", "persistent_storage_required")
    if args.storage == "secure":
        check_secure_storage()
    record("environment", modelspell=modelspell.__version__, python=platform.python_version(),
           platform=sys.platform, storage=args.storage, mode=mode,
           action="sign_in" if args.auth_only else "catalog_and_inference" if args.allow_inference
           else "catalog" if args.verify_saved else "interactive_exercise")
    if mode != "verify_saved" and option.recommended:
        print(option.disclosure, file=sys.stderr, flush=True)


def legacy(args):
    state_dir = os.path.abspath(os.path.expanduser(args.state_dir))
    attempt = None
    try:
        prepare_trial(args, "legacy", state_dir)
        with ChatGPTAccounts(APP_NAME, state_dir=state_dir, storage=args.storage) as accounts:
            profile = choose_profile(accounts, args.profile_id)
            attempt = start_trial_sign_in(accounts, profile, reuse_signed_in=True)
            if attempt is not None:
                profile = finish_sign_in(attempt)
            status = accounts.status(profile)
            record("L01_status", signed_in=status.signed_in, plan_access_granted=status.plan_access_granted,
                   credential_state=status.credential_state, storage=status.storage, **timing_fields(attempt))
            attempt = None
            if private_terminal():
                print(f"profile id for --profile-id: {profile.id}", file=sys.stderr)
            if "list_models" not in account_guidance(status=status).actions:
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
