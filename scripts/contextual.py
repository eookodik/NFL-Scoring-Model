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


RECENT_WEIGHT = 0.65
SEASON_WEIGHT = 0.35
EXTREME_WIND_MPH = 18.0
DOWNPOUR_MM = 7.6
HEAVY_SNOW_MM = 2.5
FORM_ADJUSTMENT_CAP = 3.0
WIND_PENALTY_MPH = 15.0
PRECIP_PENALTY_PCT = 60.0
UNAVAILABLE_QB = {"OUT", "DOUBTFUL", "INACTIVE"}


def is_extreme_weather(weather):
    """Sustained wind >= 18 mph, heavy snow, or a downpour; indoor games never qualify."""
    if venue(weather.get("roof_status")) != "OUTDOOR":
        return False
    wind = number(weather.get("wind_mph"))
    precip = number(weather.get("precipitation_mm"))
    temp = number(weather.get("temperature_f"))
    if wind is not None and wind >= EXTREME_WIND_MPH:
        return True
    if precip is None:
        return False
    return precip >= DOWNPOUR_MM or (temp is not None and temp <= 32 and precip >= HEAVY_SNOW_MM)


def forecast_weather_penalty(weather):
    """Total-point penalty for upcoming outdoor games from forecast wind and rain odds."""
    result = {"wind": 0.0, "precipitation": 0.0}
    if venue(weather.get("roof_status")) != "OUTDOOR":
        return result
    wind = number(weather.get("wind_mph"))
    probability = number(weather.get("precip_probability"))
    if probability is not None and 0 < probability < 1:
        probability *= 100
    if wind is not None and wind >= WIND_PENALTY_MPH:
        result["wind"] = -min(3.5, 2.0 + 0.3 * (wind - WIND_PENALTY_MPH))
    if probability is not None and probability >= PRECIP_PENALTY_PCT:
        result["precipitation"] = -min(2.5, 1.5 + (probability - PRECIP_PENALTY_PCT) / 40)
    return result


def blend_form(last5_points, season_points):
    return RECENT_WEIGHT * last5_points + SEASON_WEIGHT * season_points


def load_rolling_form(season, week):
    """Weather-normalized form: 65% last five games, 35% season, extreme-weather games dropped."""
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
    if history.empty:
        return {}
    history = history.sort_values(["week", "gameday"] if "gameday" in history else ["week"])
    rows = []
    for game in history.to_dict("records"):
        weather = {"roof_status": game.get("roof"), "wind_mph": game.get("wind"),
                   "temperature_f": game.get("temp"), "precipitation_mm": game.get("precipitation_mm")}
        extreme = is_extreme_weather(weather)
        for side, other in (("away", "home"), ("home", "away")):
            rows.append({"team": str(game[f"{side}_team"]).upper(), "game_id": game["game_id"],
                         "points": game[f"{side}_score"], "allowed": game[f"{other}_score"],
                         "extreme": extreme})
    form = {}
    for team, games in pd.DataFrame(rows).groupby("team", sort=False):
        recent = games.tail(5)
        normal_recent = recent[~recent.extreme]
        normal_season = games[~games.extreme]
        last5 = float((normal_recent if len(normal_recent) else recent).points.mean())
        season_normal = float((normal_season if len(normal_season) else games).points.mean())
        raw_season = float(games.points.mean())
        blended = blend_form(last5, season_normal)
        form[team] = {
            "games": len(recent), "season_games": len(games),
            "raw_ppg": float(recent.points.mean()), "season_ppg": raw_season,
            "last5_ppg": last5, "normalized_ppg": last5, "blended_ppg": blended,
            "allowed_ppg": float(recent.allowed.mean()),
            "extreme_weather_games": int(recent.extreme.sum()),
            "adjustment": max(-FORM_ADJUSTMENT_CAP, min(FORM_ADJUSTMENT_CAP, blended - raw_season)),
            "game_ids": recent.game_id.tolist()}
    return form


def missing_starters(defenders):
    """Starting (depth rank 1) defenders ruled out, grouped as secondary (CB/S) or edge rushers."""
    groups = {"db": set(), "front_seven": set()}
    for index, row in enumerate(defenders):
        status = str(row.get("availability") or row.get("status") or "").upper()
        if status not in {"OUT", "INACTIVE"} or number(row.get("depth_chart_rank")) != 1:
            continue
        position = str(row.get("position") or row.get("player_role") or "").upper()
        group = ("db" if position in {"CB", "CB1", "CB2", "LCB", "RCB", "S", "FS", "SS"} else
                 "front_seven" if position in {"DE", "EDGE", "OLB"} else None)
        if group:
            groups[group].add(str(row.get("player_id") or row.get("athlete_id") or index))
    return {key: len(value) for key, value in groups.items()}


