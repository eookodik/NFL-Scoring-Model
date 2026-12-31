import pandas as pd
import pytest

from scripts.contextual import contextual_adjustments, load_rolling_form, missing_starters
from scripts.guardrails import apply_guardrails
from scripts import live_inputs, production
from scripts.recent_style import load_pace_profile, load_recent_style


def evaluate(**updates):
    return apply_guardrails({"ensemble_projection": 45, "fd_main": 45,
                             "buy_down_over": 42, **updates})


def test_indoor_games_ignore_forecast_weather():
    row = evaluate(roof_status="CLOSED", wind_mph=30, precip_probability=90)
    assert row["contextual_adjustment"] == 0
    assert "HIGH_WIND" not in row["flags"]


@pytest.mark.parametrize(("wind", "prob", "expected"), [
    (14.9, 59, 0), (3, 1, 0), (15, None, -2.0), (20, None, -3.5), (40, None, -3.5),
    (None, 60, -1.5), (None, 100, -2.5), (None, 0.8, -2.0), (20, 100, -6.0),
])
def test_forecast_weather_penalty(wind, prob, expected):
    row = evaluate(roof_status="OUTDOOR", wind_mph=wind, precip_probability=prob)
    assert row["contextual_adjustment"] == pytest.approx(expected)


def test_form_weights_recent_and_drops_extreme_weather_games(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data/raw").mkdir(parents=True)
    games = [{"game_id": str(week), "week": week, "away_team": "A", "home_team": "B",
              "away_score": 30, "home_score": 10, "roof": "outdoors", "wind": 5, "temp": 60,
              "precipitation_mm": 0} for week in range(1, 8)]
    games[5].update(away_score=3, wind=18)
    games[0].update(away_score=10)
    pd.DataFrame(games).to_csv("data/raw/schedule_2026.csv", index=False)
    form = load_rolling_form(2026, 7)["A"]
    assert form["game_ids"] == [2, 3, 4, 5, 6]
    assert form["raw_ppg"] == pytest.approx(24.6)
    assert form["last5_ppg"] == 30
    assert form["extreme_weather_games"] == 1
    assert form["blended_ppg"] == pytest.approx(0.65 * 30 + 0.35 * 26)
    assert form["allowed_ppg"] == 10


def test_attrition_requires_ypa_and_two_missing_starters():
    base = {"away_ypa": 7.5, "home_missing_starting_dbs": 3, "home_missing_front_seven": 0}
    assert contextual_adjustments(base)["total"] == 2.5
    assert "[BOOST: Secondary Attrition +2.5]" in contextual_adjustments(base)["tags"]
    assert contextual_adjustments({**base, "home_missing_starting_dbs": 2})["total"] == 2.0
    assert contextual_adjustments({**base, "home_missing_starting_dbs": 9})["total"] == 3.5
    assert contextual_adjustments({**base, "home_missing_starting_dbs": 1})["total"] == 0
    assert contextual_adjustments({**base, "away_ypa": 7.4})["total"] == 0
    assert contextual_adjustments({**base, "away_starting_qb_status": "OUT"})["total"] == 0
    edge = {"away_ypa": 8, "home_missing_front_seven": 2}
    assert "[BOOST: Edge Attrition +2.0]" in contextual_adjustments(edge)["tags"]


def test_missing_starters_counts_secondary_and_edge_only_once():
    defenders = [{"player_id": str(i), "position": "CB", "depth_chart_rank": 1,
                  "availability": "OUT"} for i in range(3)]
    defenders.append({"player_id": "e", "position": "EDGE", "depth_chart_rank": 1, "availability": "OUT"})
    defenders.append({"player_id": "t", "position": "DT", "depth_chart_rank": 1, "availability": "OUT"})
    assert missing_starters(defenders + defenders) == {"db": 3, "front_seven": 1}


def test_indoor_dome_boost_tiers_and_conditions():
    base = {"roof_status": "DOME", "surface": "FieldTurf", "away_passing_rank": 5, "home_passing_rank": 5}
    row = evaluate(**base)
    assert row["contextual_adjustment"] == 2.5
    assert "[BOOST: Indoor Dome +2.5]" in row["reason_tags"]
    assert evaluate(**{**base, "home_passing_rank": 10})["contextual_adjustment"] == 2.0
    assert evaluate(**{**base, "home_passing_rank": 15})["contextual_adjustment"] == 1.5
    assert evaluate(**{**base, "home_passing_rank": 16})["contextual_adjustment"] == 0
    assert evaluate(**{**base, "surface": "grass"})["contextual_adjustment"] == 0
    assert evaluate(**{**base, "surface": None})["contextual_adjustment"] == 0
    assert evaluate(**{**base, "roof_status": "OUTDOOR"})["contextual_adjustment"] == 0
    assert evaluate(**{**base, "home_starting_qb_status": "OUT"})["contextual_adjustment"] == 0
    pace = {"roof_status": "DOME", "surface": "turf", "away_plays_per_game": 64, "home_plays_per_game": 70}
    assert evaluate(**pace)["contextual_adjustment"] == 1.5
    assert evaluate(**{**pace, "away_plays_per_game": 63.9})["contextual_adjustment"] == 0


def test_grinder_evidence_softly_lowers_matchup_score():
    base = {f"{side}_{key}": value for side in ("away", "home") for key, value in
            (("pace_sec_per_snap", 29.5), ("pace_rank", 23),
             ("rolling_form", {"allowed_ppg": 20.5}))}
    row = evaluate(**base)
    assert row["composite_components"]["matchup"] < evaluate()["composite_components"]["matchup"]
    assert "BLOCKED_GRINDER" not in row["flags"]
    assert not any("BLOCKED" in tag for tag in row["reason_tags"])
    for change in ({"away_pace_sec_per_snap": 29.4}, {"home_pace_rank": 22},
                   {"home_rolling_form": {"allowed_ppg": 20.6}}, {"away_rolling_form": None}):
        changed = evaluate(**{**base, **change})
        assert changed["composite_components"]["matchup"] >= row["composite_components"]["matchup"]
        assert "BLOCKED_GRINDER" not in changed["flags"]


@pytest.mark.parametrize(("spread", "favorite", "dog"), [(-11, "home", "away"), (11, "away", "home")])
def test_run_clock_is_continuous_even_with_underdog_qb_out(spread, favorite, dog):
    base = {"spread": spread, "ensemble_projection": 60, f"{favorite}_ppg": 30,
            f"{favorite}_scoring_defense_rank": 10, f"{dog}_starting_qb_status": "OUT",
            f"{dog}_starting_qb_name": "Starter"}
    row = evaluate(**base)
    assert "BLOCKED_RUN_CLOCK" not in row["flags"]
    assert row["script_penalty"] > evaluate(**{**base, f"{dog}_starting_qb_name": None})["script_penalty"]
    assert row["composite_score"] < evaluate(**{**base, f"{dog}_starting_qb_status": "ACTIVE"})["composite_score"]
    assert not any("BLOCKED" in tag for tag in row["reason_tags"])
    for change in ({f"{dog}_starting_qb_name": None}, {f"{dog}_starting_qb_status": "DOUBTFUL"},
                   {f"{favorite}_scoring_defense_rank": 11},
                   {"spread": spread / 11 * 10.4}, {f"{dog}_qb_verification": "UNAVAILABLE"}):
        assert "BLOCKED_RUN_CLOCK" not in evaluate(**{**base, **change})["flags"]
    favorite_out = {**base, f"{dog}_starting_qb_status": "ACTIVE",
                    f"{favorite}_starting_qb_status": "OUT", f"{favorite}_starting_qb_name": "Starter"}
    assert "BLOCKED_RUN_CLOCK" not in evaluate(**favorite_out)["flags"]


def test_weather_selects_kickoff_in_utc_not_unrelated_maximum(monkeypatch):
    monkeypatch.setattr(live_inputs, "http_json", lambda _: {"hourly": {
        "time": ["2026-12-27T18:00", "2026-12-27T19:00"],
        "wind_speed_10m": [12, 40], "temperature_2m": [32, 10], "precipitation": [1, 5],
        "precipitation_probability": [20, 90]}})
    event = {"latitude": 1, "longitude": 2, "roof_status": "OUTDOOR",
             "kickoff": "2026-12-27T13:00:00-05:00"}
    assert live_inputs.pull_weather(event) == {"wind_mph": 12, "temperature_f": 32,
                                               "precipitation_mm": 1, "precip_probability": 20}
    event["kickoff"] = "2026-12-28T13:00:00-05:00"
    with pytest.warns(UserWarning, match="Kickoff-hour"):
        assert live_inputs.pull_weather(event)["wind_mph"] is None


@pytest.mark.parametrize(("spread", "favorite", "dog"), [(-2, "home", "away"), (2, "away", "home")])
def test_chase_script_replaces_negative_style_when_qb_is_established(spread, favorite, dog):
    base = {"spread": spread, f"{favorite}_ppg": 26.5,
            f"{dog}_starting_qb_status": "ACTIVE", "style_adjustment": -2}
    row = evaluate(**base)
    assert row["chase_script_boost"] == 1.5
    assert row["effective_style_adjustment"] == 0
    assert row["adjusted_projection"] == 46.5
    assert evaluate(**{**base, f"{favorite}_ppg": 26.4})["chase_script_boost"] == 0
    assert evaluate(**{**base, f"{dog}_starting_qb_status": None})["chase_script_boost"] == 0
    assert evaluate(**{**base, "spread": spread / 2 * 1.9})["chase_script_boost"] == 0
    explosive = {**base, f"{favorite}_ppg": 20, f"{favorite}_yards_per_play_rank": 1}
    assert evaluate(**explosive)["chase_script_boost"] == 3


def test_unknown_qb_does_not_apply_blind_penalty():
    assert evaluate(starting_qb_status="OUT")["qb_deduction"] == 0
    assert evaluate(away_starting_qb_status="OUT")["qb_deduction"] == 0
    assert evaluate(away_starting_qb_status="OUT", away_starting_qb_name="QB",
                    away_qb_verification="UNAVAILABLE")["qb_deduction"] == 0
    inputs = {"away_starting_qb_status": "OUT", "away_starting_qb_name": "QB",
              "home_starting_qb_status": "ACTIVE", "home_ppg": 26.5}
    assert evaluate(**inputs)["qb_deduction"] == 3
    assert evaluate(**{**inputs, "home_starting_qb_status": None})["qb_deduction"] == 6


def test_home_venue_fallback_produces_clean_kickoff_weather(monkeypatch):
    event = live_inputs.enrich_event({"home_team": "Buffalo Bills", "away_team": "Chicago Bears",
                                     "kickoff": "2026-12-27T18:00:00Z"})
    assert event["roof_status"] == "OUTDOOR"
    monkeypatch.setattr(live_inputs, "http_json", lambda _: {"hourly": {
        "time": ["2026-12-27T18:00"], "wind_speed_10m": [3], "temperature_2m": [48],
        "precipitation": [0], "precipitation_probability": [10]}})
    weather = live_inputs.pull_weather(event)
    context = contextual_adjustments({**event, **weather})
    assert context["weather_penalty"] == 0
    assert not context["missing_inputs"]
    neutral = live_inputs.enrich_event({"home_team": "BUF", "neutral_site": True})
    assert "latitude" not in neutral and "roof_status" not in neutral


def test_live_injuries_and_depth_charts_drive_opponent_attrition(monkeypatch):
    def item(identifier, position, status="Out"):
        return {"status": status, "athlete": {"id": identifier, "displayName": f"Player {identifier}",
                "team": {"abbreviation": "BUF"}, "position": {"abbreviation": position}}}
    feed = {"injuries": [{"team": {"abbreviation": "BUF"}, "injuries": [
        item("1", "CB"), item("2", "FS"), item("3", "CB"), item("4", "QB")]}]}
    positions = [
        {"position": {"abbreviation": pos}, "athletes": [
            {"rank": rank, "athlete": {"id": identifier}}]}
        for pos, identifier, rank in [("CB", "1", 1), ("FS", "2", 1), ("CB", "3", 2),
                                      ("QB", "4", 1), ("DE", "5", 1)]]
    monkeypatch.setattr(live_inputs, "http_json", lambda _: feed)
    report = live_inputs.pull_injuries()["BUF"]
    defenders = live_inputs.verified_defenders(report, positions)
    assert missing_starters(defenders) == {"db": 2, "front_seven": 0}
    event = {"game_id": "g", "home_espn_team_id": "2", "kickoff": "2099-12-27T18:00:00Z",
             "_home_depth": positions}
    qb = live_inputs.verify_questionable_qb(event, "home", report, 2026)
    assert qb["name"] == "Player 4" and qb["qb_verification"] == "STARTER_MATCHED"
    row = evaluate(away_ypa=8, home_missing_starting_dbs=2, home_missing_front_seven=0,
                   home_starting_qb_name=qb["name"], home_starting_qb_status=qb["starting_qb_status"],
                   home_qb_verification=qb["qb_verification"], home_team="BUF")
    assert row["contextual_adjustments"]["teams"]["away"]["defensive_attrition_boost"] == 2
    assert row["qb_deduction"] == 6
    assert "BUF QB Player 4 OUT" in "; ".join(production.slate_reasons(row))


@pytest.mark.parametrize("position_format", [
    lambda pos: {"position": pos.lower(), "abbreviation": "QB"},
    lambda pos: {"position": {"abbreviation": pos.lower()}, "abbreviation": "QB"},
    lambda pos: {"position": {}, "abbreviation": pos},
])
def test_verified_defenders_handles_position_formats_and_invalid_rows(position_format):
    positions = [
        {**position_format(pos), "athletes": [{"rank": rank, "athlete": {"id": identifier}}]}
        for pos, identifier, rank in [("CB", "1", 1), ("DE", "2", 1), ("CB", "3", 2)]
    ]
    positions.extend(["CB", None, {"position": 42}])
    report = {"defenders": [
        {"athlete_id": "1", "position": "CB"}, {"athlete_id": "2", "position": "DE"},
        {"athlete_id": "3", "position": "CB"}, "invalid", None,
    ]}
    assert live_inputs.verified_defenders(report, positions) == [
        {"athlete_id": "1", "position": "CB", "depth_chart_rank": 1},
        {"athlete_id": "2", "position": "DE", "depth_chart_rank": 1},
    ]
    assert live_inputs.verified_defenders(report, positions[:1] + ["DE"]) is None


def test_slate_uses_live_defenders_and_confirmed_qb(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    event = {"game_id": "g", "away_team": "CIN", "home_team": "BUF",
             "away_abbreviation": "CIN", "home_abbreviation": "BUF",
             "kickoff": "2099-12-20T18:00:00Z"}
    report = {"qb_injuries": [{"athlete_id": "q", "name": "Test QB",
                               "starting_qb_status": "OUT", "backup_qb": True}],
              "defenders": [{"athlete_id": str(i), "name": f"DB {i}", "position": "CB",
                             "status": "OUT"} for i in (1, 2)]}
    positions = [{"position": {"abbreviation": pos},
                  "athletes": [{"rank": 1, "athlete": {"id": identifier}}]}
                 for pos, identifier in (("CB", "1"), ("CB", "2"), ("DE", "3"), ("QB", "q"))]
    monkeypatch.setattr(production, "detect_current_slate", lambda: (2026, 10, [event]))
    monkeypatch.setattr(production, "load_predictions", lambda *_: pd.DataFrame([
        {"away_team": "CIN", "home_team": "BUF", "projection": 45}]))
    monkeypatch.setattr(production, "pull_fanduel_odds", lambda: ([], {}))
    monkeypatch.setattr(production, "extract_fanduel_markets", lambda *_: {"cin@buf": {"fd_main": 45}})
    monkeypatch.setattr(production, "update_market_log", lambda *_: [])
    monkeypatch.setattr(production, "pull_injuries", lambda: {"BUF": report})
    monkeypatch.setattr(production, "depth_chart", lambda *_: positions)
    monkeypatch.setattr(production, "pull_weather", lambda _: {
        "wind_mph": 3, "temperature_f": 48, "precip_probability": 10})
    monkeypatch.setattr(production, "load_pace_profile", lambda *_: {"CIN": {"ypa": 8}})
    row = production.build_slate(2026, 10)[0][0]
    assert row["home_starting_qb_name"] == "Test QB"
    assert row["home_missing_starting_dbs"] == 2
    assert row["contextual_adjustments"]["teams"]["away"]["defensive_attrition_boost"] == 2
    notes = "; ".join(production.slate_reasons(row))
    assert "BUF QB Test QB OUT" in notes and "DB 1, DB 2" in notes
    assert "48°F, 3 mph wind, 10% precipitation chance" in notes


def test_slate_attrition_replaces_legacy_nudge(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    event = {"game_id": "g", "away_team": "CIN", "home_team": "BUF",
             "away_abbreviation": "CIN", "home_abbreviation": "BUF", "roof_status": "OUTDOOR",
             "kickoff": "2099-12-20T01:20:00Z"}
    context = pd.DataFrame([
        {"game_id": "g", "team": "CIN", "ypa": 7.8},
        *[{"game_id": "g", "team": "BUF", "player_id": str(i), "position": "FS",
           "depth_chart_rank": 1, "availability": "OUT", "defensive_snap_share": 0.8}
          for i in range(2)],
    ])
    monkeypatch.setattr(production, "detect_current_slate", lambda: (2026, 10, [event]))
    monkeypatch.setattr(production, "load_predictions", lambda *_: pd.DataFrame([{
        "away_team": "CIN", "home_team": "BUF", "projection": 40,
        "away_projection": 20, "home_projection": 20}]))
    monkeypatch.setattr(production, "load_context", lambda: context)
    monkeypatch.setattr(production, "pull_fanduel_odds", lambda: ([], {}))
    monkeypatch.setattr(production, "extract_fanduel_markets", lambda *_: {"cin@buf": {"fd_main": 45}})
    monkeypatch.setattr(production, "update_market_log", lambda *_: [])
    monkeypatch.setattr(production, "pull_injuries", lambda: {})
    monkeypatch.setattr(production, "pull_weather", lambda _: {})
    games, _ = production.build_slate(2026, 10)
    row = games[0]
    assert row["ensemble_projection"] == 40
    assert row["away_defense_injury_nudge"] == 0
    assert row["contextual_adjustment"] == 2.0
    assert row["adjusted_projection"] == 45.75
    notes = "; ".join(production.slate_reasons(row))
    assert "CIN faces 2 missing starting secondary defenders (+2.0)" in notes
    assert "CONTEXT_MISSING" not in notes


def test_absolute_ranks_do_not_depend_on_red_zone_drives(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data/raw").mkdir(parents=True)
    games, plays = [], []
    for i in range(0, 32, 2):
        game_id = f"g{i}"
        games.append({"game_id": game_id, "week": 1, "away_team": f"T{i}",
                      "home_team": f"T{i+1}", "away_score": 20, "home_score": 20})
        for team, opponent in [(i, i+1), (i+1, i)]:
            plays.append({"game_id": game_id, "posteam": f"T{team}", "defteam": f"T{opponent}",
                          "play_type": "pass", "yards_gained": team, "yardline_100": 50,
                          "touchdown": 0, "td_team": None, "drive": 1})
    pd.DataFrame(games).to_csv("data/raw/schedule_2026.csv", index=False)
    pd.DataFrame(plays).to_parquet("data/raw/pbp_2026.parquet", index=False)
    teams, _ = load_recent_style(2026, 2)
    assert teams["T31"]["passing_rank"] == 1
    assert teams["T0"]["passing_rank"] == 32
    assert "red_zone_td_rate" not in teams["T0"]


def test_pace_profile_ranks_slowest_and_worst_epa_last(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data/raw").mkdir(parents=True)
    games, plays = [], []
    for week in range(1, 6):
        for i in range(0, 32, 2):
            game_id = f"{week}-{i}"
            games.append({"game_id": game_id, "week": week, "away_team": f"T{i}",
                          "home_team": f"T{i+1}", "away_score": 20, "home_score": 20})
            for team, opponent in [(i, i + 1), (i + 1, i)]:
                for n in range(3):
                    plays.append({"game_id": game_id, "play_id": team * 10 + n,
                                  "posteam": f"T{team}", "defteam": f"T{opponent}",
                                  "play_type": "pass", "yards_gained": 8, "epa": -team / 10,
                                  "drive": team, "qtr": 1, "score_differential": 0,
                                  "game_seconds_remaining": 3600 - (team % 2) * 1000 - n * (10 + team)})
    pd.DataFrame(games).to_csv("data/raw/schedule_2026.csv", index=False)
    pd.DataFrame(plays).to_parquet("data/raw/pbp_2026.parquet", index=False)
    profile = load_pace_profile(2026, 6)
    assert len(profile) == 32
    assert profile["T0"]["ypa"] == 8
    assert profile["T0"]["off_epa_rank"] == 1 and profile["T31"]["off_epa_rank"] == 32
    assert profile["T31"]["pace_rank"] == 32 and profile["T0"]["pace_rank"] == 1
