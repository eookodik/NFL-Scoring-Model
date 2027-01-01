"""Production NFL totals slate: live inputs, guardrails, and standardized exports."""

from __future__ import annotations

import argparse
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

try:
    from .contextual import contextual_adjustments, load_rolling_form, missing_starters
    from .guardrails import classify_slate
    from .live_inputs import (
        detect_current_slate,
        depth_chart,
        depth_starters,
        enrich_event,
        extract_fanduel_markets,
        pull_fanduel_odds,
        pull_injuries,
        pull_weather,
        update_market_log,
        verify_questionable_qb,
        verified_defenders,
    )
    from .recent_style import load_pace_profile, load_recent_style, style_adjustment
    from .resolve_slate import TEAM_ALIASES, match_game, matchup_key, normalize_team
except ImportError:
    from contextual import contextual_adjustments, load_rolling_form, missing_starters
    from guardrails import classify_slate
    from live_inputs import (
        detect_current_slate,
        depth_chart,
        depth_starters,
        enrich_event,
        extract_fanduel_markets,
        pull_fanduel_odds,
        pull_injuries,
        pull_weather,
        update_market_log,
        verify_questionable_qb,
        verified_defenders,
    )
    from recent_style import load_pace_profile, load_recent_style, style_adjustment
    from resolve_slate import TEAM_ALIASES, match_game, matchup_key, normalize_team


EASTERN = ZoneInfo("America/New_York")


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _format_number(value):
    value = _number(value)
    return "N/A" if value is None else f"{value:.1f}"


def parse_kickoff(kickoff: str | None) -> datetime | None:
    if not kickoff:
        return None
    try:
        parsed = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(EASTERN)


def format_kickoff_et(kickoff: str | None) -> str:
    parsed = parse_kickoff(kickoff)
    if parsed is None:
        return "TBD"
    return f"{parsed.strftime('%a')} {parsed.strftime('%I:%M %p').lstrip('0')}"


def kickoff_sort_key(game: dict) -> tuple[bool, datetime, str]:
    kickoff = parse_kickoff(game.get("kickoff"))
    return (kickoff is None, kickoff or datetime.max.replace(tzinfo=EASTERN), game["matchup"])


def actionable_straight_bets(games: list[dict]) -> list[dict]:
    decisions = {"TOP PRIORITY", "STRONG LEAN", "LEAN"}
    return sorted(
        (game for game in games if game.get("decision") in decisions),
        key=kickoff_sort_key,
    )


def load_predictions(season: int, week: int) -> pd.DataFrame:
    generated = Path("reports/generated")
    candidates = [
        generated / "advanced_predictions.csv",
        generated / f"baseline_{season}_through_w{max(week - 1, 1)}.csv",
    ]
    for path in candidates:
        if path.exists():
            frame = pd.read_csv(path)
            if "version" in frame.columns:
                frame = frame[frame["version"].eq("ensemble_equal")].copy()
            frame = frame[frame["week"].eq(week)].copy()
            if not frame.empty:
                return frame
    return pd.DataFrame()


def load_context() -> pd.DataFrame:
    path = Path("data/inputs/pregame_context.csv")
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path)


def scoring_ppg(schedule: pd.DataFrame, through_week: int) -> dict[str, float]:
    required = {"week", "away_team", "home_team", "away_score", "home_score"}
    if schedule.empty or not required.issubset(schedule.columns):
        return {}
    schedule = (
        schedule[schedule["game_type"].eq("REG")]
        if "game_type" in schedule
        else schedule
    )
    completed = schedule[
        schedule["week"].lt(through_week)
        & schedule["away_score"].notna()
        & schedule["home_score"].notna()
    ]
    team_scores = pd.concat([
        completed[["away_team", "away_score"]].rename(
            columns={"away_team": "team", "away_score": "points"}
        ),
        completed[["home_team", "home_score"]].rename(
            columns={"home_team": "team", "home_score": "points"}
        ),
    ])
    if team_scores.empty:
        return {}
    return (
        team_scores.groupby(team_scores["team"].astype(str).str.upper())["points"]
        .mean()
        .to_dict()
    )


def load_scoring_ppg(season: int, week: int) -> dict[str, float]:
    path = Path(f"data/raw/schedule_{season}.csv")
    if not path.exists():
        return {}
    schedule = pd.read_csv(path)
    return scoring_ppg(schedule, week)


def form_ppg(rolling: dict, season_ppg: dict[str, float], team: str) -> float | None:
    """Weather-adjusted 65/35 form PPG, falling back to raw season PPG when form is unavailable."""
    form = rolling.get(team.upper())
    return form["blended_ppg"] if form else season_ppg.get(team.upper())


def load_surfaces(season: int) -> dict[str, str]:
    """Home-venue surface keyed by matchup, since ESPN and nflverse game ids differ."""
    path = Path(f"data/raw/schedule_{season}.csv")
    if not path.exists():
        return {}
    schedule = pd.read_csv(path)
    if not {"away_team", "home_team", "surface"}.issubset(schedule.columns):
        return {}
    schedule = schedule.dropna(subset=["surface"])
    return {matchup_key(a, h): str(x) for a, h, x in
            zip(schedule["away_team"], schedule["home_team"], schedule["surface"])}


