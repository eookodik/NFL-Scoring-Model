import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.guardrails import apply_guardrails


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
    result = game(starting_qb_status="OUT")
    assert result["qb_deduction"] == 6.0
    assert result["adjusted_projection"] == 42.0
    assert "QB_OUT" in result["flags"]
    assert result["decision"] == "PASS"


def test_doubtful_qb_deducts_four_and_a_half():
    result = game(starting_qb_status="DOUBTFUL")
    assert result["qb_deduction"] == 4.5
    assert "QB_OUT" in result["flags"]
    assert result["decision"] == "PASS"


def test_anti_steam_downgrades_to_pass():
    result = game(first_observed_total=47.0, fd_main=45.0, buy_down_over=42.0)
    assert "ANTI_STEAM" in result["flags"]
    assert result["decision"] == "PASS"


def test_blowout_excludes_top_tier():
    result = game(spread=11.0, ensemble_projection=50.0)
    assert "BLOWOUT" in result["flags"]
    assert result["decision"] == "PASS"
    assert result["top_tier"] is False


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
        starting_qb_status="OUT",
    )
    assert {"QB_OUT", "QB_PRESSURE", "RED_ZONE", "HIGH_WIND", "BLOWOUT"} <= set(result["flags"])
    assert result["decision"] != "TOP PRIORITY"
    assert result["top_tier"] is False


def test_game_lock_freezes_action():
    result = game(game_locked=True)
    assert "GAME_LOCK" in result["flags"]
    assert result["decision"] == "PASS"


def test_recalibrated_edge_thresholds():
    assert game(ensemble_projection=44.5)["decision"] == "TOP PRIORITY"
    assert game(ensemble_projection=43.5)["decision"] == "STRONG LEAN"
    assert game(ensemble_projection=42.5)["decision"] == "LEAN"
    assert game(ensemble_projection=42.49)["decision"] == "PASS"


def test_moderate_guardrail_downgrades_one_tier():
    assert game(ensemble_projection=44.5, wind_mph=16)["decision"] == "STRONG LEAN"
    assert game(ensemble_projection=43.5, wind_mph=16)["decision"] == "LEAN"
    assert game(ensemble_projection=42.5, wind_mph=16)["decision"] == "PASS"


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
