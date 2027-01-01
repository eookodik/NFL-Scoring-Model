import json
import pytest
import sys
import pandas as pd
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.guardrails import apply_guardrails, composite_tier
from scripts import guardrails, live_inputs, production, resolve_slate
from scripts.production import (
    actionable_straight_bets,
    apply_defensive_injury_nudges,
    build_parlays,
    defensive_injury_nudge,
    format_kickoff_et,
    market_lines_for_event,
    preserve_started_games,
    scoring_ppg,
    write_outputs,
)


def game(**updates):
    base = {
        "game_id": "test",
        "ensemble_projection": 48.0,
        "fd_main": 45.0,
        "buy_down_over": 42.0,
        "spread": 3.0,
        "first_observed_total": 45.0,
    }
    base.update(updates)
    return apply_guardrails(base)


def test_qb_out_deducts_six_points():
    result = game(away_starting_qb_status="OUT", away_starting_qb_name="Starter")
    assert result["qb_deduction"] == 6.0
    assert result["adjusted_projection"] == pytest.approx(39.75)
    assert "QB_OUT" in result["flags"]
    assert result["decision"] == "PASS"


def test_doubtful_qb_deducts_four_and_a_half():
    result = game(home_starting_qb_status="DOUBTFUL", home_starting_qb_name="Starter")
    assert result["qb_deduction"] == 4.5
    assert "QB_OUT" in result["flags"]
    assert result["decision"] == "PASS"


def test_anti_steam_reduces_score_without_veto():
    result = game(first_observed_total=47.0, fd_main=45.0, buy_down_over=42.0)
    assert result["composite_score"] < game()["composite_score"]
    assert result["decision"] != "PASS"
    assert "ANTI_STEAM" not in result["flags"]


def test_spread_reduces_score_without_veto():
    result = game(spread=11.0, ensemble_projection=50.0)
    assert result["composite_score"] < game(spread=3, ensemble_projection=50)["composite_score"]
    assert result["decision"] != "PASS"
    assert "BLOWOUT" not in result["flags"]


@pytest.mark.parametrize(
    ("spread", "ppg"),
    [(-11.0, {"home_ppg": 27.0}), (11.0, {"away_ppg": 28.5})],
)
def test_favorite_offense_contributes_continuously(spread, ppg):
    result = game(
        ensemble_projection=54.0,
        fd_main=45.5,
        buy_down_over=42.5,
        spread=spread,
        first_observed_total=45.5,
        **ppg,
    )

    assert result["edge"] == pytest.approx(5.0)
    weaker = game(ensemble_projection=54, fd_main=45.5, buy_down_over=42.5,
                  spread=spread, first_observed_total=45.5,
                  **{key: value - 1 for key, value in ppg.items()})
    assert result["composite_score"] > weaker["composite_score"]
    assert result["decision"] != "PASS"
    assert result["elite_blowout_override"] is False


@pytest.mark.parametrize(
    "updates",
    [
        {"home_ppg": 20.0, "league_ppg": 22.0},
        {"home_ppg": 27.0, "buy_down_over": 42.51},
        {},
    ],
)
def test_old_blowout_bounds_no_longer_veto(updates):
    inputs = {
        "ensemble_projection": 54.0,
        "fd_main": 45.0,
        "buy_down_over": 42.0,
        "spread": -11.0,
        "first_observed_total": 45.0,
    }
    inputs.update(updates)
    result = game(**inputs)
    assert result["decision"] != "PASS"
    assert not set(result["flags"]) & {"BLOWOUT", "BLOCKED_RUN_CLOCK"}


def test_weak_projection_and_combined_risks_lower_scores():
    assert game(spread=-11, home_ppg=27, ensemble_projection=41)["decision"] == "PASS"
    result = game(spread=-11, home_ppg=27, ensemble_projection=53, wind_mph=16)
    assert result["composite_score"] < game(spread=-11, home_ppg=27, ensemble_projection=53)["composite_score"]
    assert result["decision"] != "PASS"


def test_above_average_non_elite_favorite_is_not_hard_blocked():
    result = game(spread=-11, home_ppg=24, league_ppg=22, ensemble_projection=53)
    assert result["decision"] != "PASS"
    assert "BLOWOUT" not in result["flags"]


def test_scoring_ppg_uses_completed_games_before_current_week():
    schedule = pd.DataFrame([
        {"week": 1, "away_team": "A", "home_team": "B", "away_score": 30, "home_score": 20},
        {"week": 2, "away_team": "B", "home_team": "A", "away_score": 24, "home_score": 28},
        {"week": 3, "away_team": "A", "home_team": "B", "away_score": None, "home_score": None},
    ])

    assert scoring_ppg(schedule, 3) == pytest.approx({"A": 29.0, "B": 22.0})


def test_matchup_projection_uses_scoring_efficiency_and_opposing_defense():
    league = {"ppg": 22, "epa": 0, "yards_per_play": 5, "rz_td": 0.5}
    offense = {"ppg": 30, "epa": 0, "yards_per_play": 5, "rz_td": 0.5, "plays": 60}
    defense = {"points_allowed": 22, "yards_allowed": 5}
    baseline = production.matchup_projection(offense, defense, league)
    assert baseline == pytest.approx(30)
    for key, value in [("ppg", 31), ("epa", 0.1), ("yards_per_play", 6), ("rz_td", 0.6)]:
        assert production.matchup_projection({**offense, key: value}, defense, league) > baseline
    for key, value in [("points_allowed", 24), ("yards_allowed", 6)]:
        assert production.matchup_projection(offense, {**defense, key: value}, league) > baseline
    assert production.matchup_projection({**offense, "epa": None}, defense, league) is None
    assert production.matchup_projection(offense, defense, {**league, "rz_td": 0}) is None


