"""Live NFL slate, injury, weather, and FanDuel market inputs."""

from __future__ import annotations

import json
import os
import re
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

try:
    from .resolve_slate import matchup_key, normalize_team
except ImportError:
    from resolve_slate import matchup_key, normalize_team


ESPN_SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard"
ESPN_INJURIES = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/injuries"
ODDS_URL = "https://api.the-odds-api.com/v4/sports/americanfootball_nfl/odds"


class HTTPStatusError(RuntimeError):
    def __init__(self, status_code: int, url: str):
        super().__init__(f"HTTP {status_code}: {url}")
        self.status_code = status_code


def http_json(url: str, timeout: int = 20):
    with urlopen(url, timeout=timeout) as response:
        if response.status >= 400:
            raise RuntimeError(f"HTTP {response.status}: {url}")
        return json.loads(response.read().decode("utf-8"))


def http_json_with_status(url: str, timeout: int = 20) -> tuple[object, int]:
    with urlopen(url, timeout=timeout) as response:
        status_code = response.status
        if status_code >= 400:
            raise HTTPStatusError(status_code, url)
        return json.loads(response.read().decode("utf-8")), status_code


def detect_current_slate() -> tuple[int, int, list[dict]]:
    today = datetime.now(ZoneInfo("America/New_York")).date()
    params = urlencode({
        "dates": f"{today - timedelta(days=2):%Y%m%d}-{today + timedelta(days=7):%Y%m%d}",
    })
    try:
        data = http_json(f"{ESPN_SCOREBOARD}?{params}")
    except Exception:
        data = None
    if data:
        season = int(data.get("season", {}).get("year") or datetime.now(timezone.utc).year)
        week = int(data.get("week", {}).get("number") or 1)
    else:
        season = datetime.now(timezone.utc).year
        week = 1
        schedule = Path("data/raw/schedule_" + str(season) + ".csv")
        if schedule.exists():
            import pandas as pd
            games = pd.read_csv(schedule)
            today = datetime.now(timezone.utc).date()
            games["gameday"] = pd.to_datetime(games["gameday"], errors="coerce").dt.date
            future = games[games["gameday"].ge(today)]
            if not future.empty:
                week = int(future["week"].min())
            elif "week" in games:
                week = int(games["week"].max())
    events = []
    if not data:
        schedule = Path("data/raw/schedule_" + str(season) + ".csv")
        if schedule.exists():
            import pandas as pd
            games = pd.read_csv(schedule, dtype={"espn": "string"})
            games = games[(games["week"].eq(week)) & (games["game_type"].eq("REG"))].copy()
            for _, game in games.iterrows():
                gameday = str(game.get("gameday") or "")
                gametime = str(game.get("gametime") or "12:00")
                kickoff = datetime.fromisoformat(f"{gameday}T{gametime}").replace(
                    tzinfo=ZoneInfo("America/New_York")
                )
                espn_id = game.get("espn")
                game_id = str(espn_id).removesuffix(".0") if pd.notna(espn_id) else str(game.get("game_id"))
                events.append({
                    "game_id": game_id,
                    "source": "schedule",
                    "kickoff": kickoff.isoformat(),
                    "away_team": str(game.get("away_team")),
                    "home_team": str(game.get("home_team")),
                    "away_abbreviation": str(game.get("away_team")),
                    "home_abbreviation": str(game.get("home_team")),
                    "venue": None,
                    "roof_status": game.get("roof") if pd.notna(game.get("roof")) else "UNKNOWN",
                    "forecast_wind_mph": game.get("wind"),
                    "forecast_temperature_f": game.get("temp"),
                    "latitude": None,
                    "longitude": None,
                    "spread": None,
                    "status": "SCHEDULED",
                })
        return season, week, events
    for event in data.get("events", []):
        competition = event.get("competitions", [{}])[0]
        competitors = competition.get("competitors", [])
        home = next((c for c in competitors if c.get("homeAway") == "home"), {})
        away = next((c for c in competitors if c.get("homeAway") == "away"), {})
        venue = competition.get("venue") or {}
        address = venue.get("address") or {}
        events.append({
            "game_id": event.get("id"),
            "source": "espn",
            "kickoff": competition.get("date") or event.get("date"),
            "away_team": away.get("team", {}).get("displayName") or away.get("team", {}).get("name"),
            "home_team": home.get("team", {}).get("displayName") or home.get("team", {}).get("name"),
            "away_abbreviation": away.get("team", {}).get("abbreviation"),
            "home_abbreviation": home.get("team", {}).get("abbreviation"),
            "away_espn_team_id": away.get("team", {}).get("id"),
            "home_espn_team_id": home.get("team", {}).get("id"),
            "venue": venue.get("fullName"),
            "roof_status": venue.get("indoor") and "DOME" or "OUTDOOR",
            "latitude": venue.get("location", {}).get("latitude") or address.get("latitude"),
            "longitude": venue.get("location", {}).get("longitude") or address.get("longitude"),
            "spread": None,
            "status": event.get("status", {}).get("type", {}).get("description"),
            "espn_odds": competition.get("odds") or [],
        })
    return season, week, events


