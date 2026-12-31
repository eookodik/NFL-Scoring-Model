import csv
import io
import json
from datetime import datetime, timezone
from decimal import Decimal

import grade_nfl as grading


def snapshot(decision="LEAN", line=41.5, notes="None", generated="2026-12-13T17:00:00Z"):
    slate = {
        "season": 2026, "week": 14, "generated_at": generated,
        "games": [{"away_team": "LA", "home_team": "SF",
                   "kickoff": "2026-12-13T21:25:00Z",
                   "decision": decision, "buy_down_over": line}],
    }
    readme = (
        "## Full Week Slate Breakdown\n"
        "| Matchup | Buy-Down Over | Decision | Guardrail / Notes |\n"
        "|---|---|---|---|\n"
        f"| LA @ SF | {line} | {decision} | {notes} |\n"
    )
    return json.dumps(slate), readme


def test_pregame_decisions_and_lock_handling():
    published = grading.timestamp("2026-12-13T17:01:00Z")
    pick = list(grading.slate_decisions(*snapshot(), published, "test"))[0]
    assert pick.key == (datetime(2026, 12, 13).date(), "LAR", "SF")
    assert pick.line == Decimal("41.5")
    assert list(grading.slate_decisions(*snapshot("PASS", None, "GAME_LOCK"), published, "test")) == []
    assert list(grading.slate_decisions(
        *snapshot(), grading.timestamp("2026-12-13T21:25:00Z"), "test"
    )) == []
    assert list(grading.slate_decisions(*snapshot("PASS", None), published, "test"))[0].tier == "PASS"


def test_compact_scored_readme_preserves_grading_and_withdrawals():
    text, _ = snapshot()
    published = grading.timestamp("2026-12-13T17:01:00Z")
    def readme(tier, line, notes):
        return ("## Full Week Slate Breakdown\n"
                "| Matchup | Buy-3 | Tier | Notes |\n"
                "|---|---|---|---|\n"
                f"| LA @ SF | {line} | {tier} | {notes} |\n")
    pick = next(grading.slate_decisions(text, readme("STRONG LEAN (72.4)", "41.5", "Edge supports scoring"),
                                       published, "test"))
    assert pick.tier == "STRONG LEAN" and pick.line == Decimal("41.5")
    withdrawn = next(grading.slate_decisions(text, readme("PASS (54.0)", "N/A", "Weak composite"),
                                            published, "test"))
    assert withdrawn.tier == "PASS" and withdrawn.line is None
    assert list(grading.slate_decisions(
        text, readme("PASS (72.4)", "41.5", "Already started; retained solely for historical tracking"),
        published, "test")) == []


def test_recorded_csv_includes_retrospective_picks_with_real_publication_time():
    text = ("matchup,kickoff_et,market_total,rating\n"
            "JAX-CHI,2026-12-06 13:00,42.5,PLAY\n"
            "DAL-SEA,2026-12-07 20:15,51.5,LEAN\n")
    rows = list(grading.recorded_csv(text, grading.timestamp("2026-12-08T00:20:41Z"), "csv"))
    assert len(rows) == 2
    assert rows[0].tier == "PLAY"
    assert rows[0].line == Decimal("39.5")
    assert rows[0].observed > rows[0].kickoff
    assert rows[1].line == Decimal("48.5")
    assert rows[1].away == "DAL"


