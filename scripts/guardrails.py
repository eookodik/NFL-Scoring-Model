"""Continuous composite scoring around the unchanged NFL projection engine."""

from __future__ import annotations

from datetime import datetime, timezone
import math
from typing import Iterable, Mapping

try:
    from .contextual import contextual_adjustments, venue
except ImportError:
    from contextual import contextual_adjustments, venue

TOP_PRIORITY = "TOP PRIORITY"
STRONG_LEAN = "STRONG LEAN"
LEAN = "LEAN"
PASS = "PASS"
COMPOSITE_WEIGHTS = {"edge": 0.35, "probability": 0.25, "matchup": 0.25, "market": 0.15}
DIVISIONS = (
    {"BUF", "MIA", "NE", "NYJ"}, {"BAL", "CIN", "CLE", "PIT"},
    {"HOU", "IND", "JAX", "TEN"}, {"DEN", "KC", "LV", "LAC"},
    {"DAL", "NYG", "PHI", "WAS"}, {"CHI", "DET", "GB", "MIN"},
    {"ATL", "CAR", "NO", "TB"}, {"ARI", "LA", "LAR", "SF", "SEA"},
)


def _number(value, default=None):
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def is_backup_qb(game: Mapping) -> bool:
    return bool(game.get("backup_qb") or game.get("is_backup_qb"))


def _first_number(row: Mapping, names: tuple[str, ...]):
    for name in names:
        value = _number(row.get(name))
        if value is not None:
            return value
    return None


def favorite_offense_ppg(game: Mapping, spread: float | None) -> float | None:
    explicit = _first_number(
        game,
        (
            "favorite_ppg",
            "favorite_offense_ppg",
            "heavy_favorite_ppg",
            "opponent_offense_ppg",
            "opponent_ppg",
        ),
    )
    if explicit is not None:
        return explicit
    if spread is None:
        return None

    side = "home" if spread <= 0 else "away"
    aliases = (
        f"{side}_ppg",
        f"{side}_offense_ppg",
        f"{side}_scoring_ppg",
        f"{side}_points_per_game",
    )
    return _first_number(game, aliases)


def _bounded(value: float) -> float:
    return min(100.0, max(0.0, value))


def composite_tier(score: float) -> str:
    if score >= 75:
        return TOP_PRIORITY
    if score >= 65:
        return STRONG_LEAN
    if score >= 58:
        return LEAN
    return PASS


def _implied_probability(price) -> float | None:
    price = _number(price)
    if price is None or abs(price) < 100:
        return None
    return -price / (100 - price) if price < 0 else 100 / (price + 100)


