"""Resolve model rows to the live ESPN slate and FanDuel totals."""

from __future__ import annotations

import re
from difflib import SequenceMatcher


ABBREVIATIONS = {
    "ARZ": "ARI", "JAC": "JAX", "OAK": "LV", "SD": "LAC", "STL": "LA",
}


def normalize_name(name: str) -> str:
    name = (name or "").upper()
    name = re.sub(r"[^A-Z0-9 ]", " ", name)
    return " ".join(name.split())


def team_aliases(name: str) -> set[str]:
    norm = normalize_name(name)
    aliases = {norm}
    words = norm.split()
    if words:
        aliases.add(words[-1])
    aliases.update({
        norm.replace("TEAM ", ""),
    })
    return {a for a in aliases if a}


def resolve_team(model_team: str, live_team: str) -> bool:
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