def test_espn_finals_and_grading():
    pick = list(grading.slate_decisions(*snapshot(), grading.timestamp("2026-12-13T17:01:00Z"), "test"))[0]

    def event(status, away, home):
        return {"date": "2026-12-13T21:25Z", "competitions": [{
            "status": {"type": status},
            "competitors": [
                {"homeAway": "away", "team": {"abbreviation": "LAR"}, "score": str(away)},
                {"homeAway": "home", "team": {"abbreviation": "SF"}, "score": str(home)},
            ],
        }]}

    final = {"completed": True, "name": "STATUS_FINAL"}
    scores = grading.event_scores({"events": [event(final, 21, 21)]})
    assert grading.grade(pick, scores[pick.key]) == "WIN"
    assert grading.grade(pick, (20, 21)) == "LOSS"
    assert grading.grade(pick, None) == "PENDING"
    assert grading.event_scores({"events": [event({"completed": True, "name": "STATUS_CANCELED"}, 0, 0)]}) == {}
    push = grading.Decision(**{**pick.__dict__, "line": Decimal("42"), "side": "UNDER"})
    assert grading.grade(push, (21, 21)) == "PUSH"
    assert grading.grade(push, (20, 21)) == "WIN"
    assert grading.grade(push, (21, 22)) == "LOSS"


def test_report_excludes_pushes_and_pending_from_win_rate():
    rows = [
        {"season": 2026, "week": 14, "date": "2026-12-13", "tier": "LEAN",
         "matchup": "LA @ SF", "side": "OVER", "line": "42", "score": "21-21",
         "total": 42, "result": result}
        for result in ("WIN", "LOSS", "PUSH", "PENDING")
    ]
    report = grading.render(rows, 2026, 14, datetime(2026, 12, 14, tzinfo=timezone.utc))
    assert "| LEAN | 1 | 1 | 1 | 1 | 50.0% |" in report
    assert "## Last Slate (2026-12-13)" in report
    assert "Pending verification" in report


def test_ledger_round_trip():
    pick = list(grading.slate_decisions(*snapshot(), grading.timestamp("2026-12-13T17:01:00Z"), "test"))[0]
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=grading.FIELDS)
    writer.writeheader()
    writer.writerow(grading.record(pick, {}))
    assert list(grading.ledger_csv(output.getvalue())) == [pick]


def test_retrospective_ledger_round_trip_and_pregame_provenance():
    text = "matchup,kickoff_et,market_total,rating\nJAX-CHI,2026-12-06 13:00,42.5,STRONG LEAN\n"
    pick = next(grading.recorded_csv(text, grading.timestamp("2026-12-08T00:20:41Z"),
                                    "abc:predictions/week13_recorded.csv"))
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=grading.FIELDS)
    writer.writeheader()
    writer.writerow(grading.record(pick, {}))
    assert list(grading.ledger_csv(output.getvalue())) == [pick]
    invalid = output.getvalue().replace("abc:predictions/week13_recorded.csv", "abc:results/README.md")
    import pytest
    with pytest.raises(ValueError, match="Invalid settled ledger provenance"):
        list(grading.ledger_csv(invalid))


def test_historical_and_cumulative_report_includes_week_13_through_current_season():
    rows = [
        {"season": season, "week": week, "date": date, "tier": tier,
         "matchup": matchup, "side": "OVER", "line": "40.5", "score": "21-21",
         "total": 42, "result": result}
        for season, week, date, tier, matchup, result in [
            (2026, 12, "2026-11-29", "LEAN", "A @ B", "WIN"),
            (2026, 13, "2026-12-06", "PLAY", "C @ D", "WIN"),
            (2026, 14, "2026-12-13", "STRONG LEAN", "E @ F", "LOSS"),
            (2026, 15, "2026-12-20", "LEAN", "G @ H", "WIN"),
            (2025, 13, "2025-12-07", "PLAY", "I @ J", "WIN"),
        ]
    ]
    report = grading.render(rows, 2026, 15, datetime(2026, 12, 21, tzinfo=timezone.utc))
    historical = report.split("## Week 13–14 Historical")[1].split("## Season-to-Date")[0]
    season = report.split("## Season-to-Date (Week 13+, 2026)")[1]
    assert "| PLAY | 1 | 0 | 0 | 0 | 100.0% |" in historical
    assert "| STRONG LEAN | 0 | 1 | 0 | 0 | 0.0% |" in historical
    assert "C @ D" in historical and "E @ F" in historical
    assert "G @ H" not in historical and "I @ J" not in historical
    assert "| LEAN | 1 | 0 | 0 | 0 | 100.0% |" in season
    assert "| PLAY | 1 | 0 | 0 | 0 | 100.0% |" in season