def composite_scores(game: Mapping, edge: float | None) -> dict:
    missing = []
    probability = (None if game.get("probability_source") == "normal_total_sigma_14"
                   else _number(game.get("model_win_probability")))
    if probability is None or not 0 <= probability <= 1:
        missing.append("model_win_probability")
        # Transparent distribution heuristic, not a fitted/calibrated win probability.
        probability = None if edge is None else 0.5 * (1 + math.erf(edge / (14 * math.sqrt(2))))
        probability_source = "normal_total_sigma_14" if edge is not None else "unavailable"
    else:
        probability_source = "provided"

    signals = []
    for side in ("away", "home"):
        for key in ("explosive_rank", "passing_rank", "off_epa_rank"):
            rank = _number(game.get(f"{side}_{key}"))
            if rank is not None:
                signals.append(_bounded(100 * (32 - rank) / 31))
            else:
                signals.append(50.0)
                missing.append(f"{side}_{key}")
        for key, center, scale in (("ppg", 22.5, 4), ("plays_per_game", 64, 5),
                                    ("pace_sec_per_snap", 28, -10)):
            value = _number(game.get(f"{side}_{key}"))
            if value is None:
                signals.append(50.0)
                missing.append(f"{side}_{key}")
            else:
                signals.append(_bounded(50 + (value - center) * scale))
        form = game.get(f"{side}_rolling_form") or {}
        allowed = _number(form.get("allowed_ppg"), _number(game.get(f"{side}_points_allowed")))
        if allowed is not None:
            signals.append(_bounded(50 + (allowed - 22.5) * 4))
        else:
            signals.append(50.0)
            missing.append(f"{side}_allowed_ppg")
    # Unknown factors stay neutral; missing evidence cannot become a positive signal.
    matchup = sum(signals) / len(signals) if signals else 50.0
    spread = abs(_number(game.get("spread"), 0))
    if _number(game.get("spread")) is None:
        missing.append("spread")
    if venue(game.get("roof_status")) == "UNKNOWN":
        missing.append("roof_status")
    total = _number(game.get("fd_main"), 44)
    away, home = (str(game.get(f"{side}_team") or "").upper() for side in ("away", "home"))
    division = any(away in group and home in group and away != home for group in DIVISIONS)
    high_total = min(1.0, max(0.0, (total - 44) / 10))
    dog = "away" if _number(game.get("spread"), 0) < 0 else "home"
    passing_rank = _number(game.get(f"{dog}_passing_rank"))
    passing = 0.0 if passing_rank is None else _bounded(100 * (32 - passing_rank) / 31) / 100
    script_penalty = min(25.0, spread * 1.25) * (1 - 0.75 * division * high_total * passing)
    dog_epa = _number(game.get(f"{dog}_off_epa_rank"))
    if dog_epa is not None:
        script_penalty += min(10.0, spread / 2) * max(0.0, (dog_epa - 16) / 16)
    if game.get(f"{dog}_backup_qb") or _named_qb_out(game, dog):
        script_penalty += min(10.0, spread / 2)
    matchup -= script_penalty
    if is_backup_qb(game) and game.get("opponent_top10_pressure"):
        matchup -= 8
    matchup -= 4 * sum(bool(game.get(f"{side}_bottom10_rz")) for side in ("away", "home"))

    first, main = _number(game.get("first_observed_total")), _number(game.get("fd_main"))
    movement = 0.0 if first is None or main is None else main - first
    if first is None:
        missing.append("first_observed_total")
    market = 50 + min(20.0, max(-20.0, movement * 5))
    if venue(game.get("roof_status")) != "INDOOR":
        wind = _number(game.get("wind_mph"))
        precip = _number(game.get("precip_probability"))
        if wind is None:
            missing.append("wind_mph")
        else:
            market -= min(30.0, max(0.0, min(wind, 30)) ** 2 / 30)
        if precip is None:
            missing.append("precip_probability")
        else:
            # Open-Meteo supplies percentages, including values of zero and one.
            market -= min(12.0, max(0.0, precip) * 0.12)
    implied = _implied_probability(game.get("over_price"))
    under_implied = _implied_probability(game.get("under_price"))
    if implied is None:
        missing.append("over_price")
    elif probability is not None:
        # Main-line prices are not verified prices for the hypothetical buy-down.
        buy_down = _number(game.get("buy_down_over"))
        main_edge = None if edge is None or main is None or buy_down is None else edge - (main - buy_down)
        main_probability = None if main_edge is None else 0.5 * (1 + math.erf(main_edge / (14 * math.sqrt(2))))
        if main_probability is not None:
            market += min(20.0, max(-20.0, (main_probability - implied) * 100))
        if under_implied is not None:
            market -= max(0.0, implied + under_implied - 1) * 100
    if under_implied is None:
        missing.append("under_price")
    components = {
        "edge": 50.0 if edge is None else _bounded(50 + edge * 10),
        "probability": 50.0 if probability is None else _bounded(50 + (probability - 0.5) * 250),
        "matchup": _bounded(matchup),
        "market": _bounded(market),
    }
    score = sum(components[key] * weight for key, weight in COMPOSITE_WEIGHTS.items())
    return {"composite_score": score, "composite_components": components,
            "composite_weights": dict(COMPOSITE_WEIGHTS), "model_win_probability": probability,
            "probability_source": probability_source, "scoring_missing_inputs": missing,
            "division_matchup": division, "script_penalty": script_penalty}


def _named_qb_out(game: Mapping, side: str) -> bool:
    status = str(game.get(f"{side}_starting_qb_status") or "").upper()
    verification = game.get(f"{side}_qb_verification")
    return (bool(game.get(f"{side}_starting_qb_name"))
            and status in {"OUT", "INACTIVE", "DOUBTFUL"}
            and verification not in {"UNAVAILABLE", "UNCONFIRMED"})


def chase_script(game: Mapping, spread: float | None) -> tuple[float, str | None]:
    if spread is None or abs(spread) < 2:
        return 0.0, None
    favorite = "home" if spread < 0 else "away"
    underdog = "away" if favorite == "home" else "home"
    status = str(game.get(f"{underdog}_starting_qb_status") or "").upper()
    verification = game.get(f"{underdog}_qb_verification")
    if status not in {"ACTIVE", "AVAILABLE", "CLEARED"} and verification != "STARTER_NOT_LISTED":
        return 0.0, None
    if _named_qb_out(game, favorite):
        return 0.0, None
    ppg = _number(game.get(f"{favorite}_ppg"))
    rank = _number(game.get(f"{favorite}_yards_per_play_rank"))
    if not ((ppg is not None and ppg >= 26.5) or (rank is not None and rank <= 8)):
        return 0.0, None
    boost = 3.0 if (ppg is not None and ppg >= 30) or (rank is not None and rank <= 3) else (
        2.0 if (ppg is not None and ppg >= 28) or (rank is not None and rank <= 5) else 1.5)
    return boost, favorite


