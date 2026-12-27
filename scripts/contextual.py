"""Auditable point adjustments for venue, weather, personnel, and recent form."""

import math
from pathlib import Path

import pandas as pd


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def confirmed(value):
    return str(value).strip().upper() in {"TRUE", "1", "1.0", "YES"}


def venue(roof):
    roof = str(roof or "").strip().upper()
    if roof in {"DOME", "DOMED", "INDOOR", "CLOSED"}:
        return "INDOOR"
    if roof in {"OUTDOOR", "OUTDOORS", "OPEN"}:
        return "OUTDOOR"
    return "UNKNOWN"


def weather_deductions(weather):
    """Per-offense points; only verified outdoor exposure incurs deductions."""
    result = {"wind": 0.0, "precipitation": 0.0, "cold": 0.0}
    if venue(weather.get("roof_status")) != "OUTDOOR":
        return result
    wind = number(weather.get("wind_mph"))
    precip = number(weather.get("precipitation_mm"))
    temp = number(weather.get("temperature_f"))
    if wind is not None and wind >= 12:
        result["wind"] = min(3.0, 1.0 + (wind - 12) / 8)
    if precip is not None and precip > 0:
        result["precipitation"] = 1.0 if precip < 2.5 else 1.5
    if temp is not None and temp <= 32:
        result["cold"] = 0.5 if temp > 20 else 1.0
    return result


def load_rolling_form(season, week):
    path = Path(f"data/raw/schedule_{season}.csv")
    if not path.exists():
        return {}
    schedule = pd.read_csv(path)
    required = {"game_id", "week", "away_team", "home_team", "away_score", "home_score"}
    if not required.issubset(schedule):
        return {}
    history = schedule[schedule.week.lt(week) & schedule.away_score.notna()
                       & schedule.home_score.notna()].copy()
    if "game_type" in history:
        history = history[history.game_type.eq("REG")]
    history = history.sort_values(["week", "gameday"] if "gameday" in history else ["week"])
    rows = []
    for game in history.to_dict("records"):
        weather = {"roof_status": game.get("roof"), "wind_mph": game.get("wind"),
                   "temperature_f": game.get("temp"), "precipitation_mm": game.get("precipitation_mm")}
        restoration = sum(weather_deductions(weather).values())
        complete = venue(weather["roof_status"]) == "INDOOR" or (
            venue(weather["roof_status"]) == "OUTDOOR"
            and all(number(weather[key]) is not None
                    for key in ("wind_mph", "temperature_f", "precipitation_mm")))
        for side in ("away", "home"):
            rows.append({"team": str(game[f"{side}_team"]).upper(),
                         "game_id": game["game_id"], "points": game[f"{side}_score"],
                         "restoration": restoration, "weather_complete": complete})
    if not rows:
        return {}
    frame = pd.DataFrame(rows).groupby("team", sort=False).tail(5)
    return {team: {"games": len(group), "raw_ppg": float(group.points.mean()),
                   "normalized_ppg": float((group.points + group.restoration).mean()),
                   "restoration": float(group.restoration.mean()),
                   "weather_complete_games": int(group.weather_complete.sum()),
                   "game_ids": group.game_id.tolist()}
            for team, group in frame.groupby("team")}


def missing_starters(defenders):
    groups = {"db": set(), "front_seven": set()}
    for index, row in enumerate(defenders):
        status = str(row.get("availability") or row.get("status") or "").upper()
        if status not in {"OUT", "INACTIVE"} or number(row.get("depth_chart_rank")) != 1:
            continue
        position = str(row.get("position") or row.get("player_role") or "").upper()
        group = ("db" if position in {"CB", "CB1", "CB2", "S", "FS", "SS"} else
                 "front_seven" if position in {"DE", "EDGE", "DT", "NT", "DL", "LB", "ILB", "OLB", "MLB"} else None)
        if group:
            groups[group].add(str(row.get("player_id") or row.get("athlete_id") or index))
    return {key: len(value) for key, value in groups.items()}


def contextual_adjustments(game):
    weather = weather_deductions(game)
    indoor = venue(game.get("roof_status")) == "INDOOR"
    audit = {"venue": venue(game.get("roof_status")), "weather": weather, "teams": {}}
    total = 0.0
    for side in ("away", "home"):
        rank = number(game.get(f"{side}_passing_rank"))
        franchise = confirmed(game.get(f"{side}_franchise_qb"))
        receivers = confirmed(game.get(f"{side}_top2_wrs_healthy"))
        passing = confirmed(game.get(f"{side}_passing_core_healthy"))
        rushing = confirmed(game.get(f"{side}_rushing_core_healthy"))
        qb_status = str(game.get(f"{side}_starting_qb_status") or "").upper()
        unavailable = qb_status in {"OUT", "DOUBTFUL", "INACTIVE"}
        dome = 0.0
        if indoor and not unavailable and ((rank is not None and 1 <= rank <= 10)
                                          or (franchise and receivers and passing)):
            dome = 3.0 if (rank is not None and 1 <= rank <= 5) or (franchise and receivers and passing) else 2.0
        opponent = "home" if side == "away" else "away"
        db = number(game.get(f"{opponent}_missing_starting_dbs"))
        front = number(game.get(f"{opponent}_missing_front_seven"))
        counts = [count for count, healthy in ((db, passing), (front, rushing))
                  if count is not None and count >= 2 and healthy and not unavailable]
        attrition = min(2.5, 1.5 + 0.5 * (max(counts) - 2)) if counts else 0.0
        form = game.get(f"{side}_rolling_form") or {}
        restoration = number(form.get("restoration")) or 0.0
        values = {"rolling_weather_restoration": restoration, "dome_boost": dome,
                  "defensive_attrition_boost": attrition,
                  "weather_deduction": -sum(weather.values())}
        values["total"] = sum(values.values())
        values["rolling_form"] = form or None
        values["passing_rank"] = rank
        values["missing_opponent_dbs"] = db
        values["missing_opponent_front_seven"] = front
        values["passing_core_healthy"] = passing
        values["rushing_core_healthy"] = rushing
        values["missing_inputs"] = [key for key in (
            "passing_rank", "franchise_qb", "top2_wrs_healthy", "passing_core_healthy",
            "rushing_core_healthy", "starting_qb_status", "rolling_form")
            if game.get(f"{side}_{key}") is None
            or (not isinstance(game.get(f"{side}_{key}"), dict)
                and str(game.get(f"{side}_{key}")).lower() in {"nan", ""})]
        if db is None:
            values["missing_inputs"].append("opponent_missing_starting_dbs")
        if front is None:
            values["missing_inputs"].append("opponent_missing_front_seven")
        audit["teams"][side] = values
        total += values["total"]
    audit["total"] = total
    audit["missing_inputs"] = [
        key for key in ("roof_status", "wind_mph", "precipitation_mm", "temperature_f")
        if (key == "roof_status" and audit["venue"] == "UNKNOWN")
        or (key != "roof_status" and audit["venue"] != "INDOOR" and number(game.get(key)) is None)
    ]
    return audit
