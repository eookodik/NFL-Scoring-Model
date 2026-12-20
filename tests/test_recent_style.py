import pandas as pd
import pytest

from scripts import live_inputs, production
from scripts.guardrails import apply_guardrails
from scripts.recent_style import load_recent_style, style_adjustment


def test_last_five_preweek_games_use_pooled_play_and_drive_rates(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    raw = tmp_path / "data/raw"
    raw.mkdir(parents=True)
    games, plays = [], []
    for week in range(1, 8):
        games.append({"game_id": f"g{week}", "week": week, "game_type": "REG",
                      "away_team": "A", "home_team": "B", "away_score": 20, "home_score": 20})
        for team, defense in [("A", "B"), ("B", "A")]:
            for n in range(2):
                plays.append({"game_id": f"g{week}", "posteam": team, "defteam": defense,
                              "play_type": "pass" if n == 0 else "run",
                              "yards_gained": 25 if week >= 3 and n == 0 else 2,
                              "yardline_100": 15, "touchdown": int(n == 1 and week >= 3),
                              "td_team": team, "drive": 1})
    pd.DataFrame(games).to_csv(raw / "schedule_2026.csv", index=False)
    pd.DataFrame(plays).to_parquet(raw / "pbp_2026.parquet", index=False)
    teams, league = load_recent_style(2026, 7)
    assert teams["A"]["offense_games"] == 5
    assert teams["A"]["explosive_rate"] == pytest.approx(0.4)
    assert teams["A"]["red_zone_td_rate"] == pytest.approx(0.8)
    assert teams["A"]["pass_explosive_allowed_rate"] == pytest.approx(0.8)
    assert league["explosive_rate"] == pytest.approx(0.4)
    # Missing a last-five game is not replaced by an older one.
    pd.DataFrame([p for p in plays if p["game_id"] != "g6"]).to_parquet(raw / "pbp_2026.parquet", index=False)
    assert load_recent_style(2026, 7) == ({}, {})


def test_style_direction_bounds_and_missing_inputs():
    league = {"explosive_rate": 0.1, "red_zone_td_rate": 0.5, "pass_explosive_allowed_rate": 0.1}
    high = {"explosive_rate": 0.2, "red_zone_td_rate": 0.9, "pass_explosive_allowed_rate": 0.2}
    low = {"explosive_rate": 0.0, "red_zone_td_rate": 0.1, "pass_explosive_allowed_rate": 0.0}
    assert style_adjustment(high, high, league) == 1.25
    assert style_adjustment(low, low, league) == -1.25
    assert style_adjustment(high, low, league) == 0
    assert style_adjustment({}, high, league) is None


@pytest.mark.parametrize(("adjustment", "expected"), [(2.5, 47.0), (-2.5, 42.5), (10, 47.0)])
def test_style_is_added_after_market_blend_and_obeys_edge_cap(adjustment, expected):
    row = apply_guardrails({"ensemble_projection": 45, "fd_main": 45, "buy_down_over": 42,
                            "style_adjustment": adjustment})
    assert row["adjusted_projection"] == expected


def test_active_qb_requires_matching_depth_and_explicit_game_status(monkeypatch):
    event = {"source": "espn", "game_id": "123", "away_espn_team_id": "4",
             "away_abbreviation": "CIN", "kickoff": "2099-12-20T01:20:00Z"}
    injury = {"starting_qb_status": "QUESTIONABLE", "athlete_id": "42", "backup_qb": False}
    depth = {"items": [{"positions": [{"position": {"abbreviation": "QB"},
                                      "athletes": [{"rank": 1, "athlete": {"$ref": "http://example/athletes/42"}}]}]}]}
    summary = {"injuries": [{"team": {"abbreviation": "CIN"},
                             "injuries": [{"athlete": {"id": "42"}, "status": "Active"}]}]}
    monkeypatch.setattr(live_inputs, "http_json", lambda url: depth if "depthcharts" in url else summary)
    confirmed = live_inputs.verify_questionable_qb(event, "away", injury, 2026)
    assert confirmed["qb_verification"] == "CONFIRMED_ACTIVE"
    assert confirmed["starting_qb_status"] == "ACTIVE"
    summary["injuries"][0]["injuries"][0]["athlete"]["id"] = "99"
    assert live_inputs.verify_questionable_qb(event, "away", injury, 2026)["qb_verification"] == "UNCONFIRMED"
    summary["injuries"][0]["injuries"][0]["athlete"]["id"] = "42"
    summary["injuries"][0]["injuries"][0]["status"] = "Questionable"
    assert live_inputs.verify_questionable_qb(event, "away", injury, 2026)["starting_qb_status"] == "QUESTIONABLE"
    summary["injuries"][0]["injuries"][0]["status"] = "Out"
    assert live_inputs.verify_questionable_qb(event, "away", injury, 2026)["starting_qb_status"] == "OUT"
    event["kickoff"] = "2000-12-20T01:20:00Z"
    assert live_inputs.verify_questionable_qb(event, "away", injury, 2026)["qb_verification"] == "UNAVAILABLE"
    assert apply_guardrails({"ensemble_projection": 48, "fd_main": 45, "buy_down_over": 42,
                             "starting_qb_status": "QUESTIONABLE"})["decision"] != "PASS"


def test_espn_injury_feed_handles_multiple_qbs_and_selects_starter(monkeypatch):
    def item(athlete_id, status):
        return {"status": status, "athlete": {"id": athlete_id, "position": {"abbreviation": "QB"},
                                                "team": {"abbreviation": "CIN"}}}
    feed = {"injuries": [{"injuries": [item("99", "Out"), item("42", "Questionable")]}]}
    depth = {"items": [{"positions": [{"position": {"abbreviation": "QB"},
                                      "athletes": [{"rank": 1, "athlete": {"id": "42"}}]}]}]}
    summary = {"injuries": []}
    def fetch(url):
        if url == live_inputs.ESPN_INJURIES:
            return feed
        return depth if "depthcharts" in url else summary
    monkeypatch.setattr(live_inputs, "http_json", fetch)
    injuries = live_inputs.pull_injuries()
    event = {"source": "espn", "game_id": "123", "away_espn_team_id": "4",
             "away_abbreviation": "CIN", "kickoff": "2099-12-20T01:20:00Z"}
    result = live_inputs.verify_questionable_qb(event, "away", injuries["CIN"], 2026)
    assert result["starting_qb_status"] == "QUESTIONABLE"
    assert result["qb_verification"] == "UNCONFIRMED"


def test_slate_applies_style_to_recommendation_not_ensemble(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    event = {"game_id": "g", "away_team": "CIN", "home_team": "BUF",
             "away_abbreviation": "CIN", "home_abbreviation": "BUF",
             "kickoff": "2099-12-20T01:20:00Z"}
    league = {"explosive_rate": 0.1, "red_zone_td_rate": 0.5, "pass_explosive_allowed_rate": 0.1}
    high = {"explosive_rate": 0.2, "red_zone_td_rate": 0.9, "pass_explosive_allowed_rate": 0.2}
    monkeypatch.setattr(production, "detect_current_slate", lambda: (2026, 10, [event]))
    monkeypatch.setattr(production, "load_predictions", lambda *_: pd.DataFrame([
        {"away_team": "CIN", "home_team": "BUF", "projection": 45.0}
    ]))
    monkeypatch.setattr(production, "pull_fanduel_odds", lambda: ([], {}))
    monkeypatch.setattr(production, "extract_fanduel_markets", lambda *_: {
        production.matchup_key("CIN", "BUF"): {"fd_main": 45.0}
    })
    monkeypatch.setattr(production, "update_market_log", lambda *_: [])
    monkeypatch.setattr(production, "pull_injuries", lambda: {})
    monkeypatch.setattr(production, "pull_weather", lambda _: {})
    monkeypatch.setattr(production, "load_recent_style", lambda *_: ({"CIN": high, "BUF": high}, league))
    games, _ = production.build_slate(2026, 10)
    assert games[0]["ensemble_projection"] == 45.0
    assert games[0]["style_adjustment"] == 2.5
    assert games[0]["adjusted_projection"] == 47.0
