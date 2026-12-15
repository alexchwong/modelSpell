"""Offline release workflow policy and shell syntax regression checks."""
from pathlib import Path
import re
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def test_release_builds_without_manual_gate_assets():
    workflow = (ROOT / ".github/workflows/release.yml").read_text()
    assert "scripts/build_release.py --smoke --output-dir candidate" in workflow
    assert "provider-gate.json" not in workflow
    assert "--publication-check" not in workflow
    assert "gh release create" in workflow
    assert "gh release edit" in workflow
    assert "sha256sum --check" in workflow
    assert "contents: write" in workflow
    assert "group: modelspell-release" in workflow
    assert "needs: tests" in workflow
    assert "2>/dev/null || true" not in workflow.split("Require version bump")[0]


def test_ci_explicitly_excludes_live_tests():
    workflow = (ROOT / ".github/workflows/tests.yml").read_text()
    assert '.venv/bin/python -m pytest -m "not live"' in workflow
    assert "workflow_call:" in workflow
    assert '["3.10", "3.13"]' in workflow


def test_release_shell_blocks_parse():
    workflow = (ROOT / ".github/workflows/release.yml").read_text()
    for block in workflow.split("        run: |\n")[1:]:
        lines = []
        for line in block.splitlines():
            if line and not line.startswith("          "):
                break
            lines.append(line[10:])
        # GitHub expressions are substituted before the runner invokes bash.
        script = re.sub(r"\$\{\{.*?\}\}", "test-value", "\n".join(lines))
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)

def test_ci_requires_chatgpt_extra_on_linux_and_keeps_base_checks():
    workflow = (ROOT / ".github/workflows/tests.yml").read_text()
    assert "extras='dev,chatgpt'" in workflow and "extras='dev'" in workflow
    assert "MODELSPELL_REQUIRE_CHATGPT_EXTRA: ${{ runner.os == 'Linux' && '1' || '' }}" in workflow
    assert "build_release.py --smoke --smoke-extra" in workflow
    assert "else .venv/bin/python scripts/build_release.py --smoke; fi" in workflow
    for name in ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "secrets."):
        assert name not in workflow
    for block in workflow.split("        run: |\n")[1:]:
        lines = []
        for line in block.splitlines():
            if line and not line.startswith("          "):
                break
            lines.append(line[10:])
        script = re.sub(r"\$\{\{.*?\}\}", "test-value", "\n".join(lines))
        subprocess.run(["bash", "-n"], input=script, text=True, check=True)


def test_browser_step_only_runs_for_pr_and_devel():
    from types import SimpleNamespace

    workflow = (ROOT / ".github/workflows/tests.yml").read_text()
    (step,) = [s for s in workflow.split("      - name: ") if "scripts/check_chatgpt_browser.py" in s]
    condition, run = step.split("        run: |", 1)
    expression = " ".join(condition.split("if: >-", 1)[1].split()).replace("&&", "and").replace("||", "or")
    assert "requirements-chatgpt-browser.txt" in run and "playwright install --with-deps --no-shell chromium" in run
    assert "continue-on-error" not in step
    for event, ref, eligible in [
        ("pull_request", "refs/pull/1/merge", True), ("push", "refs/heads/devel", True),
        ("push", "refs/heads/main", False), ("workflow_dispatch", "refs/heads/main", False),
        ("workflow_call", "refs/heads/main", False), ("push", "refs/heads/docs/example", False),
    ]:
        for os, python in [("ubuntu-latest", "3.13"), ("ubuntu-latest", "3.10"),
                           ("macos-15-intel", "3.10"), ("macos-15", "3.13")]:
            context = {"matrix": SimpleNamespace(os=os, python=python),
                       "github": SimpleNamespace(event_name=event, ref=ref)}
            assert eval(expression, {"__builtins__": {}}, context) is (eligible and os == "ubuntu-latest" and python == "3.13")
