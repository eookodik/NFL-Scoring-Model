"""Resolve model rows to the live ESPN slate and FanDuel totals."""

from __future__ import annotations

import re
from difflib import SequenceMatcher


TEAM_ALIASES = {
    "ARI": ("Arizona Cardinals", "Arizona", "Cards", "ARZ"),
    "ATL": ("Atlanta Falcons", "Atlanta"),
    "BAL": ("Baltimore Ravens", "Baltimore"),
    "BUF": ("Buffalo Bills", "Buffalo"),
    "CAR": ("Carolina Panthers", "Carolina"),
    "CHI": ("Chicago Bears", "Chicago"),
    "CIN": ("Cincinnati Bengals", "Cincinnati"),
    "CLE": ("Cleveland Browns", "Cleveland"),
    "DAL": ("Dallas Cowboys", "Dallas"),
    "DEN": ("Denver Broncos", "Denver"),
    "DET": ("Detroit Lions", "Detroit"),
    "GB": ("Green Bay Packers", "Green Bay", "GNB"),
    "HOU": ("Houston Texans", "Houston"),
    "IND": ("Indianapolis Colts", "Indianapolis"),
    "JAX": ("Jacksonville Jaguars", "Jacksonville", "JAC"),
    "KC": ("Kansas City Chiefs", "Kansas City", "KAN"),
    "LAC": ("Los Angeles Chargers", "LA Chargers", "San Diego Chargers", "SD"),
    "LAR": ("Los Angeles Rams", "LA Rams", "St Louis Rams", "STL", "LA"),
    "LV": ("Las Vegas Raiders", "Las Vegas", "Oakland Raiders", "OAK", "OAK"),
    "MIA": ("Miami Dolphins", "Miami"),
    "MIN": ("Minnesota Vikings", "Minnesota"),
    "NE": ("New England Patriots", "New England"),
    "NO": ("New Orleans Saints", "New Orleans", "NOR"),
    "NYG": ("New York Giants", "NY Giants"),
    "NYJ": ("New York Jets", "NY Jets"),
    "PHI": ("Philadelphia Eagles", "Philadelphia"),
    "PIT": ("Pittsburgh Steelers", "Pittsburgh"),
    "SEA": ("Seattle Seahawks", "Seattle"),
    "SF": ("San Francisco 49ers", "San Francisco", "San Francisco Forty Niners", "SFO"),
    "TB": ("Tampa Bay Buccaneers", "Tampa Bay", "Tampa Bay Bucs", "TAM"),
    "TEN": ("Tennessee Titans", "Tennessee"),
    "WAS": ("Washington Commanders", "Washington", "Washington Football Team", "Washington Redskins", "WSH"),
}

def normalize_name(name: str) -> str:
    name = (name or "").upper()
    name = re.sub(r"[^A-Z0-9 ]", " ", name)
    return " ".join(name.split())


NAME_TO_ABBREVIATION = {
    normalize_name(alias): abbreviation
    for abbreviation, aliases in TEAM_ALIASES.items()
    for alias in (abbreviation, *aliases)
}


def production_cutoff(week: int, requested: str = "") -> int:
    cutoff = max(1, week - 1)
    if requested and int(requested) != cutoff:
        raise ValueError(
            f"Week {week} requires training cutoff {cutoff}; got {requested}"
        )
    return cutoff


def normalize_team(name: str) -> str:
    """Return the nflverse team abbreviation for a full name or known alias."""
    normalized = normalize_name(name)
    if normalized in NAME_TO_ABBREVIATION:
        return NAME_TO_ABBREVIATION[normalized]
    return normalized


def matchup_key(away_team: str, home_team: str) -> str:
    return f"{normalize_team(away_team)}@{normalize_team(home_team)}".lower()


def team_aliases(name: str) -> set[str]:
    norm = normalize_name(name)
    canonical = normalize_team(name)
    aliases = {norm, canonical}
    words = norm.split()
    if words:
        aliases.add(words[-1])
    aliases.update({
        norm.replace("TEAM ", ""),
    })
    return {a for a in aliases if a}


def resolve_team(model_team: str, live_team: str) -> bool:
    normalized_model = normalize_team(model_team)
    normalized_live = normalize_team(live_team)
    if normalized_model and normalized_model == normalized_live:
        return True
    a = team_aliases(model_team)
    b = team_aliases(live_team)
    if a & b:
        return True
    ma = max((normalize_name(model_team),), key=len)
    mb = max((normalize_name(live_team),), key=len)
    return SequenceMatcher(None, ma, mb).ratio() >= 0.72


def match_game(model_row: dict, live_events: list[dict]) -> dict | None:
    away = model_row.get("away_team")
    home = model_row.get("home_team")
    for event in live_events:
        if resolve_team(str(away), str(event.get("away_team"))) and resolve_team(str(home), str(event.get("home_team"))):
            return event
    return None