def pull_injuries() -> dict[str, dict]:
    try:
        data = http_json(ESPN_INJURIES)
    except Exception as exc:
        warnings.warn(f"ESPN injury feed unavailable: {exc}")
        return {}
    injuries = {}
    groups = data if isinstance(data, list) else data.get("injuries", data.get("teams", []))
    for team in groups:
        team_info = team.get("team") or team
        team_name = team_info.get("displayName") or team_info.get("name")
        abbreviation = team_info.get("abbreviation")
        for injury in team.get("injuries", []):
            athlete = injury.get("athlete") or {}
            athlete_team = (athlete.get("team") or {}).get("abbreviation")
            status = (injury.get("status") or injury.get("designation") or "").upper()
            position = athlete.get("position") or {}
            position_name = position.get("abbreviation") or position.get("name") or ""
            if position_name.upper() in ("QB", "QUARTERBACK"):
                team_key = athlete_team or abbreviation or team_name
                if not team_key:
                    continue
                row = {
                    "starting_qb_status": status,
                    "backup_qb": status in ("OUT", "DOUBTFUL"),
                    "athlete_id": str(athlete.get("id") or ""),
                }
                entry = injuries.setdefault(str(team_key).upper(), {"qb_injuries": []})
                entry["qb_injuries"].append(row)
    return injuries


def verify_questionable_qb(event: dict, side: str, injury: dict, season: int) -> dict:
    """Confirm a specific questionable QB only from explicit game-specific status."""
    candidates = injury.get("qb_injuries")
    if candidates is None:
        candidates = [injury] if injury else []
    if not candidates:
        return {}
    severity = {"OUT": 3, "DOUBTFUL": 2, "QUESTIONABLE": 1}
    result = dict(max(candidates, key=lambda row: severity.get(row.get("starting_qb_status"), 0)))
    if result.get("starting_qb_status") not in severity:
        return result
    team_id = event.get(f"{side}_espn_team_id")
    game_id = event.get("game_id")
    try:
        kickoff = datetime.fromisoformat(str(event.get("kickoff") or "").replace("Z", "+00:00"))
        pregame = kickoff.tzinfo is not None and datetime.now(timezone.utc) < kickoff
    except ValueError:
        pregame = False
    if not team_id or not game_id or event.get("source") != "espn" or not pregame:
        result["qb_verification"] = "UNAVAILABLE"
        return result
    depth_url = (
        "https://sports.core.api.espn.com/v2/sports/football/leagues/nfl/"
        f"seasons/{season}/teams/{team_id}/depthcharts"
    )
    try:
        depth = http_json(depth_url)
    except Exception as exc:
        warnings.warn(f"QB verification unavailable for {game_id} {side}: {exc}")
        result["qb_verification"] = "UNAVAILABLE"
        return result
    starters = set()
    for chart in depth.get("items", []):
        for position in chart.get("positions", []):
            pos = position.get("position") or {}
            if str(pos.get("abbreviation", "")).upper() != "QB":
                continue
            for entry in position.get("athletes", []):
                if str(entry.get("rank")) != "1":
                    continue
                athlete = entry.get("athlete") or {}
                ref = athlete.get("$ref", "")
                match = re.search(r"/athletes/(\d+)", ref)
                if match:
                    starters.add(match.group(1))
                elif athlete.get("id"):
                    starters.add(str(athlete["id"]))
    if len(starters) != 1:
        result["qb_verification"] = "UNCONFIRMED"
        return result
    athlete_id = next(iter(starters))
    matching = [row for row in candidates if row.get("athlete_id") == athlete_id]
    if not matching:
        return {"qb_verification": "STARTER_NOT_LISTED"}
    result = dict(max(matching, key=lambda row: severity.get(row.get("starting_qb_status"), 0)))
    if result.get("starting_qb_status") != "QUESTIONABLE":
        result["qb_verification"] = "STARTER_MATCHED"
        return result
    try:
        summary = http_json(f"https://site.api.espn.com/apis/site/v2/sports/football/nfl/summary?event={game_id}")
    except Exception as exc:
        warnings.warn(f"QB verification unavailable for {game_id} {side}: {exc}")
        result["qb_verification"] = "UNAVAILABLE"
        return result
    abbreviation = str(event.get(f"{side}_abbreviation") or "").upper()
    statuses = [
        str(item.get("status") or "").strip().upper()
        for group in summary.get("injuries", [])
        if str((group.get("team") or {}).get("abbreviation") or "").upper() == abbreviation
        for item in group.get("injuries", [])
        if str((item.get("athlete") or {}).get("id") or "") == athlete_id
    ]
    result["qb_verification"] = "UNCONFIRMED"
    if statuses and all(status in {"ACTIVE", "CLEARED", "AVAILABLE"} for status in statuses):
        result["starting_qb_status"] = "ACTIVE"
        result["qb_verification"] = "CONFIRMED_ACTIVE"
    elif any(status in ("OUT", "DOUBTFUL") for status in statuses):
        result["starting_qb_status"] = "OUT" if "OUT" in statuses else "DOUBTFUL"
        result["backup_qb"] = True
        result["qb_verification"] = "GAME_STATUS"
    return result