def apply_qb_out(game: Mapping) -> tuple[float, list[str]]:
    deductions = []
    for side in ("away", "home"):
        if not _named_qb_out(game, side):
            continue
        opponent = "home" if side == "away" else "away"
        status = str(game.get(f"{opponent}_starting_qb_status") or "").upper()
        healthy = (status in {"ACTIVE", "AVAILABLE", "CLEARED"}
                   or game.get(f"{opponent}_qb_verification") == "STARTER_NOT_LISTED")
        ppg = _number(game.get(f"{opponent}_ppg"))
        rank = _number(game.get(f"{opponent}_yards_per_play_rank"))
        scoring = (ppg is not None and ppg >= 26.5) or (rank is not None and rank <= 8)
        deduction = 4.5 if str(game.get(f"{side}_starting_qb_status")).upper() == "DOUBTFUL" else 6.0
        deductions.append(deduction / 2 if healthy and scoring else deduction)
    return sum(deductions), ["QB_OUT"] if deductions else []


def apply_guardrails(game: Mapping) -> dict:
    row = dict(game)
    flags: list[str] = []

    qb_deduction, qb_flags = apply_qb_out(row)
    flags.extend(qb_flags)

    projection = _number(row.get("ensemble_projection"), _number(row.get("projection")))
    buy_down = _number(row.get("buy_down_over"))
    main_total = _number(row.get("fd_main"))
    context = contextual_adjustments(row)
    signed_spread = _number(row.get("spread"))
    chase_boost, chase_favorite = chase_script(row, signed_spread)
    effective_style = _number(row.get("style_adjustment"), 0.0)
    effective_style = min(2.5, max(-2.5, effective_style))
    if chase_boost:
        effective_style = max(0.0, effective_style)
    uncapped_projection = projection
    if projection is not None and main_total is not None:
        projection = 0.25 * projection + 0.75 * main_total
        upper_bound = main_total + 5.0
        if buy_down is not None:
            upper_bound = min(upper_bound, buy_down + 5.0)
        projection += effective_style + chase_boost
        projection += context["total"]
        uncapped_projection = projection
        projection = min(max(projection, main_total - 5.0), upper_bound)
    elif projection is not None:
        projection += context["total"]
        uncapped_projection = projection
    if projection is not None:
        projection -= qb_deduction

    edge = None if projection is None or buy_down is None else projection - buy_down

    favorite_ppg = favorite_offense_ppg(row, signed_spread)

    projection_input = row.get("ensemble_projection")
    if _number(projection_input) is None:
        projection_input = row.get("projection")
    critical = {
        "ensemble_projection": projection_input,
        "fd_main": row.get("fd_main"),
        "buy_down_over": row.get("buy_down_over"),
    }
    missing = [name for name, value in critical.items() if _number(value) is None]
    if missing:
        flags.append("DATA_MISSING")

    kickoff = row.get("kickoff")
    locked = bool(row.get("game_locked"))
    if isinstance(kickoff, str) and kickoff:
        try:
            parsed = datetime.fromisoformat(kickoff.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            locked = locked or parsed <= datetime.now(timezone.utc)
        except ValueError:
            pass
    if locked:
        flags.append("GAME_LOCK")

    scoring = composite_scores(row, edge)
    decision = composite_tier(scoring["composite_score"])
    if missing or locked:
        decision = PASS

    top_tier = decision in (TOP_PRIORITY, STRONG_LEAN)

    reason_tags = list(context["tags"])
    row.update({
        **scoring,
        "reason_tags": reason_tags,
        "qb_deduction": qb_deduction,
        "chase_script_boost": chase_boost,
        "chase_script_favorite": chase_favorite,
        "effective_style_adjustment": effective_style,
        "adjusted_projection": projection,
        "contextual_adjustments": context,
        "contextual_adjustment": context["total"],
        "projection_cap_effect": None if projection is None or uncapped_projection is None else
            projection + qb_deduction - uncapped_projection,
        "edge": edge,
        "favorite_offense_ppg": favorite_ppg,
        "elite_blowout_override": False,
        "flags": flags,
        "missing_inputs": missing,
        "decision": decision,
        "top_tier": top_tier,
    })
    return row


def classify_slate(games: Iterable[Mapping]) -> list[dict]:
    return [apply_guardrails(game) for game in games]
