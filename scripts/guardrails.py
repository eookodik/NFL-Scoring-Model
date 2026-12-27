"""Production decision guardrails for NFL total recommendations."""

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
HARD_GUARDRAILS = {"ANTI_STEAM", "BLOWOUT", "DATA_MISSING", "GAME_LOCK",
                   "BLOCKED_GRINDER", "BLOCKED_RUN_CLOCK"}
MODERATE_GUARDRAILS = {"QB_PRESSURE", "RED_ZONE", "HIGH_WIND"}
TOP_PRIORITY_EDGE = 4.50
STRONG_LEAN_EDGE = 3.50
LEAN_EDGE = 2.50
ELITE_OFFENSE_PPG = 27.0
GRINDER_SECONDS_PER_SNAP = 29.5
GRINDER_BOTTOM_PACE_RANK = 23
GRINDER_POINTS_ALLOWED = 20.5
RUN_CLOCK_SPREAD = 10.5
BLOCK_TAGS = {"BLOCKED_GRINDER": "[BLOCKED: Slow Grinder]",
              "BLOCKED_RUN_CLOCK": "[BLOCKED: Run-Clock Script]"}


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


def _slow_grinder_side(game: Mapping, side: str) -> bool:
    pace = _number(game.get(f"{side}_pace_sec_per_snap"))
    rank = _number(game.get(f"{side}_pace_rank"))
    form = game.get(f"{side}_rolling_form") or {}
    allowed = _number(form.get("allowed_ppg"))
    return (pace is not None and pace >= GRINDER_SECONDS_PER_SNAP
            and rank is not None and rank >= GRINDER_BOTTOM_PACE_RANK
            and allowed is not None and allowed <= GRINDER_POINTS_ALLOWED)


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

    first_total = _number(row.get("first_observed_total"))
    if first_total is not None and main_total is not None and first_total - main_total >= 1.5:
        flags.append("ANTI_STEAM")

    if is_backup_qb(row) and bool(row.get("opponent_top10_pressure")):
        flags.append("QB_PRESSURE")

    if bool(row.get("home_bottom10_rz")) and bool(row.get("away_bottom10_rz")):
        flags.append("RED_ZONE")

    wind = _number(row.get("wind_mph"))
    if wind is not None and wind >= 15 and venue(row.get("roof_status")) != "INDOOR":
        flags.append("HIGH_WIND")

    if all(_slow_grinder_side(row, side) for side in ("away", "home")):
        flags.append("BLOCKED_GRINDER")

    spread = abs(signed_spread) if signed_spread is not None else 0
    favorite_ppg = favorite_offense_ppg(row, signed_spread)
    if spread >= RUN_CLOCK_SPREAD:
        flags.append("BLOWOUT")
        favorite = "home" if signed_spread < 0 else "away"
        underdog = "away" if favorite == "home" else "home"
        defense_rank = _number(row.get(f"{favorite}_scoring_defense_rank"))
        if (_named_qb_out(row, underdog)
                and str(row.get(f"{underdog}_starting_qb_status")).upper() in {"OUT", "INACTIVE"}
                and defense_rank is not None and defense_rank <= 10):
            flags.append("BLOCKED_RUN_CLOCK")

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

    hard_guardrails = HARD_GUARDRAILS.intersection(flags)
    league_ppg = _number(row.get("league_ppg"))
    high_offense_blowout = (
        "BLOWOUT" in flags
        and favorite_ppg is not None
        and favorite_ppg >= ELITE_OFFENSE_PPG
        and (league_ppg is None or favorite_ppg >= league_ppg)
        and buy_down is not None
        and buy_down <= 42.5
    )
    above_average_blowout = (
        "BLOWOUT" in flags and buy_down is not None and buy_down <= 42.5
        and favorite_ppg is not None and league_ppg is not None and favorite_ppg >= league_ppg
    )
    blocking_hard_guardrails = set(hard_guardrails)
    if high_offense_blowout or above_average_blowout:
        blocking_hard_guardrails.remove("BLOWOUT")
    if high_offense_blowout:
        flags.append("BLOWOUT_HIGH_OFFENSE")

    if blocking_hard_guardrails:
        decision = PASS
    elif edge is not None and edge >= TOP_PRIORITY_EDGE:
        decision = TOP_PRIORITY
    elif edge is not None and edge >= STRONG_LEAN_EDGE:
        decision = STRONG_LEAN
    elif edge is not None and edge >= LEAN_EDGE:
        decision = LEAN
    else:
        decision = PASS

    if high_offense_blowout and decision != PASS:
        decision = {TOP_PRIORITY: STRONG_LEAN, STRONG_LEAN: LEAN, LEAN: PASS}[decision]

    if decision != PASS and MODERATE_GUARDRAILS.intersection(flags):
        decision = {
            TOP_PRIORITY: STRONG_LEAN,
            STRONG_LEAN: LEAN,
            LEAN: PASS,
        }[decision]

    top_tier = decision in (TOP_PRIORITY, STRONG_LEAN)

    reason_tags = list(context["tags"]) + [BLOCK_TAGS[flag] for flag in BLOCK_TAGS if flag in flags]
    row.update({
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
        "elite_blowout_override": high_offense_blowout,
        "flags": flags,
        "missing_inputs": missing,
        "decision": decision,
        "top_tier": top_tier,
    })
    return row


def classify_slate(games: Iterable[Mapping]) -> list[dict]:
    return [apply_guardrails(game) for game in games]
