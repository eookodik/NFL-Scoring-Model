"""Recent play-by-play style signals used outside the core projection."""

from pathlib import Path
import warnings

import pandas as pd


def load_recent_style(season: int, week: int) -> tuple[dict, dict]:
    schedule_path = Path(f"data/raw/schedule_{season}.csv")
    pbp_path = Path(f"data/raw/pbp_{season}.parquet")
    if not schedule_path.exists() or not pbp_path.exists():
        return {}, {}
    schedule = pd.read_csv(schedule_path)
    required = {"game_id", "week", "away_team", "home_team", "away_score", "home_score"}
    if not required.issubset(schedule.columns):
        warnings.warn("Recent style unavailable: schedule columns missing")
        return {}, {}
    completed = schedule[
        schedule.week.lt(week) & schedule.away_score.notna() & schedule.home_score.notna()
    ].copy()
    if "game_type" in completed:
        completed = completed[completed.game_type.eq("REG")]
    if completed.empty:
        return {}, {}
    order = ["week"]
    if "gameday" in completed:
        order.append("gameday")
    completed = completed.sort_values(order).reset_index(drop=True)
    columns = ["game_id", "posteam", "defteam", "play_type", "yards_gained",
               "yardline_100", "touchdown", "td_team", "drive"]
    try:
        pbp = pd.read_parquet(pbp_path, columns=columns)
    except (ValueError, KeyError) as exc:
        warnings.warn(f"Recent style unavailable: {exc}")
        return {}, {}
    pbp = pbp[pbp.game_id.isin(completed.game_id) & pbp.posteam.notna() & pbp.defteam.notna()]
    pbp = pbp[pbp.play_type.isin(["pass", "run"])].copy()
    if pbp.empty:
        return {}, {}
    keys = ["game_id", "posteam", "defteam"]
    pbp["explosive"] = pbp.yards_gained.ge(20).where(pbp.yards_gained.notna())
    pbp["pass_explosive"] = pbp.explosive.where(pbp.play_type.eq("pass"))
    pbp["passing_yards"] = pbp.yards_gained.where(pbp.play_type.eq("pass"), 0)
    plays = pbp.groupby(keys).agg(
        explosive=("explosive", "sum"), plays=("explosive", "count"),
        pass_explosive=("pass_explosive", "sum"), passes=("pass_explosive", "count"),
        passing_yards=("passing_yards", "sum"),
    ).reset_index()
    drives = pbp[pbp.drive.notna()].copy()
    drives["rz"] = drives.yardline_100.le(20).where(drives.yardline_100.notna())
    drives["off_td"] = drives.touchdown.eq(1) & drives.td_team.eq(drives.posteam)
    drives = drives.groupby(keys + ["drive"]).agg(rz=("rz", "max"), td=("off_td", "max")).reset_index()
    drives = drives[drives.rz.eq(True)]
    rz = drives.groupby(keys).agg(rz_drives=("drive", "size"), rz_td=("td", "sum")).reset_index()
    history = plays.merge(rz, on=keys, how="left").merge(
        completed[["game_id"]].reset_index(names="order"), on="game_id"
    ).sort_values("order")
    team_games = pd.concat([
        completed[["game_id", "away_team"]].rename(columns={"away_team": "team"}),
        completed[["game_id", "home_team"]].rename(columns={"home_team": "team"}),
    ]).merge(completed[["game_id"]].reset_index(names="order"), on="game_id")
    team_games = team_games.sort_values("order").groupby("team", sort=False).tail(5)
    offense = history.merge(team_games[["game_id", "team"]], left_on=["game_id", "posteam"],
                            right_on=["game_id", "team"])
    defense = history.merge(team_games[["game_id", "team"]], left_on=["game_id", "defteam"],
                            right_on=["game_id", "team"])
    off_totals = offense.groupby("posteam")[["explosive", "plays", "rz_td", "rz_drives"]].sum()
    def_totals = defense.groupby("defteam")[["pass_explosive", "passes"]].sum()
    ranks = offense.groupby("posteam").agg(
        explosive=("explosive", "sum"), plays=("plays", "sum"),
        passing_yards=("passing_yards", "mean"), games=("game_id", "nunique"))
    ranks = ranks[ranks.games.eq(team_games.groupby("team").size()) & ranks.plays.gt(0)]
    explosive_ranks = (ranks.explosive / ranks.plays).rank(ascending=False, method="min")
    passing_ranks = ranks.passing_yards.rank(ascending=False, method="min")
    teams = {}
    for team in off_totals.index.intersection(def_totals.index):
        off, deff = off_totals.loc[team], def_totals.loc[team]
        expected = team_games.team.eq(team).sum()
        if (off.plays and off.rz_drives and deff.passes
                and offense.posteam.eq(team).sum() == expected
                and defense.defteam.eq(team).sum() == expected):
            teams[str(team).upper()] = {
                "explosive_rate": float(off.explosive / off.plays),
                "red_zone_td_rate": float(off.rz_td / off.rz_drives),
                "pass_explosive_allowed_rate": float(deff.pass_explosive / deff.passes),
                "offense_games": int(offense.posteam.eq(team).sum()),
                "defense_games": int(defense.defteam.eq(team).sum()),
            }
    if not teams:
        league = {}
    else:
        league = {key: sum(row[key] for row in teams.values()) / len(teams)
                  for key in ("explosive_rate", "red_zone_td_rate", "pass_explosive_allowed_rate")}
    # Absolute NFL ranks require the full 32-team field, independent of red-zone availability.
    if len(ranks) == 32:
        for team in ranks.index:
            teams.setdefault(str(team).upper(), {}).update({
                "explosive_rank": int(explosive_ranks.loc[team]),
                "passing_rank": int(passing_ranks.loc[team]),
            })
    return teams, league


