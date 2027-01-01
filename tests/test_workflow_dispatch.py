import os
import subprocess
import textwrap
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts import live_inputs


@pytest.mark.parametrize("step_name", ["Detect season", "Detect current slate"])
@pytest.mark.parametrize(("month", "week"), [(1, 18), (2, 22)])
def test_workflow_detection_keeps_previous_season(
    tmp_path, monkeypatch, capsys, step_name, month, week,
):
    workflow = Path(".github/workflows/collect.yml").read_text()
    step = workflow.split(f"      - name: {step_name}\n", 1)[1].split("\n      - ", 1)[0]
    script = textwrap.dedent(step.split("        run: |\n", 1)[1])
    python = script.split('<<\'PY\' >> "$GITHUB_OUTPUT"\n', 1)[1].rsplit("\nPY", 1)[0]
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("REQUESTED_CUTOFF", raising=False)
    now = datetime(2027, month, 1, 17, tzinfo=timezone.utc)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(live_inputs, "datetime", FrozenDatetime)
    monkeypatch.setattr(live_inputs, "http_json", lambda _: {
        "season": {"year": 2027}, "week": {"number": 1}, "events": [],
    })
    exec(python, {})
    output = capsys.readouterr().out.splitlines()
    assert "season=2026" in output
    if step_name == "Detect current slate":
        assert f"week={week}" in output
        assert f"cutoff={week - 1}" in output


@pytest.mark.parametrize(
    ("token", "response", "exit_code", "message", "called"),
    [
        ("", "", 0, "::warning::No cross-repository token", False),
        ("token", "", 0, "", True),
        ("token", "HTTP 403", 0, "::warning::Cross-sport dispatch", True),
        ("token", "HTTP 404", 0, "::warning::Cross-sport dispatch", True),
        ("token", "HTTP 500", 1, "::error::Cross-sport dispatch", True),
    ],
)
def test_cross_sport_dispatch(tmp_path, token, response, exit_code, message, called):
    workflow = Path(".github/workflows/collect.yml").read_text()
    step = workflow.split("      - name: Notify cross-sport builder\n", 1)[1]
    script = textwrap.dedent(step.split("        run: |\n", 1)[1].split("\n      - ", 1)[0])
    gh = tmp_path / "gh"
    gh.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" > "$CALL_LOG"\n'
        'if [ -n "$RESPONSE" ]; then echo "$RESPONSE" >&2; exit 1; fi\n'
    )
    gh.chmod(0o755)
    log = tmp_path / "call"
    result = subprocess.run(
        ["bash", "-e", "-c", script],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
            "GH_TOKEN": token,
            "RESPONSE": response,
            "CALL_LOG": str(log),
        },
    )
    assert result.returncode == exit_code
    assert message in result.stdout
    assert log.exists() == called
    if called:
        assert log.read_text().splitlines() == [
            "api",
            "--method",
            "POST",
            "repos/eookodik/Cross-Sport-Parlay-Builder/dispatches",
            "-f",
            "event_type=model-updated",
        ]