def load_matchup_abilities(season: int, week: int) -> tuple[dict, dict]:
    """Load prior-week scoring and play-by-play summaries for direct matchups."""
    schedule_path = Path(f"data/raw/schedule_{season}.csv")
    features_path = Path("reports/generated/team_game_features.csv")
    if not schedule_path.exists():
        return {}, {}
    schedule = pd.read_csv(schedule_path)
    schedule_columns = {"game_id", "week", "away_team", "home_team", "away_score", "home_score"}
    if not schedule_columns.issubset(schedule.columns):
        return {}, {}
    if "game_type" in schedule:
        schedule = schedule[schedule["game_type"].eq("REG")]
    completed = schedule[
        schedule["week"].lt(week) & schedule["away_score"].notna() & schedule["home_score"].notna()
    ]
    scores = pd.concat([
        completed[["away_team", "away_score", "home_score"]].set_axis(["team", "pf", "pa"], axis=1),
        completed[["home_team", "home_score", "away_score"]].set_axis(["team", "pf", "pa"], axis=1),
    ])
    if scores.empty:
        return {}, {}
    league = {"ppg": _number(scores["pf"].mean())}
    scoring = scores.groupby("team")[["pf", "pa"]].mean()
    scoring_teams = {str(team).upper(): {"ppg": _number(row.pf), "points_allowed": _number(row.pa)}
                     for team, row in scoring.iterrows()}
    if len(scoring) == 32:
        for team, rank in scoring["pa"].rank(ascending=True, method="min").items():
            scoring_teams[str(team).upper()]["scoring_defense_rank"] = int(rank)
    if not features_path.exists():
        return scoring_teams, league
    features = pd.read_csv(features_path)
    feature_columns = {"game_id", "posteam", "defteam", "epa", "yards_per_play", "rz_td", "plays"}
    if not feature_columns.issubset(features.columns):
        return scoring_teams, league
    history = features[features["game_id"].isin(completed["game_id"])]
    if history.empty:
        return scoring_teams, league
    offense = history.groupby("posteam")[["epa", "yards_per_play", "rz_td", "plays"]].mean()
    defense = history.groupby("defteam")["yards_per_play"].mean()
    teams = scoring_teams
    for team in scoring.index.intersection(offense.index).intersection(defense.index):
        teams[str(team).upper()].update({
            "ppg": _number(scoring.loc[team, "pf"]),
            "points_allowed": _number(scoring.loc[team, "pa"]),
            "epa": _number(offense.loc[team, "epa"]),
            "yards_per_play": _number(offense.loc[team, "yards_per_play"]),
            "rz_td": _number(offense.loc[team, "rz_td"]),
            "plays": _number(offense.loc[team, "plays"]),
            "yards_allowed": _number(defense.loc[team]),
        })
    league.update({
        "epa": _number(history["epa"].mean()),
        "yards_per_play": _number(history["yards_per_play"].mean()),
        "rz_td": _number(history["rz_td"].mean()),
    })
    return teams, league


def matchup_projection(offense: dict, defense: dict, league: dict) -> float | None:
    """Apply observed efficiency and opposing defense to scoring, without a league prior."""
    values = [
        offense.get("ppg"), offense.get("epa"), offense.get("yards_per_play"),
        offense.get("rz_td"), offense.get("plays"), defense.get("points_allowed"),
        defense.get("yards_allowed"), league.get("ppg"), league.get("epa"),
        league.get("yards_per_play"), league.get("rz_td"),
    ]
    if any(_number(value) is None for value in values):
        return None
    ppg, epa, yards, rz, plays, allowed, yards_allowed, league_ppg, league_epa, league_yards, league_rz = map(float, values)
    if min(league_ppg, league_yards, league_rz) <= 0:
        return None
    efficiency = (
        max(0.0, 1 + (epa - league_epa) * plays / league_ppg)
        + yards / league_yards + rz / league_rz
    ) / 3
    defense_factor = (allowed / league_ppg + yards_allowed / league_yards) / 2
    return max(0.0, ppg * efficiency * defense_factor)


def load_week_matchup_keys(season: int, week: int) -> set[str] | None:
    path = Path(f"data/raw/schedule_{season}.csv")
    if not path.exists():
        return None
    schedule = pd.read_csv(path)
    active = schedule[
        schedule["week"].eq(week)
        & schedule["game_type"].isin(["REG", "WC", "DIV", "CON", "SB", "POST"])
    ]
    return {matchup_key(row.away_team, row.home_team) for row in active.itertuples()}


def context_for_game(context: pd.DataFrame, team: str, game_id: str | None = None) -> dict:
    if context.empty:
        return {}
    row = context[context["team"].astype(str).str.upper().eq(str(team).upper())]
    if game_id is not None and "game_id" in row:
        row = row[row["game_id"].astype(str).eq(str(game_id))]
    if row.empty:
        return {}
    return {key: values.dropna().iloc[-1] if values.notna().any() else None
            for key, values in row.items()}


def market_lines_for_event(live_markets: dict[str, dict], event: dict) -> dict:
    key = matchup_key(
        event.get("away_abbreviation") or event.get("away_team", ""),
        event.get("home_abbreviation") or event.get("home_team", ""),
    )
    market = live_markets.get(key, {})
    fd_main = _number(market.get("fd_main"))
    return {
        "fd_main": fd_main,
        "buy_down_over": fd_main - 3.0 if fd_main is not None else None,
        "spread": _number(market.get("spread")),
        "market_bookmaker": market.get("totals_bookmaker"),
        "spread_bookmaker": market.get("spread_bookmaker"),
    }