def style_adjustment(offense: dict, defense: dict, league: dict) -> float | None:
    keys = ("explosive_rate", "red_zone_td_rate", "pass_explosive_allowed_rate")
    if any(key not in league for key in keys) or any(
        key not in source for key, source in zip(keys, (offense, offense, defense))
    ):
        return None
    differences = [
        (offense[keys[0]] - league[keys[0]]) / 0.05,
        (offense[keys[1]] - league[keys[1]]) / 0.20,
        (defense[keys[2]] - league[keys[2]]) / 0.05,
    ]
    if all(value > 0 for value in differences):
        return 1.25 * min(1.0, sum(differences) / 3)
    if all(value < 0 for value in differences):
        return 1.25 * max(-1.0, sum(differences) / 3)
    return 0.0


def load_pace_profile(season: int, week: int) -> dict:
    """Last-five-game pace, pass efficiency, and EPA ranks; rank 32 is slowest / worst EPA."""
    schedule_path = Path(f"data/raw/schedule_{season}.csv")
    pbp_path = Path(f"data/raw/pbp_{season}.parquet")
    if not schedule_path.exists() or not pbp_path.exists():
        return {}
    try:
        schedule = pd.read_csv(schedule_path)
        completed = schedule[schedule.week.lt(week) & schedule.away_score.notna()
                             & schedule.home_score.notna()].copy()
        if "game_type" in completed:
            completed = completed[completed.game_type.eq("REG")]
        completed = completed.sort_values(["week", "gameday"] if "gameday" in completed else ["week"])
        wanted = ["game_id", "play_id", "posteam", "defteam", "play_type", "yards_gained", "epa",
                  "drive", "game_seconds_remaining", "qtr", "score_differential"]
        import pyarrow.parquet as pq
        available = set(pq.ParquetFile(pbp_path).schema.names)
        if not {"game_id", "posteam", "play_type", "yards_gained", "epa"}.issubset(available):
            return {}
        pbp = pd.read_parquet(pbp_path, columns=[c for c in wanted if c in available])
    except Exception as exc:
        warnings.warn(f"Pace profile unavailable: {exc}")
        return {}
    games = pd.concat([
        completed[["game_id", "away_team"]].rename(columns={"away_team": "team"}),
        completed[["game_id", "home_team"]].rename(columns={"home_team": "team"}),
    ]).merge(completed[["game_id"]].reset_index(drop=True).reset_index(names="order"), on="game_id")
    recent = games.sort_values("order").groupby("team", sort=False).tail(5)
    pbp = pbp[pbp.game_id.isin(recent.game_id) & pbp.posteam.notna()].copy()
    if pbp.empty:
        return {}
    timed = {"play_id", "drive", "game_seconds_remaining", "qtr", "score_differential"} <= set(pbp.columns)
    if timed:
        pbp = pbp.sort_values(["game_id", "play_id"])
        pbp["elapsed"] = pbp.groupby("game_id").game_seconds_remaining.diff().mul(-1)
        same_drive = pbp.drive.eq(pbp.groupby("game_id").drive.shift())
        neutral = pbp.qtr.le(3) & pbp.score_differential.abs().le(7)
        pbp["neutral_pace"] = pbp.elapsed.where(same_drive & neutral & pbp.elapsed.between(1, 60))
    scrimmage = pbp[pbp.play_type.isin(["pass", "run"])].copy()
    scrimmage["pass_yards"] = scrimmage.yards_gained.where(scrimmage.play_type.eq("pass"))
    scrimmage["is_pass"] = scrimmage.play_type.eq("pass")
    profile = {}
    for team, team_games in recent.groupby("team"):
        mine = scrimmage[scrimmage.posteam.eq(team) & scrimmage.game_id.isin(team_games.game_id)]
        attempts = int(mine.is_pass.sum())
        if mine.empty or len(team_games) < 5 or not attempts:
            continue
        profile[str(team).upper()] = {
            "plays_per_game": float(len(mine) / len(team_games)),
            "ypa": float(mine.pass_yards.sum() / attempts),
            "yards_per_play": float(mine.yards_gained.mean()),
            "passing_yards_per_game": float(mine.pass_yards.sum() / len(team_games)),
            "epa_per_play": float(mine.epa.mean()),
            "pace_sec_per_snap": float(mine.neutral_pace.mean()) if timed and mine.neutral_pace.notna().any() else None,
        }
    if len(profile) == 32:
        epa = pd.Series({t: v["epa_per_play"] for t, v in profile.items()})
        pass_rank = pd.Series({t: v["passing_yards_per_game"] for t, v in profile.items()})
        yards_rank = pd.Series({t: v["yards_per_play"] for t, v in profile.items()})
        pace = pd.Series({t: v["pace_sec_per_snap"] for t, v in profile.items()}).dropna()
        for team, value in epa.rank(ascending=False, method="min").items():
            profile[team]["off_epa_rank"] = int(value)
        for team, value in pass_rank.rank(ascending=False, method="min").items():
            profile[team]["passing_rank"] = int(value)
        for team, value in yards_rank.rank(ascending=False, method="min").items():
            profile[team]["yards_per_play_rank"] = int(value)
        if len(pace) == 32:
            for team, value in pace.rank(ascending=True, method="min").items():
                profile[team]["pace_rank"] = int(value)
    return profile
