"""Production decision guardrails for NFL total recommendations."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Iterable, Mapping


TOP_PRIORITY = "TOP PRIORITY"
STRONG_LEAN = "STRONG LEAN"
LEAN = "LEAN"
PASS = "PASS"
HARD_GUARDRAILS = {"QB_OUT", "ANTI_STEAM", "BLOWOUT", "DATA_MISSING", "GAME_LOCK"}
MODERATE_GUARDRAILS = {"QB_PRESSURE", "RED_ZONE", "HIGH_WIND"}
TOP_PRIORITY_EDGE = 4.50
STRONG_LEAN_EDGE = 3.50
LEAN_EDGE = 2.50


def _number(value, default=None):
    try:
        result = float(value)
        return result if result == result else default
    except (TypeError, ValueError):
        return default


def starting_qb_status(game: Mapping) -> str:
    value = game.get("starting_qb_status") or game.get("away_starting_qb_status") or game.get("home_starting_qb_status")
    return str(value or "").strip().upper()


def is_backup_qb(game: Mapping) -> bool:
    return bool(game.get("backup_qb") or game.get("is_backup_qb"))


def apply_qb_out(game: Mapping) -> tuple[float, list[str]]:
    status = starting_qb_status(game)
    if status == "OUT":
        return 6.0, ["QB_OUT"]
    if status == "DOUBTFUL":
        return 4.5, ["QB_OUT"]
    return 0.0, []


def apply_guardrails(game: Mapping) -> dict:
    row = dict(game)
    flags: list[str] = []

    qb_deduction, qb_flags = apply_qb_out(row)
    flags.extend(qb_flags)

    projection = _number(row.get("ensemble_projection"), _number(row.get("projection")))
    buy_down = _number(row.get("buy_down_over"))
    main_total = _number(row.get("fd_main"))
    if projection is not None and main_total is not None:
        projection = 0.65 * projection + 0.35 * main_total
        upper_bound = main_total + 5.0
        if buy_down is not None:
            upper_bound = min(upper_bound, buy_down + 5.0)
        projection = min(max(projection, main_total - 5.0), upper_bound)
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
    if wind is not None and wind >= 15:
        flags.append("HIGH_WIND")

    spread = abs(_number(row.get("spread"), 0.0))
    if spread >= 10.5:
        flags.append("BLOWOUT")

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

    if HARD_GUARDRAILS.intersection(flags):
        decision = PASS
    elif edge is not None and edge >= TOP_PRIORITY_EDGE:
        decision = TOP_PRIORITY
    elif edge is not None and edge >= STRONG_LEAN_EDGE:
        decision = STRONG_LEAN
    elif edge is not None and edge >= LEAN_EDGE:
        decision = LEAN
    else:
        decision = PASS

    if decision != PASS and MODERATE_GUARDRAILS.intersection(flags):
        decision = {
            TOP_PRIORITY: STRONG_LEAN,
            STRONG_LEAN: LEAN,
            LEAN: PASS,
        }[decision]

    top_tier = decision in (TOP_PRIORITY, STRONG_LEAN)

    row.update({
        "qb_deduction": qb_deduction,
        "adjusted_projection": projection,
        "edge": edge,
        "flags": flags,
        "missing_inputs": missing,
        "decision": decision,
        "top_tier": top_tier,
    })
    return row


def classify_slate(games: Iterable[Mapping]) -> list[dict]:
    return [apply_guardrails(game) for game in games]