def main_line_prices(event: dict, market_lines: dict, odds_events: list[dict]) -> dict:
    """Read prices only from the already-selected bookmaker and exact main line."""
    prices = {"over_price": None, "under_price": None}
    for odds_event in odds_events:
        if matchup_key(odds_event.get("away_team", ""), odds_event.get("home_team", "")) != matchup_key(
            event.get("away_abbreviation") or event.get("away_team", ""),
            event.get("home_abbreviation") or event.get("home_team", ""),
        ):
            continue
        for book in odds_event.get("bookmakers", []):
            if str(book.get("key", "")).lower() != market_lines.get("market_bookmaker"):
                continue
            for market in book.get("markets", []):
                if market.get("key") != "totals":
                    continue
                for outcome in market.get("outcomes", []):
                    name = str(outcome.get("name", "")).lower()
                    if (name in {"over", "under"} and market_lines.get("fd_main") is not None
                            and _number(outcome.get("point")) == market_lines["fd_main"]):
                        prices[f"{name}_price"] = _number(outcome.get("price"))
    return prices


def preserve_started_games(
    games: list[dict],
    previous_games: list[dict],
    now: datetime | None = None,
) -> list[dict]:
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    previous_by_id = {str(game.get("game_id")): game for game in previous_games}
    preserved = []
    for game in games:
        kickoff = parse_kickoff(game.get("kickoff"))
        prior = previous_by_id.get(str(game.get("game_id")))
        if kickoff is not None and kickoff <= now_utc and prior is not None:
            frozen = dict(prior)
            frozen["game_locked"] = True
            preserved.append(frozen)
        else:
            preserved.append(game)
    return preserved


def _rank_number(value) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value).strip().lstrip("#"))
    except (TypeError, ValueError):
        return None


def defensive_injury_nudge(defenders: list[dict]) -> float:
    """Return +0.75 per confirmed, high-impact #1 defensive starter, capped at +1.50."""
    eligible_positions = {"DE", "EDGE", "DT", "CB1", "FS", "SS"}
    qualifying = 0
    for defender in defenders:
        status = str(defender.get("availability") or defender.get("status") or "").strip().upper()
        if status not in {"OUT", "INACTIVE"}:
            continue

        position = str(defender.get("position") or defender.get("player_role") or "").strip().upper()
        depth_position = str(
            defender.get("depth_chart_position") or defender.get("depth_position") or ""
        ).strip().upper()
        if position == "CB" and depth_position == "CB1":
            position = "CB1"
        if position not in eligible_positions:
            continue
        if _rank_number(defender.get("depth_chart_rank")) != 1:
            continue

        high_usage = False
        try:
            high_usage = float(defender.get("defensive_snap_share") or 0) >= 0.65
        except (TypeError, ValueError):
            pass
        if not high_usage:
            high_usage = any(
                (_rank_number(defender.get(f"{stat}_rank")) or 99) <= 2
                for stat in ("sacks", "pressures", "interceptions", "passes_defended")
            )
        if high_usage:
            qualifying += 1
    return min(0.75 * qualifying, 1.50)


def apply_defensive_injury_nudges(
    away_projection: float | None,
    home_projection: float | None,
    away_defenders: list[dict],
    home_defenders: list[dict],
) -> tuple[float | None, float | None, float, float]:
    """Nudge each offense for high-impact starters out on the opposing defense."""
    away_nudge = defensive_injury_nudge(home_defenders)
    home_nudge = defensive_injury_nudge(away_defenders)
    adjusted_away = None if away_projection is None else away_projection + away_nudge
    adjusted_home = None if home_projection is None else home_projection + home_nudge
    return adjusted_away, adjusted_home, away_nudge, home_nudge


def context_defenders(context: pd.DataFrame, team: str, game_id: str) -> list[dict]:
    if context.empty or "team" not in context:
        return []
    rows = context[context["team"].astype(str).str.upper().eq(str(team).upper())]
    if "game_id" in rows:
        game_rows = rows[rows["game_id"].astype(str).eq(str(game_id))]
        if game_rows.empty:
            return []
        rows = game_rows
    return rows.to_dict("records")


def load_previous_games(path: str | Path = "results/nfl_slate.json") -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    return payload.get("games", [])


def include_upcoming_odds_games(
    events: list[dict], odds_events: list[dict], now: datetime | None = None,
    active_keys: set[str] | None = None,
) -> list[dict]:
    """Supplement ESPN with valid NFL matchups kicking off in the next seven days."""
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    merged = list(events)
    keys = {matchup_key(event.get("away_team", ""), event.get("home_team", "")) for event in events}
    for event in odds_events:
        if not isinstance(event.get("away_team"), str) or not isinstance(event.get("home_team"), str):
            continue
        away = normalize_team(event.get("away_team", ""))
        home = normalize_team(event.get("home_team", ""))
        kickoff = parse_kickoff(event.get("commence_time"))
        if (
            away not in TEAM_ALIASES or home not in TEAM_ALIASES or away == home
            or kickoff is None
            or not now_utc <= kickoff.astimezone(timezone.utc) <= now_utc + timedelta(days=7)
        ):
            continue
        key = matchup_key(away, home)
        if key in keys or (active_keys is not None and key not in active_keys):
            continue
        merged.append({
            "game_id": event.get("id") or f"odds:{key}:{event['commence_time']}",
            "source": "odds",
            "kickoff": event["commence_time"],
            "away_team": event["away_team"],
            "home_team": event["home_team"],
            "away_abbreviation": away,
            "home_abbreviation": home,
            "status": "SCHEDULED",
        })
        keys.add(key)
    return merged


