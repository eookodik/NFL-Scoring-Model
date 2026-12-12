import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import live_inputs
from scripts.resolve_slate import match_game, matchup_key, normalize_team


TEAM_NAMES = {
    "ARI": "Arizona Cardinals",
    "ATL": "Atlanta Falcons",
    "BAL": "Baltimore Ravens",
    "BUF": "Buffalo Bills",
    "CAR": "Carolina Panthers",
    "CHI": "Chicago Bears",
    "CIN": "Cincinnati Bengals",
    "CLE": "Cleveland Browns",
    "DAL": "Dallas Cowboys",
    "DEN": "Denver Broncos",
    "DET": "Detroit Lions",
    "GB": "Green Bay Packers",
    "HOU": "Houston Texans",
    "IND": "Indianapolis Colts",
    "JAX": "Jacksonville Jaguars",
    "KC": "Kansas City Chiefs",
    "LAC": "Los Angeles Chargers",
    "LAR": "Los Angeles Rams",
    "LV": "Las Vegas Raiders",
    "MIA": "Miami Dolphins",
    "MIN": "Minnesota Vikings",
    "NE": "New England Patriots",
    "NO": "New Orleans Saints",
    "NYG": "New York Giants",
    "NYJ": "New York Jets",
    "PHI": "Philadelphia Eagles",
    "PIT": "Pittsburgh Steelers",
    "SEA": "Seattle Seahawks",
    "SF": "San Francisco 49ers",
    "TB": "Tampa Bay Buccaneers",
    "TEN": "Tennessee Titans",
    "WAS": "Washington Commanders",
}


WEEK_14_MATCHUPS = [
    ("MIN", "NE"),
    ("TB", "BAL"),
    ("NO", "CAR"),
    ("ATL", "CLE"),
    ("TEN", "DET"),
    ("CHI", "MIA"),
    ("DEN", "NYJ"),
    ("IND", "PHI"),
    ("HOU", "WAS"),
    ("LAC", "LV"),
    ("KC", "CIN"),
    ("NYG", "SEA"),
    ("LAR", "SF"),
    ("BUF", "GB"),
    ("PIT", "JAX"),
]


def test_full_team_names_normalize_to_all_32_model_abbreviations():
    assert len(TEAM_NAMES) == 32
    for abbreviation, full_name in TEAM_NAMES.items():
        assert normalize_team(full_name) == abbreviation
        assert normalize_team(abbreviation) == abbreviation


def test_common_abbreviation_variations_normalize():
    assert normalize_team("JAC") == normalize_team("JAX") == "JAX"
    assert normalize_team("LA") == normalize_team("LAR") == "LAR"
    assert normalize_team("WSH") == normalize_team("WAS") == "WAS"


def test_all_15_week_14_games_match_full_odds_api_names():
    model_rows = [
        {"away_team": away, "home_team": home}
        for away, home in WEEK_14_MATCHUPS
    ]
    odds_events = [
        {
            "away_team": TEAM_NAMES[away],
            "home_team": TEAM_NAMES[home],
        }
        for away, home in WEEK_14_MATCHUPS
    ]
    assert all(match_game(row, odds_events) is not None for row in model_rows)
    assert len({matchup_key(event["away_team"], event["home_team"]) for event in odds_events}) == 15


def test_fanduel_market_extraction_uses_canonical_matchup_key(monkeypatch):
    odds_event = {
        "away_team": "Buffalo Bills",
        "home_team": "Green Bay Packers",
        "bookmakers": [{
            "key": "fanduel",
            "markets": [
                {
                    "key": "totals",
                    "outcomes": [{"name": "Over", "point": 47.5}],
                },
                {
                    "key": "spreads",
                    "outcomes": [{"name": "Green Bay Packers", "point": -2.5}],
                },
            ],
        }],
    }
    monkeypatch.setattr(live_inputs, "pull_fanduel_odds", lambda: ([odds_event], {}))
    result = live_inputs.extract_fanduel_markets([])
    assert result["buf@gb"]["fd_main"] == 47.5
    assert result["buf@gb"]["spread"] == -2.5
    assert result["buf@gb"]["totals_bookmaker"] == "fanduel"
    assert result["buf@gb"]["spread_bookmaker"] == "fanduel"
