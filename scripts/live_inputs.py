"""Live NFL slate, injury, weather, and FanDuel market inputs."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

try:
    from .resolve_slate import matchup_key, normalize_team
except ImportError:
    from resolve_slate import matchup_key, normalize_team


ESPN_SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard"
ESPN_INJURIES = "https://site.api.espn.com/apis/site/v2/sports/football/nfl/injuries"
ODDS_URL = "https://api.the-odds-api.com/v4/sports/americanfootball_nfl/odds"


def http_json(url: str, timeout: int = 20):
    with urlopen(url, timeout=timeout) as response:
        if response.status >= 400:
            raise RuntimeError(f"HTTP {response.status}: {url}")
        return json.loads(response.read().decode("utf-8"))


def detect_current_slate() -> tuple[int, int, list[dict]]:
    try:
        data = http_json(ESPN_SCOREBOARD)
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
            games = pd.read_csv(schedule)
            games = games[(games["week"].eq(week)) & (games["game_type"].eq("REG"))].copy()
            for _, game in games.iterrows():
                gameday = str(game.get("gameday") or "")
                gametime = str(game.get("gametime") or "12:00")
                events.append({
                    "game_id": str(game.get("game_id")),
                    "kickoff": f"{gameday}T{gametime}:00",
                    "away_team": str(game.get("away_team")),
                    "home_team": str(game.get("home_team")),
                    "away_abbreviation": str(game.get("away_team")),
                    "home_abbreviation": str(game.get("home_team")),
                    "venue": None,
                    "roof_status": "OUTDOOR",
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
            "kickoff": competition.get("date") or event.get("date"),
            "away_team": away.get("team", {}).get("displayName") or away.get("team", {}).get("name"),
            "home_team": home.get("team", {}).get("displayName") or home.get("team", {}).get("name"),
            "away_abbreviation": away.get("team", {}).get("abbreviation"),
            "home_abbreviation": home.get("team", {}).get("abbreviation"),
            "venue": venue.get("fullName"),
            "roof_status": venue.get("indoor") and "DOME" or "OUTDOOR",
            "latitude": venue.get("location", {}).get("latitude") or address.get("latitude"),
            "longitude": venue.get("location", {}).get("longitude") or address.get("longitude"),
            "spread": None,
            "status": event.get("status", {}).get("type", {}).get("description"),
        })
    return season, week, events


def pull_injuries() -> dict[str, dict]:
    try:
        data = http_json(ESPN_INJURIES)
    except Exception:
        return {}
    injuries = {}
    for team in data.get("teams", data if isinstance(data, list) else []):
        team_name = team.get("displayName") or team.get("name")
        abbreviation = team.get("abbreviation")
        for injury in team.get("injuries", []):
            athlete = injury.get("athlete") or {}
            status = (injury.get("status") or injury.get("designation") or "").upper()
            position = athlete.get("position", {})
            position_name = position.get("abbreviation") or position.get("name") or ""
            if position_name.upper() in ("QB", "QUARTERBACK"):
                injuries[abbreviation or team_name] = {
                    "starting_qb_status": status,
                    "backup_qb": status in ("OUT", "DOUBTFUL"),
                }
    return injuries


def pull_weather(event: dict) -> dict:
    lat = event.get("latitude")
    lon = event.get("longitude")
    if lat is None or lon is None or event.get("roof_status") == "DOME":
        return {"wind_mph": None}
    params = urlencode({
        "latitude": lat,
        "longitude": lon,
        "hourly": "wind_speed_10m",
        "forecast_days": 3,
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
    })
    try:
        data = http_json(f"https://api.open-meteo.com/v1/forecast?{params}")
    except Exception:
        return {"wind_mph": None}
    hourly = data.get("hourly", {})
    times = hourly.get("time", [])
    speeds = hourly.get("wind_speed_10m", [])
    kickoff = event.get("kickoff")
    target = kickoff[:13] if isinstance(kickoff, str) else None
    if target:
        exact = [v for t, v in zip(times, speeds) if t[:13] == target[:13]]
        if exact:
            return {"wind_mph": max(exact)}
    return {"wind_mph": max(speeds) if speeds else None}


def pull_fanduel_odds() -> tuple[list[dict], dict]:
    key = os.getenv("ODDS_API_KEY")
    if not key:
        return [], {"status": "NO_KEY", "message": "ODDS_API_KEY is not configured"}
    params = urlencode({
        "apiKey": key,
        "regions": "us",
        "markets": "totals,spreads",
        "oddsFormat": "american",
    })
    try:
        data = http_json(f"{ODDS_URL}?{params}")
    except Exception as exc:
        return [], {"status": "ERROR", "message": str(exc)}
    headers = {}
    return data, headers


def extract_fanduel_markets(events: list[dict]) -> dict[str, dict]:
    markets = {}
    odds_events, _status = pull_fanduel_odds()
    if not odds_events:
        return markets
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
