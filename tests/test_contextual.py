import pandas as pd
import pytest

from scripts.contextual import contextual_adjustments, load_rolling_form, missing_starters
from scripts.guardrails import apply_guardrails
from scripts import live_inputs, production
from scripts.recent_style import load_recent_style


def evaluate(**updates):
    return apply_guardrails({"ensemble_projection": 45, "fd_main": 45,
                             "buy_down_over": 42, **updates})


def test_indoor_restores_form_and_boosts_without_winter_penalty():
    row = evaluate(roof_status="CLOSED", wind_mph=30, temperature_f=10, precipitation_mm=5,
                   away_passing_rank=10, away_rolling_form={"restoration": 1.0})
    assert row["contextual_adjustment"] == 3
    assert row["adjusted_projection"] == 47
    assert row["projection_cap_effect"] == -1
    assert "HIGH_WIND" not in row["flags"]
    assert row["contextual_adjustments"]["weather"] == {"wind": 0, "precipitation": 0, "cold": 0}


@pytest.mark.parametrize(("wind", "temp", "rain", "expected"), [
    (11.9, 32.1, 0, 0), (12, 32, 0.1, -5), (20, 20, 2.5, -9),
])
def test_outdoor_weather_thresholds(wind, temp, rain, expected):
    row = evaluate(roof_status="OUTDOOR", wind_mph=wind,
                   temperature_f=temp, precipitation_mm=rain)
    assert row["contextual_adjustment"] == expected


def test_last_five_normalization_excludes_future_and_indoor_weather(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data/raw").mkdir(parents=True)
    games = [{"game_id": str(week), "week": week, "away_team": "A", "home_team": "B",
              "away_score": 20, "home_score": 21, "roof": "outdoors",
              "wind": 12, "temp": 32, "precipitation_mm": 1}
             for week in range(1, 8)]
    games[5]["roof"] = "dome"
    pd.DataFrame(games).to_csv("data/raw/schedule_2026.csv", index=False)
    form = load_rolling_form(2026, 7)["A"]
    assert form["game_ids"] == [2, 3, 4, 5, 6]
    assert form["raw_ppg"] == 20
    assert form["normalized_ppg"] == 22
    assert form["weather_complete_games"] == 5


def test_attrition_groups_health_and_duplicate_starters():
    defenders = [{"player_id": str(i), "position": "CB", "depth_chart_rank": 1,
                  "availability": "OUT"} for i in range(3)]
    assert missing_starters(defenders + defenders) == {"db": 3, "front_seven": 0}
    base = {"away_passing_core_healthy": True, "away_rushing_core_healthy": True,
            "home_missing_starting_dbs": 3, "home_missing_front_seven": 4}
    assert contextual_adjustments(base)["total"] == 2.5
    assert contextual_adjustments({**base, "away_passing_core_healthy": "false",
                                   "away_rushing_core_healthy": None})["total"] == 0
    assert contextual_adjustments({**base, "away_starting_qb_status": "OUT"})["total"] == 0


@pytest.mark.parametrize("side", ["away", "home"])
def test_dome_boost_bounds_and_unavailable_qb(side):
    assert evaluate(roof_status="DOME", **{f"{side}_passing_rank": 5})["contextual_adjustment"] == 3
    assert evaluate(roof_status="DOME", **{f"{side}_passing_rank": 11})["contextual_adjustment"] == 0
    assert evaluate(roof_status="DOME", **{f"{side}_passing_rank": 5,
                                         f"{side}_starting_qb_status": "OUT"})["contextual_adjustment"] == 0


def test_grinder_and_clock_override_elite_blowout_exception():
    base = {"away_points_allowed": 19.5, "home_points_allowed": 19.5,
            "away_explosive_rank": 23, "home_explosive_rank": 32}
    assert evaluate(roof_status="OUTDOOR", **base)["decision"] == "PASS"
    assert "SLOW_GRINDER" not in evaluate(roof_status="DOME", **base)["flags"]
    assert "SLOW_GRINDER" not in evaluate(roof_status="OUTDOOR", **{**base, "away_explosive_rank": 22})["flags"]
    for spread, favorite, dog in [(-11, "home", "away"), (11, "away", "home")]:
        row = evaluate(spread=spread, ensemble_projection=60, **{
            f"{favorite}_ppg": 30, f"{favorite}_points_allowed": 19.5,
            f"{dog}_offense_depleted": True})
        assert "RUN_CLOCK_SCRIPT" in row["flags"]
        assert row["decision"] == "PASS"


def test_weather_selects_kickoff_in_utc_not_unrelated_maximum(monkeypatch):
    monkeypatch.setattr(live_inputs, "http_json", lambda _: {"hourly": {
        "time": ["2026-12-27T18:00", "2026-12-27T19:00"],
        "wind_speed_10m": [12, 40], "temperature_2m": [32, 10], "precipitation": [1, 5]}})
    event = {"latitude": 1, "longitude": 2, "roof_status": "OUTDOOR",
             "kickoff": "2026-12-27T13:00:00-05:00"}
    assert live_inputs.pull_weather(event) == {"wind_mph": 12, "temperature_f": 32, "precipitation_mm": 1}
    event["kickoff"] = "2026-12-28T13:00:00-05:00"
    with pytest.warns(UserWarning, match="Kickoff-hour"):
        assert live_inputs.pull_weather(event)["wind_mph"] is None


def test_slate_context_replaces_overlapping_legacy_nudge_and_logs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    event = {"game_id": "g", "away_team": "CIN", "home_team": "BUF",
             "away_abbreviation": "CIN", "home_abbreviation": "BUF", "roof_status": "DOME",
             "kickoff": "2099-12-20T01:20:00Z"}
    context = pd.DataFrame([
        {"game_id": "g", "team": "CIN", "passing_rank": 10, "passing_core_healthy": True},
        *[{"game_id": "g", "team": "BUF", "player_id": str(i), "position": "FS",
           "depth_chart_rank": 1, "availability": "OUT", "defensive_snap_share": 0.8}
          for i in range(2)],
        {"game_id": "stale", "team": "CIN", "passing_rank": 1, "passing_core_healthy": False},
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
    assert row["away_projection"] == 20
    assert row["away_defense_injury_nudge"] == 0
    assert row["contextual_adjustment"] == 3.5
    assert row["adjusted_projection"] == 47
    notes = production.full_slate_table(games)
    assert "AWAY_DOME_BOOST=+2.00" in notes
    assert "AWAY_DEFENSIVE_ATTRITION_BOOST=+1.50" in notes
    assert "AWAY_FORM=UNAVAILABLE" in notes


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