def test_league_scoring_available_without_play_by_play(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    Path("data/raw").mkdir(parents=True)
    pd.DataFrame([
        {"game_id": "g1", "week": 1, "away_team": "A", "home_team": "B",
         "away_score": 30, "home_score": 20},
    ]).to_csv("data/raw/schedule_2026.csv", index=False)
    teams, league = production.load_matchup_abilities(2026, 2)
    assert teams == {"A": {"ppg": 30, "points_allowed": 20},
                     "B": {"ppg": 20, "points_allowed": 30}}
    assert league == {"ppg": 25}


def test_advanced_features_export_yards_per_play(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    from scripts.advanced import aggregate

    plays = pd.DataFrame([
        {"game_id": "g1", "play_id": i, "posteam": "CHI", "defteam": "BUF",
         "play_type": play_type, "epa": 0.1, "yards_gained": yards, "yardline_100": 15,
         "touchdown": int(i == 2), "td_team": "CHI", "drive": 1,
         "interception": 0, "fumble_lost": 0, "game_seconds_remaining": 3600 - i * 25}
        for i, play_type, yards in [(1, "run", 4), (2, "pass", 10)]
    ])
    row = aggregate(plays).iloc[0]
    assert row["yards_per_play"] == 7
    assert row["rz_td"] == 1


def test_production_uses_prior_week_matchup_abilities(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    raw = Path("data/raw")
    generated = Path("reports/generated")
    raw.mkdir(parents=True)
    generated.mkdir(parents=True)
    pd.DataFrame([
        {"game_id": "g1", "week": 1, "game_type": "REG", "away_team": "CHI",
         "home_team": "BUF", "away_score": 30, "home_score": 34},
        {"game_id": "g2", "week": 1, "game_type": "REG", "away_team": "CIN",
         "home_team": "CAR", "away_score": 31, "home_score": 20},
        {"game_id": "current", "week": 2, "game_type": "REG", "away_team": "CHI",
         "home_team": "BUF", "away_score": 100, "home_score": 100},
    ]).to_csv(raw / "schedule_2026.csv", index=False)
    pd.DataFrame([
        {"game_id": game_id, "posteam": team, "defteam": opponent, "epa": epa,
         "yards_per_play": yards, "rz_td": rz, "plays": 60}
        for game_id, team, opponent, epa, yards, rz in [
            ("g1", "CHI", "BUF", 0.15, 6, 0.65),
            ("g1", "BUF", "CHI", 0.20, 6.5, 0.70),
            ("g2", "CIN", "CAR", 0.05, 5, 0.50),
            ("g2", "CAR", "CIN", -0.05, 4.5, 0.40),
            ("current", "CHI", "BUF", 5, 20, 1),
        ]
    ]).to_csv(generated / "team_game_features.csv", index=False)
    events = [{"game_id": "event", "away_team": "CHI", "home_team": "BUF",
               "away_abbreviation": "CHI", "home_abbreviation": "BUF",
               "kickoff": "2099-12-20T01:20:00Z"}]
    monkeypatch.setattr(production, "detect_current_slate", lambda: (2026, 2, events))
    monkeypatch.setattr(production, "load_predictions", lambda *_: pd.DataFrame([{
        "away_team": "CHI", "home_team": "BUF", "projection": 40,
        "away_projection": 20, "home_projection": 20,
    }]))
    monkeypatch.setattr(production, "pull_fanduel_odds", lambda: ([], {}))
    monkeypatch.setattr(production, "extract_fanduel_markets", lambda *_: {
        "chi@buf": {"fd_main": 50, "spread": -3},
    })
    monkeypatch.setattr(production, "update_market_log", lambda *_: [])
    monkeypatch.setattr(production, "pull_injuries", lambda: {})
    monkeypatch.setattr(production, "pull_weather", lambda _: {})

    teams, league = production.load_matchup_abilities(2026, 2)
    assert teams["CHI"]["ppg"] == 30
    assert teams["CHI"]["epa"] == pytest.approx(0.15)
    assert league["ppg"] == pytest.approx(28.75)
    games, _ = production.build_slate(2026, 2)
    row = games[0]
    assert row["projection_source"] == "matchup_ability"
    assert row["away_projection"] == pytest.approx(production.matchup_projection(teams["CHI"], teams["BUF"], league))
    assert row["home_projection"] == pytest.approx(production.matchup_projection(teams["BUF"], teams["CHI"], league))
    assert row["ensemble_projection"] == pytest.approx(row["away_projection"] + row["home_projection"])
    assert row["ensemble_projection"] > 60
    assert row["model_projection"] == 40
    assert row["adjusted_projection"] == pytest.approx(min(0.75 * 50 + 0.25 * row["ensemble_projection"], 52))


def test_missing_market_data_blocks_recommendation():
    result = game(fd_main=None, buy_down_over=None)
    assert "DATA_MISSING" in result["flags"]
    assert result["decision"] == "PASS"


def test_tnf_low_scoring_suppression():
    """Synthetic TNF: backup QB, red-zone weakness, wind, and blowout suppress the Over."""
    result = game(
        ensemble_projection=44.0,
        fd_main=41.0,
        buy_down_over=38.0,
        backup_qb=True,
        opponent_top10_pressure=True,
        home_bottom10_rz=True,
        away_bottom10_rz=True,
        wind_mph=18.0,
        spread=12.0,
        home_starting_qb_status="OUT",
        home_starting_qb_name="Starter",
    )
    assert result["flags"] == ["QB_OUT"]
    assert result["composite_components"]["matchup"] < game()["composite_components"]["matchup"]
    assert result["decision"] != "TOP PRIORITY"
    assert result["top_tier"] is False


def test_game_lock_freezes_action():
    result = game(game_locked=True)
    assert "GAME_LOCK" in result["flags"]
    assert result["decision"] == "PASS"


@pytest.mark.parametrize(("score", "tier"), [
    (0, "PASS"), (57.99, "PASS"), (58, "LEAN"), (64.99, "LEAN"),
    (65, "STRONG LEAN"), (74.99, "STRONG LEAN"), (75, "TOP PRIORITY"),
    (100, "TOP PRIORITY"),
])
def test_composite_tier_boundaries(score, tier):
    assert composite_tier(score) == tier


def test_wind_and_steam_are_smooth_not_binary_downgrades():
    for key, threshold in (("wind_mph", 15), ("first_observed_total", 46.5),
                           ("precip_probability", 1), ("precip_probability", 60)):
        lower = game(**{key: threshold - 0.01})
        upper = game(**{key: threshold + 0.01})
        assert 0 < lower["composite_score"] - upper["composite_score"] < 0.02
        assert lower["decision"] == upper["decision"] != "PASS"


def test_probability_and_weighted_components_drive_decision():
    low = game(model_win_probability=0.5, ensemble_projection=51)
    high = game(model_win_probability=0.7, ensemble_projection=51)
    assert high["composite_score"] - low["composite_score"] == pytest.approx(12.5)
    assert high["decision"] == "TOP PRIORITY"
    assert high["model_win_probability"] == 0.7
    assert high["composite_score"] == pytest.approx(sum(
        high["composite_components"][key] * weight
        for key, weight in {"edge": .35, "probability": .25, "matchup": .25, "market": .15}.items()
    ))
    unknown = game()
    assert unknown["probability_source"] == "normal_total_sigma_14"
    assert "over_price" in unknown["scoring_missing_inputs"]
    assert apply_guardrails(unknown)["composite_score"] == unknown["composite_score"]


def test_odds_value_uses_main_price_without_inventing_alternate_odds():
    expensive = game(over_price=-150, under_price=120)
    cheaper = game(over_price=100, under_price=-110)
    assert cheaper["composite_components"]["market"] > expensive["composite_components"]["market"]
    assert game(over_price=None)["composite_components"]["market"] == 50
    assert "over_price" in game(over_price=0)["scoring_missing_inputs"]


def test_high_total_division_chase_softens_spread_penalty():
    inputs = {"away_team": "DET", "home_team": "CHI", "fd_main": 54,
              "buy_down_over": 51, "ensemble_projection": 62, "spread": -12,
              "away_passing_rank": 1, "home_passing_rank": 1, "model_win_probability": .75}
    division = game(**inputs)
    nondivision = game(**{**inputs, "away_team": "BUF"})
    low_total = game(**{**inputs, "fd_main": 44, "buy_down_over": 41})
    assert division["script_penalty"] < nondivision["script_penalty"]
    assert division["script_penalty"] < low_total["script_penalty"]
    assert division["decision"] == "TOP PRIORITY"
    assert division["composite_score"] > nondivision["composite_score"]


def test_strong_composite_can_play_below_old_edge_cutoff_and_through_risks():
    strong = {f"{side}_{key}": value for side in ("away", "home") for key, value in
              (("explosive_rank", 1), ("passing_rank", 1), ("off_epa_rank", 1),
               ("ppg", 30), ("plays_per_game", 70), ("pace_sec_per_snap", 25),
               ("points_allowed", 28))}
    weak_edge = game(ensemble_projection=42.9, model_win_probability=.8, **strong)
    assert weak_edge["edge"] < 2.5
    assert weak_edge["decision"] == "TOP PRIORITY"
    risks = game(ensemble_projection=100, fd_main=54, buy_down_over=51,
                 away_team="DET", home_team="CHI", spread=-12, first_observed_total=57,
                 roof_status="OUTDOOR", wind_mph=40, precip_probability=100,
                 model_win_probability=.8, **strong)
    assert risks["decision"] == "TOP PRIORITY"
    assert risks["flags"] == []


def test_verified_main_prices_match_selected_book_and_exact_line():
    event = {"away_team": "DET", "home_team": "CHI"}
    markets = {"market_bookmaker": "fanduel", "fd_main": 54}
    odds = [{**event, "bookmakers": [
        {"key": "draftkings", "markets": [{"key": "totals", "outcomes": [
            {"name": "Over", "point": 54, "price": -200}]}]},
        {"key": "fanduel", "markets": [{"key": "totals", "outcomes": [
            {"name": "Over", "point": 51, "price": -150},
            {"name": "Over", "point": 54, "price": -110},
            {"name": "Under", "point": 54, "price": -105}]}]},
    ]}]
    assert production.main_line_prices(event, markets, odds) == {"over_price": -110, "under_price": -105}
    assert production.main_line_prices({**event, "away_team": "BUF"}, markets, odds) == {
        "over_price": None, "under_price": None}


def test_full_slate_keeps_columns_with_one_compact_scored_note():
    rows = [game(matchup="DET @ CHI"), game(matchup="BUF @ NE", game_locked=True),
            game(matchup="NYG @ DAL", buy_down_over=None)]
    table = production.full_slate_table(rows).splitlines()
    assert table[0] == "| ET | Matchup | FD | Buy-3 | Ensemble | Edge | Tier | Notes |"
    assert len(table) == 5
    for line in table[2:]:
        cells = [cell.strip() for cell in line.split("|")[1:-1]]
        assert len(cells) == 8
        assert "(" in cells[6] and ")" in cells[6]
        assert 6 <= len(cells[7].split()) <= 10
        assert not any(character.isdigit() for character in cells[7])
        assert "<br" not in line


def test_composite_ranks_outrank_edge_for_parlay_selection():
    rows = [{"decision": "STRONG LEAN", "composite_score": score, "edge": edge, "game_id": name}
            for name, score, edge in [("low", 66, 5), ("high", 74, 3), ("middle", 70, 4)]]
    assert [row["game_id"] for row in build_parlays(rows)[0]] == ["high", "middle", "low"]


@pytest.mark.parametrize("projection", [-10000, 10000])
def test_composite_stays_bounded_for_extreme_inputs(projection):
    row = game(ensemble_projection=projection, spread=1000, wind_mph=1000,
               first_observed_total=10000)
    assert 0 <= row["composite_score"] <= 100
    assert all(0 <= value <= 100 for value in row["composite_components"].values())


def test_market_anchor_calibrates_and_caps_outlying_projection():
    nyg_sea = game(
        ensemble_projection=47.7,
        fd_main=39.5,
        buy_down_over=36.5,
    )
    atl_cle = game(
        ensemble_projection=44.0,
        fd_main=35.5,
        buy_down_over=32.5,
    )

    assert nyg_sea["adjusted_projection"] == pytest.approx(41.5)
    assert nyg_sea["edge"] == pytest.approx(5.0)
    assert atl_cle["adjusted_projection"] == pytest.approx(37.5)
    assert atl_cle["edge"] == pytest.approx(5.0)


def test_market_anchor_blends_model_and_market_before_edge():
    result = game(
        ensemble_projection=44.0,
        fd_main=45.0,
        buy_down_over=42.0,
    )

    assert result["adjusted_projection"] == pytest.approx(44.75)
    assert result["edge"] == pytest.approx(2.75)


def test_kickoff_format_uses_eastern_time_and_day_labels():
    assert format_kickoff_et("2026-12-13T18:00:00Z") == "Sun 1:00 PM"
    assert format_kickoff_et("2026-12-13T21:05:00Z") == "Sun 4:05 PM"
    assert format_kickoff_et("2026-12-13T21:25:00Z") == "Sun 4:25 PM"
    assert format_kickoff_et("2026-12-14T01:20:00Z") == "Sun 8:20 PM"
    assert format_kickoff_et("2026-12-15T01:15:00Z") == "Mon 8:15 PM"


def test_straight_bets_are_chronological_without_pass_rows():
    games = [
        {"kickoff": "2026-12-14T01:20:00Z", "matchup": "SUN NIGHT", "decision": "LEAN"},
        {"kickoff": "2026-12-13T21:25:00Z", "matchup": "SUN AFTERNOON", "decision": "TOP PRIORITY"},
        {"kickoff": "2026-12-13T18:00:00Z", "matchup": "SUN EARLY", "decision": "STRONG LEAN"},
        {"kickoff": "2026-12-13T19:00:00Z", "matchup": "PASS GAME", "decision": "PASS"},
    ]

    ordered = actionable_straight_bets(games)

    assert [game["matchup"] for game in ordered] == ["SUN EARLY", "SUN AFTERNOON", "SUN NIGHT"]


def test_straight_bet_report_has_rank_and_uses_chronological_et(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    report_games = []
    for kickoff, matchup in (
        ("2099-12-14T01:20:00Z", "SUN NIGHT"),
        ("2099-12-13T21:25:00Z", "SUN AFTERNOON"),
        ("2099-12-13T18:00:00Z", "SUN EARLY"),
    ):
        row = game(
            kickoff=kickoff,
            matchup=matchup,
            fd_main=45.0,
            buy_down_over=42.0,
            ensemble_projection=47.0,
        )
        row["edge"] = {"SUN NIGHT": 4.0, "SUN AFTERNOON": 3.0, "SUN EARLY": 2.0}[matchup]
        row["composite_score"] = {"SUN NIGHT": 73, "SUN AFTERNOON": 72, "SUN EARLY": 71}[matchup]
        report_games.append(row)
    write_outputs(report_games, {
        "season": 2026,
        "week": 14,
        "generated_at": "test",
        "matched_games": 3,
        "espn_events": 3,
        "odds_api_status": "EMPTY",
        "odds_api_status_code": 200,
        "odds_events_returned": 0,
        "odds_key_detected": "missing",
        "odds_sample_bookmaker_keys": [],
        "odds_api_message": None,
    })

    report = Path("results/README.md").read_text()
    section = report.split("## 2. TOP PRIORITY", 1)[0]
    assert "| ET | Rank | Matchup | FD | Buy-3 | Ensemble | Edge | Tier |" in section
    assert "STRONG LEAN (73.0)" in section
    assert section.index("Sun 1:00 PM | #3 | SUN EARLY") < section.index("Sun 4:25 PM | #2 | SUN AFTERNOON")
    assert section.index("Sun 4:25 PM | #2 | SUN AFTERNOON") < section.index("Sun 8:20 PM | #1 | SUN NIGHT")


def test_parlays_only_use_top_priority_and_strong_lean():
    games = [
        {"game_id": "top", "decision": "TOP PRIORITY", "edge": 4.0, "kickoff": "2026-12-13T21:00:00Z", "matchup": "TOP"},
        {"game_id": "strong", "decision": "STRONG LEAN", "edge": 2.0, "kickoff": "2026-12-13T18:00:00Z", "matchup": "STRONG"},
        {"game_id": "lean", "decision": "LEAN", "edge": 1.0, "kickoff": "2026-12-13T19:00:00Z", "matchup": "LEAN"},
        {"game_id": "pass", "decision": "PASS", "edge": 0.1, "kickoff": "2026-12-13T20:00:00Z", "matchup": "PASS"},
    ]

    parlays = build_parlays(games)

    assert [leg["game_id"] for parlay in parlays for leg in parlay] == ["top", "strong"]
    assert all(leg["decision"] in {"TOP PRIORITY", "STRONG LEAN"} for parlay in parlays for leg in parlay)


@pytest.mark.parametrize("decision", ["TOP PRIORITY", "STRONG LEAN", "LEAN", "PASS"])
def test_fewer_than_two_eligible_games_produces_no_parlays(decision):
    eligible = {"TOP PRIORITY", "STRONG LEAN"}
    games = [
        {"decision": decision, "edge": 4.5, "matchup": "ONLY LEG"},
        {"decision": "PASS" if decision in eligible else "LEAN", "edge": 1.0, "matchup": "NOT ELIGIBLE"},
    ]

    assert build_parlays(games) == []


def test_no_parlay_report_shows_fewer_than_two_message(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    write_outputs([], {
        "season": 2026,
        "week": 15,
        "generated_at": "test",
        "matched_games": 0,
        "espn_events": 0,
        "odds_api_status": "EMPTY",
        "odds_api_status_code": 200,
        "odds_events_returned": 0,
        "odds_key_detected": "missing",
        "odds_sample_bookmaker_keys": [],
        "odds_api_message": None,
    })

    report = Path("results/README.md").read_text()

    assert "No valid remaining NFL parlays (fewer than 2 qualifying games)." in report


def test_rotational_defender_out_has_no_opponent_nudge():
    rotational = [{
        "availability": "Out",
        "position": "DE",
        "depth_chart_rank": 2,
        "defensive_snap_share": 0.45,
        "sacks_rank": 4,
        "pressures_rank": 3,
    }]

    away, home, away_nudge, home_nudge = apply_defensive_injury_nudges(
        20.0,
        21.0,
        rotational,
        [],
    )

    assert defensive_injury_nudge(rotational) == 0.0
    assert away == 20.0
    assert home == 21.0
    assert away_nudge == 0.0
    assert home_nudge == 0.0


def test_second_depth_chart_player_is_not_a_crucial_starter():
    second_string = [{
        "availability": "OUT",
        "position": "DE",
        "depth_chart_rank": "#2",
        "defensive_snap_share": 0.90,
        "sacks_rank": 1,
    }]

    assert defensive_injury_nudge(second_string) == 0.0


def test_confirmed_crucial_defender_out_adds_point_seventy_five():
    crucial_starter = [{
        "availability": "Inactive",
        "position": "EDGE",
        "depth_chart_rank": 1,
        "defensive_snap_share": 0.70,
    }]

    away, home, away_nudge, home_nudge = apply_defensive_injury_nudges(
        20.0,
        21.0,
        [],
        crucial_starter,
    )

    assert away_nudge == 0.75
    assert home_nudge == 0.0
    assert away == 20.75
    assert home == 21.0


def test_multiple_crucial_defenders_are_capped_at_one_point_fifty_per_defense():
    crucial_starters = [
        {
            "availability": "OUT",
            "position": "CB",
            "depth_chart_position": "CB1",
            "depth_chart_rank": "#1",
            "defensive_snap_share": 0.80,
        },
        {
            "availability": "INACTIVE",
            "position": "DT",
            "depth_chart_rank": 1,
            "pressures_rank": 2,
        },
        {
            "availability": "OUT",
            "position": "SS",
            "depth_chart_rank": 1,
            "interceptions_rank": 1,
        },
    ]

    away, home, away_nudge, home_nudge = apply_defensive_injury_nudges(
        20.0,
        21.0,
        crucial_starters,
        [],
    )

    assert defensive_injury_nudge(crucial_starters) == 1.50
    assert home_nudge == 1.50
    assert away_nudge == 0.0
    assert away == 20.0
    assert home == 22.5


def test_parlay_tables_include_kickoff_and_sort_each_ticket_chronologically(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    games = [
        {
            **game(game_id="late", kickoff="2026-12-14T01:20:00Z", matchup="LATE"),
            "decision": "TOP PRIORITY",
            "edge": 4.0,
        },
        {
            **game(game_id="early", kickoff="2026-12-13T18:00:00Z", matchup="EARLY"),
            "decision": "STRONG LEAN",
            "edge": 2.0,
        },
    ]
    write_outputs(games, {
        "season": 2026,
        "week": 14,
        "generated_at": "test",
        "matched_games": 2,
        "espn_events": 2,
        "odds_api_status": "EMPTY",
        "odds_api_status_code": 200,
        "odds_events_returned": 0,
        "odds_key_detected": "missing",
        "odds_sample_bookmaker_keys": [],
        "odds_api_message": None,
    })

    report = Path("results/README.md").read_text()
    assert [line for line in report.splitlines() if line.startswith("## ")] == [
        "## 1. Best Individual Straight Bets to Play Today",
        "## 2. TOP PRIORITY and STRONG LEAN",
        "## 3. Ranked zero-overlap parlays",
        "## 4. Secondary LEANS",
        "## Live odds audit",
        "## Full Week Slate Breakdown",
    ]
    parlay_section = report.split("## 3. Ranked zero-overlap parlays", 1)[1]
    assert "| ET | Matchup | FD | Buy-3 | Ensemble | Edge | Tier |" in parlay_section
    assert parlay_section.index("Sun 1:00 PM | EARLY") < parlay_section.index("Sun 8:20 PM | LATE")


def test_started_game_preserves_previous_prediction_and_locks_it():
    current = {
        "game_id": "game-1",
        "kickoff": "2026-12-13T18:00:00Z",
        "ensemble_projection": 40.0,
        "fd_main": 45.0,
        "buy_down_over": 42.0,
    }
    previous = {
        "game_id": "game-1",
        "kickoff": "2026-12-13T18:00:00Z",
        "ensemble_projection": 47.0,
        "adjusted_projection": 46.3,
        "fd_main": 44.5,
        "buy_down_over": 41.5,
        "decision": "TOP PRIORITY",
    }

    frozen = preserve_started_games(
        [current],
        [previous],
        now=datetime(2026, 12, 13, 19, 0, tzinfo=timezone.utc),
    )[0]
    classified = apply_guardrails({**frozen, "game_locked": True})

    assert frozen["ensemble_projection"] == 47.0
    assert frozen["fd_main"] == 44.5
    assert classified["decision"] == "PASS"
    assert "GAME_LOCK" in classified["flags"]


@pytest.mark.parametrize(
    ("week", "saturday"),
    [(15, "2026-12-19"), (16, "2026-12-26"), (17, "2027-01-02")],
)
def test_friday_and_saturday_games_are_published_and_preserved_on_refresh(
    tmp_path, monkeypatch, week, saturday
):
    monkeypatch.chdir(tmp_path)
    sat = datetime.fromisoformat(saturday).replace(tzinfo=timezone.utc)
    clock = [sat - timedelta(days=1) + timedelta(hours=15)]

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz) if tz else clock[0].replace(tzinfo=None)

    monkeypatch.setattr(production, "datetime", FrozenDatetime)
    monkeypatch.setattr(guardrails, "datetime", FrozenDatetime)
    fixtures = [
        ("thu", "BUF", "MIA", sat - timedelta(days=2) + timedelta(hours=23)),
        ("fri", "KC", "DEN", sat - timedelta(days=1) + timedelta(hours=18)),
        ("sat-early", "BAL", "CIN", sat + timedelta(hours=18)),
        ("sat-late", "DAL", "PHI", sat + timedelta(hours=22)),
        ("sun", "GB", "CHI", sat + timedelta(days=1, hours=18)),
        ("mon", "SEA", "SF", sat + timedelta(days=2, hours=23)),
    ]
    events = [
        {
            "game_id": game_id,
            "away_team": away,
            "home_team": home,
            "away_abbreviation": away,
            "home_abbreviation": home,
            "kickoff": kickoff.isoformat(),
        }
        for game_id, away, home, kickoff in fixtures
    ]
    predictions = pd.DataFrame([
        {"away_team": away, "home_team": home, "projection": 47.0}
        for _, away, home, _ in fixtures
    ])
    monkeypatch.setattr(production, "detect_current_slate", lambda: (2026, week, events))
    monkeypatch.setattr(production, "load_predictions", lambda *_: predictions.copy())
    monkeypatch.setattr(production, "pull_fanduel_odds", lambda: ([], {}))
    monkeypatch.setattr(production, "extract_fanduel_markets", lambda *_: {
        production.matchup_key(event["away_team"], event["home_team"]): {
            "fd_main": 44.0, "spread": 3.0,
        }
        for event in events
    })
    monkeypatch.setattr(production, "update_market_log", lambda *_: [])
    monkeypatch.setattr(production, "pull_injuries", lambda: {})
    monkeypatch.setattr(production, "load_context", pd.DataFrame)
    monkeypatch.setattr(production, "load_scoring_ppg", lambda *_: {})
    monkeypatch.setattr(production, "pull_weather", lambda _: {})

    games, audit = production.build_slate(2026, week)
    production.write_outputs(games, audit)
    assert {game["game_id"] for game in games} == {item[0] for item in fixtures}
    assert next(game for game in games if game["game_id"] == "fri")["decision"] != "PASS"
    assert all(game["decision"] != "PASS" for game in games if game["game_id"].startswith("sat"))
    assert "Fri 1:00 PM |" in Path("results/README.md").read_text()
    assert "Sat 1:00 PM |" in Path("results/README.md").read_text()

    predictions.loc[predictions["away_team"].eq("KC"), "projection"] = 40.0
    clock[0] = sat - timedelta(days=1) + timedelta(hours=20, minutes=30)
    games, audit = production.build_slate(2026, week)
    production.write_outputs(games, audit)
    friday = next(game for game in games if game["game_id"] == "fri")
    assert friday["ensemble_projection"] == 47.0
    assert friday["decision"] == "PASS"
    assert "GAME_LOCK" in friday["flags"]

    predictions.loc[predictions["away_team"].eq("BAL"), "projection"] = 40.0
    predictions.loc[predictions["away_team"].eq("DAL"), "projection"] = 50.0
    clock[0] = sat + timedelta(hours=20, minutes=30)
    games, audit = production.build_slate(2026, week)
    production.write_outputs(games, audit)
    published = {game["game_id"]: game for game in json.loads(
        Path("results/nfl_slate.json").read_text()
    )["games"]}
    assert published["fri"]["ensemble_projection"] == 47.0
    assert "GAME_LOCK" in published["fri"]["flags"]
    assert published["sat-early"]["ensemble_projection"] == 47.0
    assert published["sat-early"]["decision"] == "PASS"
    assert "GAME_LOCK" in published["sat-early"]["flags"]
    assert published["sat-late"]["ensemble_projection"] == 50.0
    assert published["sat-late"]["decision"] != "PASS"

    predictions.loc[predictions["away_team"].eq("DAL"), "projection"] = 35.0
    clock[0] = sat + timedelta(days=1, hours=16)
    games, _ = production.build_slate(2026, week)
    friday = next(game for game in games if game["game_id"] == "fri")
    assert friday["ensemble_projection"] == 47.0
    assert "GAME_LOCK" in friday["flags"]
    late = next(game for game in games if game["game_id"] == "sat-late")
    assert late["ensemble_projection"] == 50.0
    assert late["decision"] == "PASS"
    assert "GAME_LOCK" in late["flags"]


def test_complete_live_market_data_does_not_trigger_data_missing():
    result = game(
        ensemble_projection=46.0,
        fd_main=44.0,
        buy_down_over=41.0,
        first_observed_total=44.0,
    )
    assert "DATA_MISSING" not in result["flags"]
    assert result["missing_inputs"] == []


def test_only_projection_and_fanduel_totals_are_critical_inputs():
    result = game(wind_mph=None, spread=None, starting_qb_status=None)
    assert "DATA_MISSING" not in result["flags"]


def test_data_missing_records_exact_missing_fields():
    result = game(fd_main=None, buy_down_over=None)
    assert result["missing_inputs"] == ["fd_main", "buy_down_over"]


def test_odds_falls_back_to_draftkings_when_fanduel_absent(monkeypatch):
    odds_event = {
        "away_team": "Buffalo Bills",
        "home_team": "Green Bay Packers",
        "bookmakers": [
            {
                "key": "draftkings",
                "markets": [
                    {"key": "totals", "outcomes": [
                        {"name": "Over", "point": "47.5"},
                        {"name": "Under", "point": "47.5"},
                    ]},
                    {"key": "spreads", "outcomes": [
                        {"name": "Buffalo Bills", "point": 2.5},
                        {"name": "Green Bay Packers", "point": "-2.5"},
                    ]},
                ],
            },
            {
                "key": "betmgm",
                "markets": [
                    {"key": "totals", "outcomes": [{"name": "Over", "point": 48.5}]},
                    {"key": "spreads", "outcomes": [{"name": "Green Bay Packers", "point": -3.0}]},
                ],
            },
        ],
    }
    monkeypatch.setattr(live_inputs, "pull_fanduel_odds", lambda: ([odds_event], {"status": "OK"}))

    markets = live_inputs.extract_fanduel_markets([])
    lines = market_lines_for_event(markets, {
        "away_abbreviation": "BUF",
        "home_abbreviation": "GB",
    })
    result = game(
        ensemble_projection=49.0,
        fd_main=lines["fd_main"],
        buy_down_over=lines["buy_down_over"],
    )

    assert lines["market_bookmaker"] == "draftkings"
    assert lines["spread_bookmaker"] == "draftkings"
    assert lines["fd_main"] == 47.5
    assert lines["buy_down_over"] == 44.5
    assert "DATA_MISSING" not in result["flags"]


def test_odds_prefers_fanduel_over_draftkings(monkeypatch):
    odds_event = {
        "away_team": "Buffalo Bills",
        "home_team": "Green Bay Packers",
        "bookmakers": [
            {
                "key": "draftkings",
                "markets": [{"key": "totals", "outcomes": [{"name": "Over", "point": 48.5}]}],
            },
            {
                "key": "fanduel",
                "markets": [{"key": "totals", "outcomes": [{"name": "Over", "point": "47.5"}]}],
            },
        ],
    }
    monkeypatch.setattr(live_inputs, "pull_fanduel_odds", lambda: ([odds_event], {"status": "OK"}))

    market = live_inputs.extract_fanduel_markets([])["buf@gb"]

    assert market["fd_main"] == 47.5
    assert market["totals_bookmaker"] == "fanduel"


def test_odds_request_queries_us_markets_without_bookmaker_restriction(monkeypatch):
    requested = {}
    monkeypatch.setenv("ODDS_API_KEY", "test-key")

    def fake_http_json(url):
        requested["url"] = url
        return [], 200

    monkeypatch.setattr(live_inputs, "http_json_with_status", fake_http_json)
    events, diagnostics = live_inputs.pull_fanduel_odds()
    query = parse_qs(urlparse(requested["url"]).query)

    assert query["regions"] == ["us"]
    assert query["markets"] == ["totals,spreads"]
    assert "bookmakers" not in query
    assert events == []
    assert diagnostics["odds_api_status_code"] == 200
    assert diagnostics["odds_key_detected"] == "present"


def test_odds_key_is_stripped_and_empty_response_is_diagnosed(monkeypatch):
    monkeypatch.setenv("ODDS_API_KEY", "  test-key \n")
    requested = {}

    def fake_http_json(url):
        requested["url"] = url
        return [], 200

    monkeypatch.setattr(live_inputs, "http_json_with_status", fake_http_json)
    events, diagnostics = live_inputs.pull_fanduel_odds()
    query = parse_qs(urlparse(requested["url"]).query)

    assert query["apiKey"] == ["test-key"]
    assert diagnostics["odds_api_status"] == "EMPTY"
    assert diagnostics["odds_api_status_code"] == 200
    assert diagnostics["odds_events_returned"] == 0
    assert diagnostics["odds_key_detected"] == "present"
    assert events == []


def test_espn_scoreboard_odds_fill_missing_odds_api_markets():
    scoreboard_events = [{
        "away_team": "Buffalo Bills",
        "home_team": "Green Bay Packers",
        "espn_odds": [
            {
                "provider": {"name": "ESPN BET"},
                "overUnder": "47.5",
                "spread": "-2.5",
            },
        ],
    }]

    markets = live_inputs.extract_fanduel_markets(scoreboard_events, [])

    assert markets["buf@gb"]["fd_main"] == 47.5
    assert markets["buf@gb"]["spread"] == -2.5
    assert markets["buf@gb"]["totals_bookmaker"] == "espn:espn bet"
    assert markets["buf@gb"]["spread_bookmaker"] == "espn:espn bet"
    lines = market_lines_for_event(markets, {
        "away_abbreviation": "BUF",
        "home_abbreviation": "GB",
    })
    guarded = game(
        ensemble_projection=49.0,
        fd_main=lines["fd_main"],
        buy_down_over=lines["buy_down_over"],
    )
    assert lines["fd_main"] == 47.5
    assert lines["buy_down_over"] == 44.5
    assert "DATA_MISSING" not in guarded["flags"]


def test_scoreboard_event_retains_competition_odds_for_fallback(monkeypatch):
    scoreboard = {
        "season": {"year": 2026},
        "week": {"number": 14},
        "events": [{
            "id": "test-game",
            "date": "2026-12-13T18:00:00Z",
            "competitions": [{
                "date": "2026-12-13T18:00:00Z",
                "competitors": [
                    {"homeAway": "away", "team": {"displayName": "Buffalo Bills", "abbreviation": "BUF"}},
                    {"homeAway": "home", "team": {"displayName": "Green Bay Packers", "abbreviation": "GB"}},
                ],
                "odds": [{
                    "provider": {"name": "DraftKings"},
                    "overUnder": "47.5",
                    "spread": "-2.5",
                }],
            }],
        }],
    }
    monkeypatch.setattr(live_inputs, "http_json", lambda _url: scoreboard)

    _season, _week, events = live_inputs.detect_current_slate()

    assert events[0]["espn_odds"] == scoreboard["events"][0]["competitions"][0]["odds"]
    markets = live_inputs.extract_fanduel_markets(events, [])
    assert markets["buf@gb"]["fd_main"] == 47.5
    assert markets["buf@gb"]["spread"] == -2.5


@pytest.mark.parametrize("mode", ["expanded", "rolled_forward", "no_predictions", "expanded_no_predictions"])
def test_friday_and_saturday_odds_games_match_active_espn_window(
    tmp_path, monkeypatch, mode,
):
    monkeypatch.chdir(tmp_path)
    now = datetime(2026, 12, 18, 2, tzinfo=timezone.utc)  # Still Thursday in New York.

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    for module in (production, live_inputs, guardrails):
        monkeypatch.setattr(module, "datetime", FrozenDatetime)

    odds_games = [
        {
            "id": "odds-fri", "away_team": "Kansas City Chiefs",
            "home_team": "Denver Broncos", "commence_time": "2026-12-18T18:00:00Z",
        },
        {
            "id": "odds-sat", "away_team": "Baltimore Ravens",
            "home_team": "Cincinnati Bengals", "commence_time": "2026-12-19T18:00:00Z",
        },
    ]
    for event in odds_games:
        event["bookmakers"] = [{
            "key": "fanduel",
            "markets": [
                {"key": "totals", "outcomes": [{"name": "Over", "point": 44.0}]},
                {"key": "spreads", "outcomes": [{"name": event["home_team"], "point": -3.0}]},
            ],
        }]
    scoreboard_games = [
        {
            "id": event["id"].replace("odds", "espn"),
            "competitions": [{
                "date": event["commence_time"],
                "competitors": [
                    {"homeAway": side, "team": {
                        "displayName": event[f"{side}_team"],
                        "abbreviation": live_inputs.normalize_team(event[f"{side}_team"]),
                    }}
                    for side in ("away", "home")
                ],
            }],
        }
        for event in odds_games
    ]
    unrelated = {
        "id": "next-week",
        "competitions": [{
            "date": "2026-12-27T18:00:00Z",
            "competitors": [
                {"homeAway": "away", "team": {"displayName": "Buffalo Bills", "abbreviation": "BUF"}},
                {"homeAway": "home", "team": {"displayName": "Miami Dolphins", "abbreviation": "MIA"}},
            ],
        }],
    }

    def scoreboard(url):
        assert urlparse(url).path.endswith("/scoreboard")
        assert parse_qs(urlparse(url).query)["dates"] == ["20261215-20261224"]
        events = scoreboard_games + [unrelated] * 14 if mode.startswith("expanded") else [unrelated] * 16
        return {"season": {"year": 2026}, "week": {"number": 16}, "events": events}

    monkeypatch.setattr(live_inputs, "http_json", scoreboard)
    odds_events = odds_games + [
        {**odds_games[0], "id": f"future-{i}", "commence_time": "2027-01-01T18:00:00Z"}
        for i in range(29)
    ]
    monkeypatch.setattr(production, "pull_fanduel_odds", lambda: (
        odds_events, {"odds_api_status": "OK", "odds_events_returned": 31},
    ))
    predictions = pd.DataFrame([
        {"away_team": "KC", "home_team": "DEN", "projection": 47.0},
        {"away_team": "BAL", "home_team": "CIN", "projection": 48.0},
    ]) if "no_predictions" not in mode else pd.DataFrame()
    monkeypatch.setattr(production, "load_predictions", lambda *_: predictions)
    monkeypatch.setattr(production, "pull_injuries", lambda: {})
    monkeypatch.setattr(production, "load_context", pd.DataFrame)
    monkeypatch.setattr(production, "load_scoring_ppg", lambda *_: {})
    monkeypatch.setattr(production, "pull_weather", lambda _: {})

    games, audit = production.build_slate(2026, 15)
    production.write_outputs(games, audit)

    assert audit["odds_events_returned"] == 31
    assert audit["espn_events"] == 16
    assert audit["matched_games"] == len(games) == 2
    assert audit["odds_fallback_events"] == (0 if mode.startswith("expanded") else 2)
    assert {game["matchup"] for game in games} == {"KC @ DEN", "BAL @ CIN"}
    assert {game["game_id"] for game in games} == {
        f"{'espn' if mode.startswith('expanded') else 'odds'}-fri",
        f"{'espn' if mode.startswith('expanded') else 'odds'}-sat",
    }
    assert all(game["fd_main"] == 44.0 and game["spread"] == -3.0 for game in games)
    report = Path("results/README.md").read_text()
    assert "- Matched games: 2" in report
    assert "Fri 1:00 PM" in report and "Sat 1:00 PM" in report
    if "no_predictions" in mode:
        assert all(game["decision"] == "PASS" and "DATA_MISSING" in game["flags"] for game in games)
    else:
        assert all("DATA_MISSING" not in game["flags"] for game in games)
        assert [game["model_projection"] for game in games] == [47.0, 48.0]


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2027, 1, 1, 2, tzinfo=timezone.utc), "20261229-20270107"),
        (datetime(2026, 3, 8, 7, tzinfo=timezone.utc), "20260306-20260315"),
    ],
)
def test_scoreboard_date_window_uses_eastern_calendar(tmp_path, monkeypatch, now, expected):
    monkeypatch.chdir(tmp_path)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(live_inputs, "datetime", FrozenDatetime)
    requested = []

    def scoreboard(url):
        requested.append(url)
        return {"season": {"year": 2026}, "week": {"number": 16}, "events": []}

    monkeypatch.setattr(live_inputs, "http_json", scoreboard)
    assert live_inputs.detect_current_slate()[2] == []
    assert len(requested) == 1
    assert parse_qs(urlparse(requested[0]).query)["dates"] == [expected]


@pytest.mark.parametrize(
    ("updates", "eligible"),
    [
        ({}, True),
        ({"commence_time": "2026-12-25T02:00:00Z"}, True),
        ({"commence_time": "2026-12-25T02:00:01Z"}, False),
        ({"commence_time": "2026-12-18T01:59:59Z"}, False),
        ({"commence_time": "invalid"}, False),
        ({"commence_time": None}, False),
        ({"away_team": ""}, False),
        ({"away_team": None}, False),
        ({"home_team": 123}, False),
        ({"away_team": "Unknown Team"}, False),
        ({"home_team": "KC"}, False),
    ],
)
def test_upcoming_odds_fallback_requires_valid_teams_and_seven_day_kickoff(updates, eligible):
    event = {
        "id": "odds-game", "away_team": "Kansas City Chiefs",
        "home_team": "Denver Broncos", "commence_time": "2026-12-19T18:00:00Z",
        **updates,
    }
    now = datetime(2026, 12, 18, 2, tzinfo=timezone.utc)
    merged = production.include_upcoming_odds_games([], [event, event], now)
    assert len(merged) == int(eligible)
    if eligible:
        assert merged[0]["game_id"] == "odds-game"
        assert merged[0]["away_abbreviation"] == "KC"
        assert merged[0]["home_abbreviation"] == "DEN"
        assert "latitude" not in merged[0] and "roof_status" not in merged[0]


def test_espn_odds_fallback_fills_only_missing_market_fields():
    scoreboard_events = [{
        "away_team": "Buffalo Bills",
        "home_team": "Green Bay Packers",
        "espn_odds": [{
            "provider": {"name": "DraftKings"},
            "overUnder": 46.5,
            "spread": 3.5,
        }],
    }]
    odds_api_events = [{
        "away_team": "Buffalo Bills",
        "home_team": "Green Bay Packers",
        "bookmakers": [{
            "key": "draftkings",
            "markets": [{
                "key": "totals",
                "outcomes": [{"name": "Over", "point": 48}],
            }],
        }],
    }]

    markets = live_inputs.extract_fanduel_markets(scoreboard_events, odds_api_events)

    assert markets["buf@gb"]["fd_main"] == 48.0
    assert markets["buf@gb"]["spread"] == 3.5
    assert markets["buf@gb"]["totals_bookmaker"] == "draftkings"
    assert markets["buf@gb"]["spread_bookmaker"] == "espn:draftkings"


def test_readme_odds_audit_includes_status_key_events_and_sample_books(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    audit = {
        "season": 2026,
        "week": 14,
        "generated_at": "test",
        "matched_games": 0,
        "espn_events": 15,
        "odds_api_status": "EMPTY",
        "odds_api_status_code": 200,
        "odds_events_returned": 0,
        "odds_key_detected": "present",
        "odds_sample_bookmaker_keys": ["draftkings"],
        "odds_api_message": None,
    }

    write_outputs([], audit)

    report = Path("results/README.md").read_text()
    assert "- Odds API status: EMPTY" in report
    assert "- Odds API status code: 200" in report
    assert "- Odds API events returned: 0" in report
    assert "- ESPN events: 15" in report
    assert "- ODDS_API_KEY: present" in report
    assert "- Sample bookmaker keys: draftkings" in report
    assert "- Unmatched sample: events none; odds none; prediction keys none" in report


def test_production_cutoff_tracks_active_week_and_rejects_stale_manual_value():
    assert resolve_slate.production_cutoff(15) == 14
    assert resolve_slate.production_cutoff(15, "14") == 14
    with pytest.raises(ValueError, match="Week 15 requires training cutoff 14; got 13"):
        resolve_slate.production_cutoff(15, "13")


def test_slate_detection_uses_collected_schedule_when_espn_unavailable(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            now = datetime(2026, 12, 19, 17, 41, tzinfo=timezone.utc)
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(live_inputs, "datetime", FrozenDatetime)
    monkeypatch.setattr(live_inputs, "http_json", lambda _: None)
    Path("data/raw").mkdir(parents=True)
    pd.DataFrame([
        {"game_id": "2026_15_SEA_PHI", "espn": "401873125", "game_type": "REG", "week": 15,
         "gameday": "2026-12-19", "gametime": "17:00", "away_team": "SEA", "home_team": "PHI"},
        {"game_id": "2026_16_A_B", "game_type": "REG", "week": 16,
         "gameday": "2026-12-26", "gametime": "13:00", "away_team": "CHI", "home_team": "BUF"},
    ]).to_csv("data/raw/schedule_2026.csv", index=False)
    season, week, events = live_inputs.detect_current_slate()
    assert (season, week, resolve_slate.production_cutoff(week)) == (2026, 15, 14)
    assert len(events) == 1
    assert events[0]["kickoff"] == "2026-12-19T17:00:00-05:00"
    assert events[0]["source"] == "schedule"
    assert events[0]["game_id"] == "401873125"
    path = Path("data/daily_market_log.csv")
    pd.DataFrame([{
        "game_id": "401873125", "away_team": "Seattle Seahawks",
        "home_team": "Philadelphia Eagles", "first_observed_total": 42.0,
    }]).to_csv(path, index=False)
    rows = live_inputs.update_market_log(
        events, {"sea@phi": {"fd_main": 39.5}}, path,
    )
    assert rows[0]["first_observed_total"] == 42.0


@pytest.mark.parametrize(
    ("month", "scoreboard", "expected_season", "expected_week"),
    [
        (1, None, 2026, 18),
        (2, None, 2026, 22),
        (1, {"season": {"year": 2027}, "week": {"number": 1}, "events": []}, 2026, 18),
        (1, {"season": {"year": 2026}, "week": {"number": 1}, "events": []}, 2026, 18),
        (1, {"season": {"year": 2026, "type": 3}, "week": {"number": 1},
             "events": [{"id": "wild-card"}]}, 2026, 19),
        (2, {"season": {"year": 2026, "type": 3}, "week": {"number": 4},
             "events": [{"id": "super-bowl"}]}, 2026, 22),
        (3, None, 2027, 1),
        (12, None, 2027, 1),
    ],
)
def test_season_rollover_without_schedule(
    tmp_path, monkeypatch, month, scoreboard, expected_season, expected_week,
):
    monkeypatch.chdir(tmp_path)
    now = datetime(2027, month, 1, 17, tzinfo=timezone.utc)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(live_inputs, "datetime", FrozenDatetime)
    monkeypatch.setattr(live_inputs, "http_json", lambda _: scoreboard)
    assert live_inputs.detect_season() == expected_season
    season, week, _ = live_inputs.detect_current_slate()
    assert (season, week) == (expected_season, expected_week)


@pytest.mark.parametrize(
    ("now", "expected_week"),
    [
        (datetime(2027, 1, 1, 17, tzinfo=timezone.utc), 18),
        (datetime(2027, 1, 8, 17, tzinfo=timezone.utc), 19),
        (datetime(2027, 2, 1, 17, tzinfo=timezone.utc), 22),
    ],
)
@pytest.mark.parametrize("scoreboard", [None, {"season": {"year": 2027}, "events": []}])
def test_empty_scoreboard_uses_previous_season_schedule(
    tmp_path, monkeypatch, now, expected_week, scoreboard,
):
    monkeypatch.chdir(tmp_path)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(live_inputs, "datetime", FrozenDatetime)
    monkeypatch.setattr(live_inputs, "http_json", lambda _: scoreboard)
    Path("data/raw").mkdir(parents=True)
    pd.DataFrame([
        {"game_id": str(week), "game_type": game_type, "week": week,
         "gameday": gameday, "gametime": "13:00", "away_team": "KC", "home_team": "DEN"}
        for week, game_type, gameday in [
            (18, "REG", "2027-01-03"), (19, "WC", "2027-01-10"), (22, "SB", "2027-02-07"),
        ]
    ]).to_csv("data/raw/schedule_2026.csv", index=False)
    season, week, events = live_inputs.detect_current_slate()
    assert (season, week) == (2026, expected_week)
    assert len(events) == 1
    assert events[0]["game_id"] == str(expected_week)
    assert events[0]["source"] == "schedule"
    assert production.load_week_matchup_keys(season, week) == {"kc@den"}


@pytest.mark.parametrize("schedule_week", [1, 18, 22])
@pytest.mark.parametrize("has_predictions", [False, True])
def test_zero_espn_events_publish_live_odds_despite_stale_schedule(
    tmp_path, monkeypatch, schedule_week, has_predictions,
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["production.py"])
    now = datetime(2027, 1, 1, 17, tzinfo=timezone.utc)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    for module in (live_inputs, production, guardrails):
        monkeypatch.setattr(module, "datetime", FrozenDatetime)
    monkeypatch.setattr(live_inputs, "http_json", lambda _: {"season": {"year": 2027}, "events": []})
    Path("data/raw").mkdir(parents=True)
    pd.DataFrame([{
        "week": schedule_week, "game_type": "REG", "away_team": "CHI", "home_team": "BUF",
    }]).to_csv("data/raw/schedule_2026.csv", index=False)
    # Simulate a schedule with no valid events for the detected slate.
    monkeypatch.setattr(production, "detect_current_slate", lambda: (2026, 18, []))
    predictions = pd.DataFrame([{
        "away_team": "KC", "home_team": "DEN", "projection": 48.0,
    }]) if has_predictions else pd.DataFrame()
    monkeypatch.setattr(production, "load_predictions", lambda *_: predictions)
    event = {
        "id": "live-odds", "away_team": "Kansas City Chiefs", "home_team": "Denver Broncos",
        "commence_time": "2027-01-03T18:00:00Z",
        "bookmakers": [{"key": "fanduel", "markets": [
            {"key": "totals", "outcomes": [{"name": "Over", "point": 44.5}]},
            {"key": "spreads", "outcomes": [{"name": "Denver Broncos", "point": -3.0}]},
        ]}],
    }
    monkeypatch.setattr(production, "pull_fanduel_odds", lambda: ([event, event], {
        "odds_api_status": "OK", "odds_api_status_code": 200, "odds_events_returned": 2,
        "odds_key_detected": "present", "odds_sample_bookmaker_keys": ["fanduel"],
    }))
    monkeypatch.setattr(production, "pull_injuries", lambda: {})
    monkeypatch.setattr(production, "pull_weather", lambda _: {})
    production.main()
    output = json.loads(Path("results/nfl_slate.json").read_text())
    assert (output["season"], output["week"]) == (2026, 18)
    assert len(output["games"]) == 1
    game = output["games"][0]
    assert game["game_id"] == "live-odds"
    assert game["matchup"] == "KC @ DEN"
    assert game["fd_main"] == 44.5
    assert game["model_projection"] == (48.0 if has_predictions else None)
    if not has_predictions:
        assert game["decision"] == "PASS" and "DATA_MISSING" in game["flags"]
    report = Path("results/README.md").read_text()
    assert "- ESPN events: 0" in report
    assert "- Matched games: 1" in report


def test_week_15_generated_predictions_match_live_slate(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    now = datetime(2026, 12, 19, 17, 41, 27, tzinfo=timezone.utc)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)

    monkeypatch.setattr(production, "datetime", FrozenDatetime)
    monkeypatch.setattr(guardrails, "datetime", FrozenDatetime)
    fixtures = [
        ("SEA", "PHI", "Seattle Seahawks", "Philadelphia Eagles", "2026-12-19T22:00:00Z"),
        ("CHI", "BUF", "Chicago Bears", "Buffalo Bills", "2026-12-20T01:20:00Z"),
        ("DAL", "LA", "Dallas Cowboys", "Los Angeles Rams", "2026-12-20T21:25:00Z"),
        ("NE", "KC", "New England Patriots", "Kansas City Chiefs", "2026-12-22T01:15:00Z"),
    ]
    generated = Path("reports/generated")
    generated.mkdir(parents=True)
    pd.DataFrame([
        {"version": version, "week": week, "away_team": away, "home_team": home,
         "projection": projection, "away_projection": 23, "home_projection": 25}
        for away, home, _, _, _ in fixtures
        for version, week, projection in [
            ("ensemble_equal", 15, 48), ("V1_score", 15, 55),
            ("ensemble_equal", 14, 35),
        ]
    ]).to_csv(generated / "advanced_predictions.csv", index=False)
    Path("data/raw").mkdir(parents=True)
    pd.DataFrame([
        {"week": 15, "game_type": "REG", "away_team": away, "home_team": home}
        for away, home, _, _, _ in fixtures
    ] + [{"week": 16, "game_type": "REG", "away_team": "HOU", "home_team": "PHI"}]
    ).to_csv("data/raw/schedule_2026.csv", index=False)
    events = [
        {"game_id": str(i), "away_team": away_name, "home_team": home_name,
         "away_abbreviation": away, "home_abbreviation": home, "kickoff": kickoff}
        for i, (away, home, away_name, home_name, kickoff) in enumerate(fixtures)
    ]
    odds = [
        {"away_team": away_name, "home_team": home_name, "commence_time": kickoff,
         "bookmakers": [{"key": "fanduel", "markets": [
             {"key": "totals", "outcomes": [{"name": "Over", "point": 44.5}]},
             {"key": "spreads", "outcomes": [{"name": home_name, "point": -3}]},
         ]}]}
        for _, _, away_name, home_name, kickoff in fixtures
    ]
    odds.append({"away_team": "Houston Texans", "home_team": "Philadelphia Eagles",
                 "commence_time": "2026-12-25T01:15:00Z"})
    monkeypatch.setattr(production, "detect_current_slate", lambda: (2026, 16, events))
    monkeypatch.setattr(production, "pull_fanduel_odds", lambda: (odds, {}))
    monkeypatch.setattr(production, "pull_injuries", lambda: {})
    monkeypatch.setattr(production, "pull_weather", lambda _: {})

    games, audit = production.build_slate(2026, 15)
    production.write_outputs(games, audit)
    assert audit["week"] == 15
    assert audit["prediction_rows"] == audit["matched_games"] == 4
    assert {g["matchup"] for g in games} == {"SEA @ PHI", "CHI @ BUF", "DAL @ LA", "NE @ KC"}
    assert all(g["model_projection"] == 48 and g["fd_main"] == 44.5 for g in games)
    report = Path("results/README.md").read_text()
    assert all(matchup in report for matchup in ("SEA @ PHI", "CHI @ BUF", "DAL @ LA", "NE @ KC"))
    assert "HOU @ PHI" not in report
    assert "Sat 5:00 PM" in report and "Mon 8:15 PM" in report


def test_zero_match_audit_includes_team_names_and_prediction_keys(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    generated = Path("reports/generated")
    generated.mkdir(parents=True)
    pd.DataFrame([{"week": 15, "away_team": "SEA", "home_team": "PHI", "projection": 48}]
                 ).to_csv(generated / "advanced_predictions.csv", index=False)
    events = [{"game_id": "1", "away_team": "Chicago Bears", "home_team": "Buffalo Bills"}]
    monkeypatch.setattr(production, "detect_current_slate", lambda: (2026, 15, events))
    monkeypatch.setattr(production, "pull_fanduel_odds", lambda: ([], {}))
    monkeypatch.setattr(production, "pull_injuries", lambda: {})
    games, audit = production.build_slate(2026, 15)
    production.write_outputs(games, audit)
    assert audit["matched_games"] == 0
    assert "Chicago Bears @ Buffalo Bills (chi@buf)" in Path("results/README.md").read_text()
    assert "prediction keys sea@phi" in Path("results/README.md").read_text()


@pytest.mark.parametrize(("prediction_rows", "matched_games"), [(0, 0), (1, 0)])
def test_production_exits_after_writing_an_unusable_slate(
    tmp_path, monkeypatch, prediction_rows, matched_games
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["production.py", "--season", "2026", "--week", "15"])
    monkeypatch.setattr(production, "detect_current_slate", lambda: (2026, 15, []))
    audit = {
        "season": 2026, "week": 15, "generated_at": "test",
        "prediction_rows": prediction_rows, "matched_games": matched_games,
        "odds_api_status": "OK", "odds_api_status_code": 200, "odds_events_returned": 0,
        "espn_events": 0, "odds_key_detected": "present", "odds_sample_bookmaker_keys": [],
    }
    monkeypatch.setattr(production, "build_slate", lambda *_: ([], audit))
    with pytest.raises(SystemExit, match="no matched games"):
        production.main()
    assert Path("results/README.md").exists()


@pytest.mark.parametrize("source", ["espn", "schedule"])
def test_missing_predictions_still_produce_a_pass_slate(tmp_path, monkeypatch, source):
    monkeypatch.chdir(tmp_path)
    events = [{"game_id": "1", "away_team": "Chicago Bears", "home_team": "Buffalo Bills",
               "away_abbreviation": "CHI", "home_abbreviation": "BUF",
               "kickoff": "2099-12-20T18:00:00Z", "source": source}]
    monkeypatch.setattr(production, "detect_current_slate", lambda: (2026, 15, events))
    monkeypatch.setattr(production, "pull_fanduel_odds", lambda: ([], {}))
    monkeypatch.setattr(production, "pull_injuries", lambda: {})
    monkeypatch.setattr(production, "pull_weather", lambda _: {})
    monkeypatch.setattr(production, "update_market_log", lambda *_: [])
    Path("data/raw").mkdir(parents=True)
    pd.DataFrame([{"week": 15, "game_type": "REG", "away_team": "CHI", "home_team": "BUF"}]
                 ).to_csv("data/raw/schedule_2026.csv", index=False)
    games, audit = production.build_slate(2026, 15)
    production.write_outputs(games, audit)
    assert [game["decision"] for game in games] == ["PASS"]
    assert Path("results/README.md").exists()


def test_missing_odds_key_is_reported_without_request(monkeypatch):
    monkeypatch.delenv("ODDS_API_KEY", raising=False)

    def fail_request(*_args, **_kwargs):
        raise AssertionError("unexpected request without API key")

    monkeypatch.setattr(live_inputs, "http_json_with_status", fail_request)

    events, diagnostics = live_inputs.pull_fanduel_odds()

    assert events == []
    assert diagnostics["odds_key_detected"] == "missing"
    assert diagnostics["odds_api_status"] == "NO_KEY"
    assert diagnostics["odds_api_status_code"] is None