def test_reconstruction_keeps_final_pregame_decision(monkeypatch, tmp_path):
    history = (
        "COMMIT first 2026-12-13T17:01:00+00:00\nresults/README.md\n"
        "COMMIT second 2026-12-13T18:01:00+00:00\nresults/README.md\n"
        "COMMIT third 2026-12-13T22:01:00+00:00\nresults/README.md\n"
    )
    snapshots = {
        "first": snapshot("TOP PRIORITY", 40.5),
        "second": snapshot("PASS", None, generated="2026-12-13T18:00:00Z"),
        "third": snapshot("LEAN", 39.5, generated="2026-12-13T22:00:00Z"),
    }

    def fake_git(*args, **kwargs):
        return "false\n" if args[0] == "rev-parse" else history

    def fake_file(commit, path):
        return snapshots[commit][0 if path.endswith(".json") else 1]

    monkeypatch.setattr(grading, "git", fake_git)
    monkeypatch.setattr(grading, "git_file", fake_file)
    monkeypatch.setattr(grading, "LEDGER", tmp_path / "ledger.csv")
    assert grading.reconstruct() == []


def test_reconstruction_prefers_verified_pregame_withdrawal_to_retrospective_csv(monkeypatch, tmp_path):
    history = (
        "COMMIT first 2026-12-05T17:01:00+00:00\nresults/README.md\n"
        "COMMIT second 2026-12-08T00:20:41+00:00\npredictions/week13_recorded.csv\n"
    )
    slate = {
        "season": 2026, "week": 13, "generated_at": "2026-12-05T17:00:00Z",
        "games": [{"away_team": "JAX", "home_team": "CHI",
                   "kickoff": "2026-12-06T18:00:00Z",
                   "decision": "PASS", "buy_down_over": None}],
    }
    recorded = "matchup,kickoff_et,market_total,rating\nJAX-CHI,2026-12-06 13:00,42.5,PLAY\n"
    monkeypatch.setattr(grading, "git", lambda *args, **kwargs: "false\n" if args[0] == "rev-parse" else history)
    monkeypatch.setattr(grading, "git_file", lambda commit, path: (
        recorded if path.endswith(".csv") else json.dumps(slate) if path.endswith(".json") else ""
    ))
    monkeypatch.setattr(grading, "LEDGER", tmp_path / "ledger.csv")
    assert grading.reconstruct() == []


def test_main_writes_reconstructed_graded_report(monkeypatch, tmp_path):
    pick = list(grading.slate_decisions(*snapshot(), grading.timestamp("2026-12-13T17:01:00Z"), "test"))[0]
    monkeypatch.setattr(grading, "reconstruct", lambda: [pick])
    monkeypatch.setattr(grading, "LEDGER", tmp_path / "data" / "ledger.csv")
    monkeypatch.setattr(grading, "REPORT", tmp_path / "results" / "report.md")

    def fake_scoreboard(params=None):
        if not params:
            return {"season": {"year": 2026}, "week": {"number": 14}, "events": []}
        assert params["dates"] == "20261213"
        return {"events": [{"date": "2026-12-13T21:25Z", "competitions": [{
            "status": {"type": {"completed": True, "name": "STATUS_FINAL"}},
            "competitors": [
                {"homeAway": "away", "team": {"abbreviation": "LA"}, "score": "21"},
                {"homeAway": "home", "team": {"abbreviation": "SF"}, "score": "21"},
            ],
        }]}]}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 14, tzinfo=timezone.utc)

    monkeypatch.setattr(grading, "scoreboard", fake_scoreboard)
    monkeypatch.setattr(grading, "datetime", Clock)
    grading.main()
    rows = list(csv.DictReader(grading.LEDGER.open()))
    assert len(rows) == 1 and rows[0]["result"] == "WIN"
    assert "| LEAN | 1 | 0 | 0 | 0 | 100.0% |" in grading.REPORT.read_text()
