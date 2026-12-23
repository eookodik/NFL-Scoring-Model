import os
import subprocess
import textwrap
from pathlib import Path

import pytest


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