def pull_weather(event: dict) -> dict:
    try:
        from .contextual import venue
    except ImportError:
        from contextual import venue
    lat = event.get("latitude")
    lon = event.get("longitude")
    empty = {"wind_mph": None, "temperature_f": None, "precipitation_mm": None,
             "precip_probability": None}
    if venue(event.get("roof_status")) == "INDOOR":
        return empty
    if lat is None or lon is None:
        return {**empty, "wind_mph": event.get("forecast_wind_mph"),
                "temperature_f": event.get("forecast_temperature_f")}
    params = urlencode({
        "latitude": lat,
        "longitude": lon,
        "hourly": "wind_speed_10m,temperature_2m,precipitation,precipitation_probability",
        "forecast_days": 8,
        "timezone": "UTC",
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
    })
    try:
        data = http_json(f"https://api.open-meteo.com/v1/forecast?{params}")
    except Exception as exc:
        warnings.warn(f"Weather unavailable for {event.get('game_id')}: {exc}")
        return empty
    hourly = data.get("hourly", {})
    times = hourly.get("time", [])
    kickoff = event.get("kickoff")
    try:
        parsed = datetime.fromisoformat(str(kickoff).replace("Z", "+00:00"))
        target = parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H") if parsed.tzinfo else None
    except ValueError:
        target = None
    indices = [index for index, time in enumerate(times) if target and time[:13] == target]
    if not indices:
        warnings.warn(f"Kickoff-hour weather unavailable for {event.get('game_id')}")
        return empty
    index = indices[0]
    result = {}
    for key, column in (("wind_mph", "wind_speed_10m"), ("temperature_f", "temperature_2m"),
                        ("precipitation_mm", "precipitation"),
                        ("precip_probability", "precipitation_probability")):
        values = hourly.get(column, [])
        result[key] = values[index] if index < len(values) else None
    return result


def pull_fanduel_odds() -> tuple[list[dict], dict]:
    key = os.environ.get("ODDS_API_KEY", "").strip()
    diagnostics = {
        "odds_api_status": "NO_KEY",
        "odds_api_status_code": None,
        "odds_events_returned": 0,
        "odds_sample_bookmaker_keys": [],
        "odds_key_detected": "present" if key else "missing",
        "odds_api_message": None,
    }
    if not key:
        diagnostics["odds_api_message"] = "ODDS_API_KEY is not configured"
        return [], diagnostics
    params = urlencode({
        "apiKey": key,
        "regions": "us",
        "markets": "totals,spreads",
        "oddsFormat": "american",
    })
    try:
        data, status_code = http_json_with_status(f"{ODDS_URL}?{params}")
    except Exception as exc:
        diagnostics["odds_api_status"] = "HTTP_ERROR"
        diagnostics["odds_api_status_code"] = getattr(exc, "code", getattr(exc, "status_code", None))
        diagnostics["odds_api_message"] = str(exc)
        return [], diagnostics
    diagnostics["odds_api_status_code"] = status_code
    diagnostics["odds_events_returned"] = len(data) if isinstance(data, list) else 0
    diagnostics["odds_sample_bookmaker_keys"] = sorted({
        bookmaker.get("key", "")
        for event in (data if isinstance(data, list) else [])
        for bookmaker in event.get("bookmakers", [])
        if bookmaker.get("key")
    })[:8]
    diagnostics["odds_api_status"] = "OK" if data else "EMPTY"
    return data if isinstance(data, list) else [], diagnostics


