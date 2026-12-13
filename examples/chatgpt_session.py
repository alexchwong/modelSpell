"""Explicit session-only sign-in for an embedding app. No plan requests."""
import sys
from pathlib import Path

from modelspell import ModelSpellError
from modelspell.chatgpt import ChatGPTAccounts, ChatGPTAuthError

APP_NAME = "ModelSpell session example"


def main(state_dir: Path, selection: str) -> int:
    attempt = None
    try:
        with ChatGPTAccounts(APP_NAME, state_dir=state_dir, storage="session") as accounts:
            profiles = accounts.list_profiles()
            if selection == "--new" and not profiles:
                profile = None
            else:
                profile = next((item for item in profiles if item.id == selection), None)
                if profile is None:
                    print("Choose an existing registration ID or use --new with an empty state directory.")
                    for item in profiles:
                        if sys.stderr.isatty():
                            print(item.id, file=sys.stderr)
                    return 2
            attempt = accounts.start_sign_in(profile=profile)
            try:
                if not attempt.open_browser():
                    print("Could not open the browser. See the verification CLI for private handoff.")
                    return 2
                profile = attempt.wait()
                status = accounts.status(profile)
                print("Identity verified." if status.signed_in else "Identity is unavailable.")
                print("Plan access granted." if status.plan_access_granted else "Plan access is unavailable.")
                return 0 if status.signed_in else 1
            finally:
                attempt.cancel()
    except ChatGPTAuthError as exc:
        if exc.diagnostic in ("token_expired", "token_not_yet_valid"):
            print("Token time could not be verified. Check synchronization and compare Windows and Linux UTC on WSL2.")
        else:
            print("Sign-in could not be completed. Check the selected registration and try again.")
        offset = getattr(attempt, "clock_offset_seconds", None)
        if type(offset) is int and 5 < abs(offset) <= 3600:
            direction = "behind" if offset > 0 else "ahead of"
            magnitude = "one hour" if abs(offset) == 3600 else f"{abs(offset)} seconds"
            print(f"Linux appears at least {magnitude} {direction} the sign-in service.")
        return 1
    except (ModelSpellError, OSError, KeyboardInterrupt):
        print("Sign-in stopped. Check the private state directory and local setup.")
        return 1


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python examples/chatgpt_session.py ABSOLUTE_STATE_DIR --new|PROFILE_ID")
    raise SystemExit(main(Path(sys.argv[1]), sys.argv[2]))