def build_slate(season: int, week: int) -> tuple[list[dict], dict]:
    """Build the whole active week, including Friday, Saturday, and started games."""
    _, _, events = detect_current_slate()

    predictions = load_predictions(season, week)
    odds_events, odds_diagnostics = pull_fanduel_odds()
    espn_events = sum(event.get("source") not in {"schedule", "odds"} for event in events)
    schedule_events = sum(event.get("source") == "schedule" for event in events)
    original_events = len(events)
    active_keys = load_week_matchup_keys(season, week)
    odds_active_keys = active_keys if espn_events else None
    now = datetime.now(timezone.utc)
    events = include_upcoming_odds_games(events, odds_events, now, odds_active_keys)
    upcoming_odds_games = include_upcoming_odds_games([], odds_events, now, odds_active_keys)
    prediction_rows = predictions.to_dict("records")
    # Keep upcoming Odds games visible even when the model week lacks a prediction.
    prediction_rows.extend(
        {
            "away_team": event["away_abbreviation"],
            "home_team": event["home_abbreviation"],
            "projection": None,
        }
        for event in upcoming_odds_games
        if match_game(event, prediction_rows) is None
    )
    # A failed or missing backtest must not blank the live slate; unmodeled games grade as PASS.
    if predictions.empty and active_keys is not None:
        prediction_rows.extend(
            {"away_team": event.get("away_abbreviation") or event.get("away_team"),
             "home_team": event.get("home_abbreviation") or event.get("home_team"),
             "projection": None}
            for event in events
            if matchup_key(event.get("away_team") or "", event.get("home_team") or "") in active_keys
            and match_game(event, prediction_rows) is None
        )
    live_markets = extract_fanduel_markets(events, odds_events)
    market_rows = update_market_log(events, live_markets, "data/daily_market_log.csv")
    first_totals = {str(row["game_id"]): row["first_observed_total"] for row in market_rows}
    injuries = pull_injuries()
    context = load_context()
    offense_ppg = load_scoring_ppg(season, week)
    abilities, league = load_matchup_abilities(season, week)
    recent, recent_league = load_recent_style(season, week)
    rolling = load_rolling_form(season, week)
    pace = load_pace_profile(season, week)
    surfaces = load_surfaces(season)

    games = []
    for prediction in prediction_rows:
        event = match_game(prediction, events)
        if event is None:
            continue
        event = enrich_event(event)

        away = str(prediction["away_team"])
        home = str(prediction["home_team"])
        market_lines = market_lines_for_event(live_markets, event)
        first_total = _number(first_totals.get(str(event["game_id"])))
        weather = pull_weather(event)

        away_context = context_for_game(context, away, str(event["game_id"]))
        home_context = context_for_game(context, home, str(event["game_id"]))
        away_defenders = context_defenders(
            context,
            str(event.get("away_abbreviation") or away),
            str(event.get("game_id")),
        )
        home_defenders = context_defenders(
            context,
            str(event.get("home_abbreviation") or home),
            str(event.get("game_id")),
        )
        team_injuries = {}
        live_defenders = {}
        for side in ("away", "home"):
            team_key = normalize_team(event.get(f"{side}_abbreviation") or event.get(f"{side}_team") or "")
            report = injuries.get(team_key)
            positions = depth_chart(event, side, season) if report is not None else None
            event[f"_{side}_depth"] = positions
            live_defenders[side] = verified_defenders(report or {}, positions)
            team_injuries[side] = verify_questionable_qb(event, side, report or {}, season) if report else {}
            if team_injuries[side].get("qb_verification") in {"UNAVAILABLE", "UNCONFIRMED"}:
                team_injuries[side]["starting_qb_status"] = None
                team_injuries[side]["backup_qb"] = False
            if (report is not None and not report.get("qb_injuries") and positions is not None
                    and len(depth_starters(positions, {"QB"})) == 1):
                team_injuries[side] = {"qb_verification": "STARTER_NOT_LISTED",
                                       "starting_qb_status": "ACTIVE"}
        away_injury, home_injury = team_injuries["away"], team_injuries["home"]
        away_defenders += live_defenders["away"] or []
        home_defenders += live_defenders["home"] or []
        severity = {"OUT": 2, "DOUBTFUL": 1}
        injury = max((away_injury, home_injury),
                     key=lambda item: severity.get(item.get("starting_qb_status"), 0))
        away_style = style_adjustment(recent.get(away.upper(), {}), recent.get(home.upper(), {}), recent_league)
        home_style = style_adjustment(recent.get(home.upper(), {}), recent.get(away.upper(), {}), recent_league)
        style = None if away_style is None or home_style is None else away_style + home_style

        projected = _number(prediction.get("projection"))
        raw_away_projection = _number(prediction.get("away_projection"))
        raw_home_projection = _number(prediction.get("home_projection"))
        away_ability = matchup_projection(abilities.get(away.upper(), {}), abilities.get(home.upper(), {}), league)
        home_ability = matchup_projection(abilities.get(home.upper(), {}), abilities.get(away.upper(), {}), league)
        ability_available = projected is not None and away_ability is not None and home_ability is not None
        if ability_available:
            raw_away_projection, raw_home_projection = away_ability, home_ability
            projected = raw_away_projection + raw_home_projection
        adjusted_away, adjusted_home, away_nudge, home_nudge = apply_defensive_injury_nudges(
            raw_away_projection,
            raw_home_projection,
            away_defenders,
            home_defenders,
        )
        if projected is not None and raw_away_projection is not None and raw_home_projection is not None:
            projected += away_nudge + home_nudge
        game = {
            "game_id": str(event["game_id"]),
            "kickoff": event.get("kickoff"),
            "away_team": away,
            "home_team": home,
            "matchup": f"{away} @ {home}",
            "ensemble_projection": projected,
            "model_projection": _number(prediction.get("projection")),
            "model_win_probability": _number(prediction.get("model_win_probability")),
            "projection_source": "matchup_ability" if ability_available else "upstream_model",
            "away_projection": adjusted_away,
            "home_projection": adjusted_home,
            "away_defense_injury_nudge": away_nudge,
            "home_defense_injury_nudge": home_nudge,
            "style_adjustment": style,
            "away_recent_style": recent.get(away.upper()),
            "home_recent_style": recent.get(home.upper()),
            "recent_style_league": recent_league or None,
            "away_qb_verification": away_injury.get("qb_verification"),
            "home_qb_verification": home_injury.get("qb_verification"),
            **market_lines,
            **main_line_prices(event, market_lines, odds_events),
            "first_observed_total": first_total,
            "wind_mph": weather.get("wind_mph"),
            "temperature_f": weather.get("temperature_f"),
            "precipitation_mm": weather.get("precipitation_mm"),
            "roof_status": event.get("roof_status"),
            "away_starting_qb_status": away_injury.get("starting_qb_status"),
            "home_starting_qb_status": home_injury.get("starting_qb_status"),
            "away_starting_qb_name": away_injury.get("name"),
            "home_starting_qb_name": home_injury.get("name"),
            "starting_qb_status": injury.get("starting_qb_status"),
            "backup_qb": injury.get("backup_qb", False),
            "opponent_top10_pressure": bool(away_context.get("opponent_top10_pressure") or home_context.get("opponent_top10_pressure")),
            "away_bottom10_rz": bool(away_context.get("bottom10_rz")),
            "home_bottom10_rz": bool(home_context.get("bottom10_rz")),
            "precip_probability": weather.get("precip_probability"),
            "surface": surfaces.get(matchup_key(away, home)),
            "away_ppg": offense_ppg.get(away.upper()),
            "home_ppg": offense_ppg.get(home.upper()),
            "league_ppg": league.get("ppg"),
        }
        for key, context_key in (("roof_status", "roof_status"), ("wind_mph", "forecast_wind_mph"),
                                 ("temperature_f", "forecast_temperature_f"),
                                 ("precipitation_mm", "forecast_precipitation_mm")):
            value = home_context.get(context_key)
            if key == "roof_status":
                if isinstance(value, str) and value.strip():
                    game[key] = value
            elif game.get(key) is None and _number(value) is not None:
                game[key] = _number(value)
        probability = _number(home_context.get("forecast_precip_probability"))
        if game.get("precip_probability") is None and probability is not None:
            game["precip_probability"] = probability
        if isinstance(home_context.get("surface"), str) and home_context["surface"].strip():
            game["surface"] = home_context["surface"]
        for side, team, team_context, defenders in (
            ("away", away, away_context, away_defenders),
            ("home", home, home_context, home_defenders),
        ):
            stats = recent.get(team.upper(), {})
            counts = missing_starters(defenders)
            game[f"{side}_missing_defenders"] = [
                {"name": defender.get("name"), "position": defender.get("position")}
                for defender in defenders
                if isinstance(defender.get("name"), str)
                and any(missing_starters([defender]).values())
            ]
            game[f"{side}_rolling_form"] = rolling.get(team.upper())
            profile = pace.get(team.upper(), {})
            game[f"{side}_backup_qb"] = bool((away_injury if side == "away" else home_injury).get("backup_qb"))
            game[f"{side}_scoring_defense_rank"] = abilities.get(team.upper(), {}).get("scoring_defense_rank")
            game[f"{side}_yards_per_play_rank"] = profile.get("yards_per_play_rank")
            for key in ("ypa", "plays_per_game", "pace_sec_per_snap", "pace_rank", "off_epa_rank"):
                game[f"{side}_{key}"] = (profile.get(key) if profile.get(key) is not None
                                         else _number(team_context.get(key)))
            for key in ("passing_rank", "explosive_rank", "points_allowed"):
                game[f"{side}_{key}"] = team_context.get(key) if _number(team_context.get(key)) is not None else (
                    stats.get(key) if key != "points_allowed" else abilities.get(team.upper(), {}).get(key))
            if game[f"{side}_passing_rank"] is None:
                game[f"{side}_passing_rank"] = profile.get("passing_rank")
            game[f"{side}_missing_starting_dbs"] = (
                _number(team_context.get("missing_starting_dbs"))
                if _number(team_context.get("missing_starting_dbs")) is not None else
                counts["db"] if defenders or live_defenders[side] is not None else None)
            game[f"{side}_missing_front_seven"] = (
                _number(team_context.get("missing_front_seven"))
                if _number(team_context.get("missing_front_seven")) is not None else
                counts["front_seven"] if defenders or live_defenders[side] is not None else None)
        # The grouped attrition boost replaces, rather than stacks with, legacy nudges.
        boosts = contextual_adjustments(game)["teams"]
        for side, nudge in (("away", away_nudge), ("home", home_nudge)):
            if boosts[side]["defensive_attrition_boost"]:
                if game["ensemble_projection"] is not None and raw_away_projection is not None and raw_home_projection is not None:
                    game["ensemble_projection"] -= nudge
                if game[f"{side}_projection"] is not None:
                    game[f"{side}_projection"] -= nudge
                game[f"{side}_defense_injury_nudge"] = 0.0
        games.append(game)

    audit = {
        "season": season,
        "week": week,
        "status": "OK",
        "events": len(events),
        "espn_events": espn_events,
        "schedule_events": schedule_events,
        "odds_fallback_events": len(events) - original_events,
        **odds_diagnostics,
        "prediction_rows": len(predictions),
        "matched_games": len(games),
        "sample_event_matchups": [
            f"{event.get('away_team')} @ {event.get('home_team')} "
            f"({matchup_key(event.get('away_team') or '', event.get('home_team') or '')})"
            for event in events[:3]
        ],
        "sample_odds_matchups": [
            f"{event.get('away_team')} @ {event.get('home_team')} "
            f"({matchup_key(event.get('away_team') or '', event.get('home_team') or '')})"
            for event in odds_events[:3]
        ],
        "sample_prediction_keys": [
            matchup_key(row.get("away_team") or "", row.get("home_team") or "")
            for row in predictions.to_dict("records")[:3]
        ],
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    games = preserve_started_games(games, load_previous_games())
    return classify_slate(games), audit


def table_rows(games: list[dict]) -> str:
    header = "| ET | Matchup | FD | Buy-3 | Ensemble | Edge | Tier |"
    align = "|---|---|---:|---:|---:|---:|---|"
    lines = [header, align]
    for game in sorted(games, key=kickoff_sort_key):
        time = format_kickoff_et(game.get("kickoff"))
        edge = "N/A" if game["edge"] is None else f"{game['edge']:.2f}"
        lines.append(
            f"| {time} | {game['matchup']} | {_format_number(game['fd_main'])} | "
            f"{_format_number(game['buy_down_over'])} | {_format_number(game['adjusted_projection'])} | "
            f"{edge} | {decision_label(game)} |"
        )
    return "\n".join(lines)


def full_slate_table(games: list[dict]) -> str:
    header = "| ET | Matchup | FD | Buy-3 | Ensemble | Edge | Tier | Notes |"
    align = "|---|---|---:|---:|---:|---:|---|---|"
    lines = [header, align]
    for game in sorted(games, key=kickoff_sort_key):
        time = format_kickoff_et(game.get("kickoff"))
        edge = "N/A" if game["edge"] is None else f"{game['edge']:.2f}"
        notes = compact_reason(game)
        lines.append(
            f"| {time} | {game['matchup']} | {_format_number(game['fd_main'])} | "
            f"{_format_number(game['buy_down_over'])} | {_format_number(game['adjusted_projection'])} | "
            f"{edge} | {decision_label(game)} | {notes} |"
        )
    return "\n".join(lines)


def decision_label(game: dict) -> str:
    score = _number(game.get("composite_score"))
    return f"{game['decision']} ({score:.1f})" if score is not None else game["decision"]


def confidence_key(game: dict) -> tuple:
    score = _number(game.get("composite_score"))
    return (score if score is not None else
            {"TOP PRIORITY": 75, "STRONG LEAN": 65, "LEAN": 58}.get(game.get("decision"), 0),
            _number(game.get("edge")) or 0.0)


def compact_reason(game: dict) -> str:
    flags = set(game.get("flags") or [])
    if "GAME_LOCK" in flags:
        return "Already started; retained solely for historical tracking"
    if "DATA_MISSING" in flags:
        return "Missing projection or market; no actionable recommendation"
    components = game.get("composite_components") or {}
    if not components:
        return "Historical context unavailable; original projection remains recorded"
    if max(components.values()) == min(components.values()):
        return "Balanced signals; available context provides no clear advantage"
    labels = {"edge": "Edge", "probability": "Probability", "matchup": "Matchup", "market": "Market"}
    strongest = max(components, key=components.get)
    weakest = min(components, key=components.get)
    return f"{labels[strongest]} supports scoring; {labels[weakest].lower()} limits confidence"


def slate_reasons(game: dict) -> list[str]:
    flags = set(game.get("flags") or [])
    reasons = []
    projection, line = _number(game.get("adjusted_projection")), _number(game.get("buy_down_over"))
    if projection is not None and line is not None:
        action = "Passed" if game.get("decision") == "PASS" else "Play"
        reasons.append(f"{action}: projected {projection:.1f} vs {line:.1f} line")
    elif "DATA_MISSING" in flags:
        reasons.append("Passed: projection or market line unavailable")
    explanations = {"GAME_LOCK": "Game already started"}
    reasons.extend(text for flag, text in explanations.items() if flag in flags)
    roof = str(game.get("roof_status") or "").upper()
    if roof in {"DOME", "DOMED", "INDOOR", "CLOSED"}:
        reasons.append("Indoor dome")
    elif roof in {"OUTDOOR", "OUTDOORS", "OPEN"}:
        temp, wind, probability = (_number(game.get(key)) for key in
                                    ("temperature_f", "wind_mph", "precip_probability"))
        parts = []
        if temp is not None:
            parts.append(f"{temp:g}°F")
        if wind is not None:
            parts.append(f"{wind:g} mph wind")
        if probability is not None:
            pct = probability * 100 if 0 < probability < 1 else probability
            parts.append(f"{pct:g}% precipitation chance")
        reasons.append(", ".join(parts) if parts else "Outdoor weather unavailable")
    else:
        reasons.append("Stadium roof or weather unavailable")
    named = []
    uncertain = False
    for side in ("away", "home"):
        status = str(game.get(f"{side}_starting_qb_status") or "").upper()
        name = game.get(f"{side}_starting_qb_name")
        verification = game.get(f"{side}_qb_verification")
        if name and status in {"OUT", "INACTIVE", "DOUBTFUL"} and verification not in {"UNAVAILABLE", "UNCONFIRMED"}:
            named.append(f"{game.get(f'{side}_team', side.upper())} QB {name} {status}")
        elif verification in {"UNAVAILABLE", "UNCONFIRMED"} or (not status and verification != "STARTER_NOT_LISTED"):
            uncertain = True
    reasons.extend(named)
    if named and _number(game.get("qb_deduction")):
        reasons.append(f"QB impact -{game['qb_deduction']:.1f} points")
    if uncertain:
        reasons.append("QB availability unconfirmed")
    elif not named:
        reasons.append("No key QB outs")
    favorite = game.get("chase_script_favorite")
    if favorite and game.get("chase_script_boost"):
        team = game.get(f"{favorite}_team", favorite.upper())
        rank = _number(game.get(f"{favorite}_yards_per_play_rank"))
        driver = f"#{int(rank)} yards per play" if rank is not None and rank <= 8 else f"{game[f'{favorite}_ppg']:.1f} PPG"
        reasons.append(f"{team} {driver} offense drives chase tempo (+{game['chase_script_boost']:.1f})")
    context = game.get("contextual_adjustments") or {}
    for side, data in context.get("teams", {}).items():
        if data.get("defensive_attrition_boost"):
            opponent = "home" if side == "away" else "away"
            names = [entry["name"] for entry in game.get(f"{opponent}_missing_defenders", [])
                     if entry.get("name") and
                     ((str(entry.get("position") or "").upper() in {"CB", "LCB", "RCB", "S", "FS", "SS"})
                      == (data["attrition_kind"] == "Secondary"))]
            detail = f" ({', '.join(names)})" if names else ""
            reasons.append(f"{game.get(f'{side}_team', side.upper())} faces {data['attrition_count']} missing starting {data['attrition_kind'].lower()} defenders{detail} (+{data['defensive_attrition_boost']:.1f})")
    return reasons


def build_parlays(games: list[dict]) -> list[list[dict]]:
    eligible = [g for g in games if g["decision"] in ("TOP PRIORITY", "STRONG LEAN")]
    if len(eligible) < 2:
        return []
    eligible.sort(
        key=confidence_key, reverse=True,
    )
    parlays = []
    remaining = eligible
    while remaining:
        if len(remaining) < 2:
            break
        size = 2 if len(remaining) == 4 else min(3, len(remaining))
        parlays.append(remaining[:size])
        remaining = remaining[size:]
    return parlays


def write_outputs(games: list[dict], audit: dict) -> None:
    results = Path("results")
    results.mkdir(parents=True, exist_ok=True)

    plain = sorted(games, key=confidence_key, reverse=True)
    individuals = actionable_straight_bets(games)
    priority = [g for g in plain if g["decision"] in ("TOP PRIORITY", "STRONG LEAN")]
    parlays = build_parlays(games)

    date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    confidence_ranks = {
        id(game): rank
        for rank, game in enumerate(
            sorted(individuals, key=confidence_key, reverse=True),
            1,
        )
    }
    lines = [
        "# Latest NFL slate",
        "",
        f"**Season:** {audit['season']}  |  **Week:** {audit['week']}  |  **Updated:** {audit['generated_at']}",
        "",
        "ET = kickoff Eastern; FD = FD Main; Buy-3 = hypothetical Buy-Down Over; Ensemble = Ensemble Proj; Tier = Decision (Composite Score).",
        "PLAY tiers: TOP PRIORITY >=75, STRONG LEAN >=65, LEAN >=58; otherwise PASS. Score is not a win percentage.",
        "",
        "## 1. Best Individual Straight Bets to Play Today",
        "",
        "| ET | Rank | Matchup | FD | Buy-3 | Ensemble | Edge | Tier |",
        "|---|---:|---|---:|---:|---:|---:|---|",
    ]
    for game in individuals:
        time = format_kickoff_et(game.get("kickoff"))
        edge_text = "N/A" if game["edge"] is None else f"{game['edge']:.2f}"
        lines.append(
            f"| {time} | #{confidence_ranks[id(game)]} | {game['matchup']} | {_format_number(game['fd_main'])} | "
            f"{_format_number(game['buy_down_over'])} | {_format_number(game['adjusted_projection'])} | "
            f"{edge_text} | {decision_label(game)} |"
        )
    if not individuals:
        lines.append("| - | - | No actionable overs | N/A | N/A | N/A | N/A | PASS |")

    lines += ["", "## 2. TOP PRIORITY and STRONG LEAN", "", table_rows(priority) if priority else "_No top-tier Overs._"]
    lines += [
        "",
        "## Live odds audit",
        "",
        f"- Odds API status: {audit.get('odds_api_status', 'UNKNOWN')}",
        f"- Odds API status code: {audit.get('odds_api_status_code') or 'N/A'}",
        f"- Odds API events returned: {audit.get('odds_events_returned', 0)}",
        f"- ESPN events: {audit.get('espn_events', audit.get('events', 0))}",
        f"- Schedule fallback events: {audit.get('schedule_events', 0)}",
        f"- ODDS_API_KEY: {audit.get('odds_key_detected', 'missing')}",
        f"- Sample bookmaker keys: {', '.join(audit.get('odds_sample_bookmaker_keys', [])) or 'none'}",
        f"- Matched games: {audit['matched_games']}",
        f"- Odds API message: {audit.get('odds_api_message') or 'None'}",
    ]
    if audit["matched_games"] == 0:
        lines.append(
            "- Unmatched sample: events "
            f"{'; '.join(audit.get('sample_event_matchups', [])) or 'none'}; "
            f"odds {'; '.join(audit.get('sample_odds_matchups', [])) or 'none'}; "
            f"prediction keys {', '.join(audit.get('sample_prediction_keys', [])) or 'none'}"
        )
    if audit.get("scoring_source") == "recorded_snapshot":
        lines.append("- Saved live-input snapshot rescored without refreshing feeds; Updated remains the original input timestamp.")
    lines += [
        "- FanDuel is preferred when available; other US bookmakers supply fallback market lines.",
        "- 3-point buy-down Overs are hypothetical alternate lines, not verified sportsbook offers.",
        "- Started games are retained in the ledger and excluded from actionable tables.",
        "- Projection formulas, market blend, contextual adjustments and +5.00 edge cap are unchanged; detailed evidence remains in JSON.",
        "- Form: last 5 games (65%) over season (35%); games in >=18 mph wind, heavy snow, or downpour are excluded from both windows.",
        "- Upcoming outdoor weather: forecast wind >=15 mph (-2.0 to -3.5) and precipitation probability >=60% (-1.5 to -2.5); indoor games receive no weather deduction.",
        "- Indoor dome boost: +1.5 to +2.5 for two top-15 passing (or >=64 plays/game) offenses on turf; defensive attrition: +2.0 to +3.5 for a >=7.5 Y/A offense vs. >=2 missing starting CB/S or edge rushers.",
        "- Composite weights: edge 35%, model probability 25%, explosiveness/pace/division/script 25%, movement/weather/value 15%; risk factors never veto a game.",
        "- Probability uses a supplied model probability or an uncalibrated normal-total estimate with 14-point standard deviation. Missing scoring factors are neutral and logged.",
        "- Main-line odds value and vig use verified main prices only, never invented buy-down prices. Missing critical projection/line inputs and started-game locks remain non-actionable.",
        "",
    ]

    lines += ["## 3. Ranked zero-overlap parlays", ""]
    if not parlays:
        lines += ["No valid remaining NFL parlays (fewer than 2 qualifying games).", ""]
    for index, parlay in enumerate(parlays, 1):
        lines += [f"### Parlay #{index}", "", table_rows(parlay), ""]

    secondary = [g for g in plain if g["decision"] == "LEAN"]
    lines += ["## 4. Secondary LEANS", "", table_rows(secondary) if secondary else "_No secondary LEANs._", ""]
    lines += ["## Full Week Slate Breakdown", "", full_slate_table(games), ""]
    (results / "README.md").write_text("\n".join(lines), encoding="utf-8")

    export = {
        "season": audit["season"],
        "week": audit["week"],
        "generated_at": audit["generated_at"],
        "games": games,
        "parlays": parlays,
        "audit": audit,
    }
    (results / "nfl_slate.json").write_text(json.dumps(export, indent=2), encoding="utf-8")

    archive = results / date
    archive.mkdir(parents=True, exist_ok=True)
    (archive / "README.md").write_text("\n".join(lines), encoding="utf-8")
    (archive / "nfl_slate.json").write_text(json.dumps(export, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--season", type=int)
    parser.add_argument("--week", type=int)
    args = parser.parse_args()
    live_season, live_week, _ = detect_current_slate()
    season = args.season or live_season
    week = args.week or live_week
    games, audit = build_slate(season, week)
    write_outputs(games, audit)
    print(json.dumps({
        "season": season,
        "week": week,
        "games": len(games),
        "odds_status": audit["odds_api_status"],
        "odds_api_status_code": audit["odds_api_status_code"],
        "odds_events": audit["odds_events_returned"],
        "espn_events": audit["espn_events"],
        "odds_key_detected": audit["odds_key_detected"],
        "sample_bookmaker_keys": audit["odds_sample_bookmaker_keys"],
    }))
    if not audit["matched_games"]:
        raise SystemExit("Production slate has no matched games; see the live odds audit.")


if __name__ == "__main__":
    main()