def is_turf(surface):
    text = str(surface or "").strip().lower()
    return bool(text) and text != "nan" and "grass" not in text


def dome_boost(game):
    """+1.5 to +2.5 when two top-15 passing or >=64-play offenses meet indoors on turf."""
    if venue(game.get("roof_status")) != "INDOOR" or not is_turf(game.get("surface")):
        return 0.0
    if any(str(game.get(f"{side}_starting_qb_status") or "").upper() in UNAVAILABLE_QB
           for side in ("away", "home")):
        return 0.0
    ranks = [number(game.get(f"{side}_passing_rank")) for side in ("away", "home")]
    plays = [number(game.get(f"{side}_plays_per_game")) for side in ("away", "home")]
    boosts = [0.0]
    if None not in ranks and max(ranks) <= 15:
        boosts.append(2.5 if max(ranks) <= 5 else 2.0 if max(ranks) <= 10 else 1.5)
    if None not in plays and min(plays) >= 64:
        boosts.append(2.5 if min(plays) >= 68 else 2.0 if min(plays) >= 66 else 1.5)
    return max(boosts)


def attrition_boost(game, side):
    """+2.0 to +3.5 for a >=7.5 Y/A offense facing >=2 missing starting CB/S or edge rushers."""
    ypa = number(game.get(f"{side}_ypa"))
    if ypa is None or ypa < 7.5:
        return 0.0, None, 0
    if str(game.get(f"{side}_starting_qb_status") or "").upper() in UNAVAILABLE_QB:
        return 0.0, None, 0
    opponent = "home" if side == "away" else "away"
    db = number(game.get(f"{opponent}_missing_starting_dbs")) or 0
    edge = number(game.get(f"{opponent}_missing_front_seven")) or 0
    count, kind = (db, "Secondary") if db >= edge else (edge, "Edge")
    if count < 2:
        return 0.0, None, 0
    return min(3.5, 2.0 + 0.5 * (count - 2)), kind, int(count)


def contextual_adjustments(game):
    penalty = forecast_weather_penalty(game)
    dome = dome_boost(game)
    audit = {"venue": venue(game.get("roof_status")), "weather": penalty,
             "dome_boost": dome, "weather_penalty": sum(penalty.values()), "teams": {}}
    tags = []
    if dome:
        tags.append(f"[BOOST: Indoor Dome +{dome:.1f}]")
    if penalty["wind"]:
        tags.append(f"[PENALTY: Wind {penalty['wind']:.1f}]")
    if penalty["precipitation"]:
        tags.append(f"[PENALTY: Precipitation {penalty['precipitation']:.1f}]")
    total = dome + audit["weather_penalty"]
    for side in ("away", "home"):
        form = game.get(f"{side}_rolling_form") or {}
        adjustment = number(form.get("adjustment")) or 0.0
        attrition, kind, count = attrition_boost(game, side)
        if attrition:
            tags.append(f"[BOOST: {kind} Attrition +{attrition:.1f}]")
        opponent = "home" if side == "away" else "away"
        values = {"form_adjustment": adjustment, "defensive_attrition_boost": attrition,
                  "attrition_kind": kind, "attrition_count": count,
                  "rolling_form": form or None,
                  "ypa": number(game.get(f"{side}_ypa")),
                  "passing_rank": number(game.get(f"{side}_passing_rank")),
                  "missing_opponent_dbs": number(game.get(f"{opponent}_missing_starting_dbs")),
                  "missing_opponent_front_seven": number(game.get(f"{opponent}_missing_front_seven"))}
        values["total"] = adjustment + attrition
        values["missing_inputs"] = [key for key in ("passing_rank", "ypa", "rolling_form", "plays_per_game")
                                    if not game.get(f"{side}_{key}")]
        if values["missing_opponent_dbs"] is None:
            values["missing_inputs"].append("opponent_missing_starting_dbs")
        if values["missing_opponent_front_seven"] is None:
            values["missing_inputs"].append("opponent_missing_front_seven")
        audit["teams"][side] = values
        total += values["total"]
    audit["total"] = total
    audit["tags"] = tags
    audit["missing_inputs"] = [
        key for key in ("roof_status", "wind_mph", "precip_probability")
        if (key == "roof_status" and audit["venue"] == "UNKNOWN")
        or (key != "roof_status" and audit["venue"] != "INDOOR" and number(game.get(key)) is None)
    ]
    if audit["venue"] == "INDOOR" and str(game.get("surface") or "").strip() in {"", "nan"}:
        audit["missing_inputs"].append("surface")
    return audit