def extract_fanduel_markets(
    events: list[dict],
    odds_events: list[dict] | None = None,
) -> dict[str, dict]:
    markets = {}
    if odds_events is None:
        odds_events, _status = pull_fanduel_odds()
    preferred_books = ("fanduel", "draftkings", "betmgm", "caesars")
    for event in odds_events:
        bookmakers = event.get("bookmakers", [])
        by_key = {book.get("key", "").lower(): book for book in bookmakers}
        ordered_books = [by_key[key] for key in preferred_books if key in by_key]
        ordered_books.extend(book for book in bookmakers if book not in ordered_books)

        totals_line = None
        totals_bookmaker = None
        spread_line = None
        spread_bookmaker = None
        home_team = normalize_team(event.get("home_team", ""))
        for bookmaker in ordered_books:
            bookmaker_key = bookmaker.get("key", "").lower()
            for market in bookmaker.get("markets", []):
                if market.get("key") == "totals":
                    outcomes = market.get("outcomes", [])
                    total_outcome = next(
                        (outcome for outcome in outcomes if str(outcome.get("name", "")).casefold() == "over"),
                        None,
                    )
                    if total_outcome is None:
                        total_outcome = next(
                            (outcome for outcome in outcomes if str(outcome.get("name", "")).casefold() == "under"),
                            None,
                        )
                    point = _odds_point(total_outcome)
                    if totals_line is None and point is not None:
                        totals_line = point
                        totals_bookmaker = bookmaker_key
                elif market.get("key") == "spreads":
                    home_outcome = next(
                        (
                            outcome for outcome in market.get("outcomes", [])
                            if normalize_team(outcome.get("name", "")) == home_team
                        ),
                        None,
                    )
                    point = _odds_point(home_outcome)
                    if spread_line is None and point is not None:
                        spread_line = point
                        spread_bookmaker = bookmaker_key

            if totals_line is not None and spread_line is not None:
                break

        if totals_line is not None or spread_line is not None:
            markets[matchup_key(event.get("away_team", ""), event.get("home_team", ""))] = {
                "fd_main": totals_line,
                "spread": spread_line,
                "totals_bookmaker": totals_bookmaker,
                "spread_bookmaker": spread_bookmaker,
            }

    preferred_espn_providers = ("draftkings", "espn bet", "consensus")
    for event in events:
        key = matchup_key(event.get("away_team", ""), event.get("home_team", ""))
        current = markets.setdefault(key, {
            "fd_main": None,
            "spread": None,
            "totals_bookmaker": None,
            "spread_bookmaker": None,
        })
        if current["fd_main"] is not None and current["spread"] is not None:
            continue
        espn_candidates = []
        for odds in event.get("espn_odds", []):
            provider = odds.get("provider") or {}
            name = str(provider.get("name") or odds.get("providerName") or "").strip().lower()
            over_under = _odds_point({"point": odds.get("overUnder")})
            spread = _odds_point({"point": odds.get("spread")})
            if over_under is None and spread is None:
                continue
            espn_candidates.append((name, over_under, spread))
        espn_candidates.sort(
            key=lambda row: (
                preferred_espn_providers.index(row[0])
                if row[0] in preferred_espn_providers
                else len(preferred_espn_providers)
            )
        )
        for provider, over_under, spread in espn_candidates:
            if current["fd_main"] is None and over_under is not None:
                current["fd_main"] = over_under
                current["totals_bookmaker"] = f"espn:{provider or 'consensus'}"
            if current["spread"] is None and spread is not None:
                current["spread"] = spread
                current["spread_bookmaker"] = f"espn:{provider or 'consensus'}"
            if current["fd_main"] is not None and current["spread"] is not None:
                break
        if current["fd_main"] is None and current["spread"] is None:
            markets.pop(key)
    return markets


def _odds_point(outcome: dict | None) -> float | None:
    if not outcome:
        return None
    try:
        point = float(outcome.get("point"))
    except (TypeError, ValueError):
        return None
    return point if point == point else None


def update_market_log(events: list[dict], live_markets: dict[str, dict], path: str | Path) -> list[dict]:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    first_column = "first_observed_total"
    existing = {}
    if path.exists():
        import pandas as pd
        frame = pd.read_csv(path)
        for row in frame.to_dict("records"):
            key = str(row.get("game_id"))
            existing[key] = row

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    import pandas as pd
    rows = []
    for event in events:
        key = matchup_key(event.get("away_team", ""), event.get("home_team", ""))
        market = live_markets.get(key, {})
        game_id = str(event.get("game_id"))
        old = existing.get(game_id, {})
        first = old.get(first_column) if old else market.get("fd_main")
        if first is None:
            first = market.get("fd_main")
        row = {
            "game_id": game_id,
            "as_of_utc": now,
            "away_team": event.get("away_team"),
            "home_team": event.get("home_team"),
            "first_observed_total": first,
            "fd_main": market.get("fd_main"),
            "spread": market.get("spread"),
            "source": f"the-odds-api/{market.get('totals_bookmaker') or 'unavailable'}",
            "spread_bookmaker": market.get("spread_bookmaker"),
        }
        existing[game_id] = row
        rows.append(row)
    pd.DataFrame(existing.values()).to_csv(path, index=False)
    return rows
