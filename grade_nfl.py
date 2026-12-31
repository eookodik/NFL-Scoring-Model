#!/usr/bin/env python3
"""Reconstruct published NFL picks and grade them against ESPN final scores."""

from __future__ import annotations

import csv
import io
import json
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from scripts.live_inputs import ESPN_SCOREBOARD, http_json
from scripts.resolve_slate import normalize_team

ET = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parent
LEDGER = ROOT / "data/nfl_settled_log.csv"
REPORT = ROOT / "results/NFL_PERFORMANCE.md"
TIERS = ("TOP PRIORITY", "PLAY", "STRONG LEAN", "LEAN")
FIELDS = ("date", "season", "week", "kickoff_et", "matchup", "tier", "side",
          "line", "observed_at_utc", "source", "score", "total", "result")


@dataclass(frozen=True)
class Decision:
    kickoff: datetime
    season: int
    week: int
    away: str
    home: str
    tier: str
    side: str
    line: Decimal | None
    observed: datetime
    source: str

    @property
    def key(self):
        return (self.kickoff.astimezone(ET).date(), self.away, self.home)


def timestamp(value: str, naive_zone=timezone.utc) -> datetime:
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return result.replace(tzinfo=naive_zone) if result.tzinfo is None else result


def git(*args: str, check=True) -> str:
    result = subprocess.run(
        ["git", "-C", str(ROOT), *args], text=True, capture_output=True, check=False
    )
    if result.returncode and check:
        raise RuntimeError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout if result.returncode == 0 else ""


def git_file(commit: str, path: str) -> str:
    return git("show", f"{commit}:{path}", check=False)


def parse_tables(markdown: str) -> dict[str, dict[str, str]]:
    """Prefer the full slate, which includes pregame PASS withdrawals."""
    sections = re.split(r"(?m)^## ", markdown)
    full = [s for s in sections if s.startswith("Full Week Slate Breakdown")]
    sections = full or sections
    rows = {}
    for section in sections:
        header = None
        for line in section.splitlines():
            if not line.startswith("|"):
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if "Matchup" in cells and ("Decision" in cells or "Tier" in cells):
                aliases = {"Tier": "Decision", "Buy-3": "Buy-Down Over", "Notes": "Guardrail / Notes"}
                header = [aliases.get(cell, cell) for cell in cells]
            elif header and len(cells) == len(header):
                row = dict(zip(header, cells))
                if "@" in row["Matchup"]:
                    away, home = row["Matchup"].split("@", 1)
                    rows[f"{normalize_team(away)}@{normalize_team(home)}"] = row
    return rows


def slate_decisions(text: str, markdown: str, published: datetime, source: str):
    data = json.loads(text)
    observed = max(timestamp(data["generated_at"]), published)
    rows = parse_tables(markdown)
    seen = set()
    for game in data["games"]:
        away = normalize_team(game["away_team"])
        home = normalize_team(game["home_team"])
        key = f"{away}@{home}"
        row = rows.get(key)
        if row:
            seen.add(key)
        tier = (row["Decision"] if row else game["decision"]).strip().upper()
        tier = re.sub(r"\s+\(\d+(?:\.\d+)?\)$", "", tier)
        line = (row.get("Buy-Down Over") if row else game.get("buy_down_over"))
        side = "OVER"
        kickoff = timestamp(game["kickoff"], ET)
        if (observed >= kickoff or game.get("game_locked")
                or "GAME_LOCK" in (game.get("flags") or [])
                or "GAME_LOCK" in (row or {}).get("Guardrail / Notes", "")
                or "Game already started" in (row or {}).get("Guardrail / Notes", "")
                or "Already started;" in (row or {}).get("Guardrail / Notes", "")):
            continue
        if tier in TIERS and (line is None or str(line).strip() in ("", "N/A")):
            raise ValueError(f"{source}: {key} has a {tier} decision without a total")
        yield Decision(kickoff, int(data["season"]), int(data["week"]), away, home,
                       tier, side, Decimal(str(line)) if tier in TIERS else None,
                       observed, source)
    if set(rows) - seen:
        raise ValueError(f"{source}: README matchups missing from slate JSON: {sorted(set(rows) - seen)}")


def recorded_csv(text: str, published: datetime, source: str):
    """Include the Week 13 transcription without implying it was published pregame."""
    for row in csv.DictReader(io.StringIO(text)):
        away, home = (normalize_team(team) for team in row["matchup"].split("-", 1))
        kickoff = timestamp(row["kickoff_et"], ET)
        tier = row["rating"].strip().upper()
        line = Decimal(row["market_total"]) - Decimal("3") if tier in TIERS else None
        yield Decision(kickoff, kickoff.year, 13, away, home, tier, "OVER",
                       line, published, source)


def ledger_csv(text: str):
    reader = csv.DictReader(io.StringIO(text))
    if not set(FIELDS).issubset(reader.fieldnames or []):
        raise ValueError("Existing settled ledger does not have the expected provenance columns")
    for row in reader:
        away, home = (normalize_team(team) for team in row["matchup"].split("@", 1))
        decision = Decision(timestamp(row["kickoff_et"], ET), int(row["season"]),
                            int(row["week"]), away, home, row["tier"], row["side"],
                            Decimal(row["line"]), timestamp(row["observed_at_utc"]), row["source"])
        retrospective = (decision.season == 2026 and decision.week == 13
                         and decision.source.endswith(":predictions/week13_recorded.csv"))
        if (decision.observed >= decision.kickoff and not retrospective) or decision.tier not in TIERS:
            raise ValueError(f"Invalid settled ledger provenance: {row}")
        yield decision


def reconstruct():
    if git("rev-parse", "--is-shallow-repository").strip() == "true":
        raise RuntimeError("Full git history is required; run git fetch --unshallow first")
    history = git("log", "--reverse", "--format=COMMIT %H %cI", "--name-only",
                  "--", "results", "predictions/week13_recorded.csv", "data/nfl_settled_log.csv")
    best = {}
    commit = None
    published = None
    paths = []

    def include(decisions):
        for decision in decisions:
            old = best.get(decision.key)
            priority = (decision.observed < decision.kickoff, decision.observed)
            if old is None or priority > (old.observed < old.kickoff, old.observed):
                best[decision.key] = decision

    def process():
        if not commit:
            return
        slates = set()
        for path in paths:
            if path == "results/README.md" or re.fullmatch(r"results/\d{4}-\d\d-\d\d/README\.md", path):
                slates.add(path.rsplit("/", 1)[0])
            elif path == "results/nfl_slate.json" or re.fullmatch(r"results/\d{4}-\d\d-\d\d/nfl_slate\.json", path):
                slates.add(path.rsplit("/", 1)[0])
        for directory in sorted(slates):
            slate = git_file(commit, f"{directory}/nfl_slate.json")
            markdown = git_file(commit, f"{directory}/README.md")
            if not slate:
                raise ValueError(f"{commit[:12]}:{directory} has no slate JSON for kickoff verification")
            filename = "README.md" if markdown else "nfl_slate.json"
            include(slate_decisions(slate, markdown, published, f"{commit[:12]}:{directory}/{filename}"))
        if "predictions/week13_recorded.csv" in paths:
            include(recorded_csv(git_file(commit, "predictions/week13_recorded.csv"),
                                 published, f"{commit[:12]}:predictions/week13_recorded.csv"))
        if "data/nfl_settled_log.csv" in paths:
            include(ledger_csv(git_file(commit, "data/nfl_settled_log.csv")))

    for line in history.splitlines():
        if line.startswith("COMMIT "):
            process()
            _, commit, time = line.split()
            published = timestamp(time)
            paths = []
        elif line:
            paths.append(line)
    process()
    if LEDGER.exists():
        include(ledger_csv(LEDGER.read_text()))
    return sorted((d for d in best.values() if d.tier in TIERS),
                  key=lambda d: (d.kickoff, d.away, d.home))


def scoreboard(params=None):
    url = ESPN_SCOREBOARD + ("?" + urlencode(params) if params else "")
    data = http_json(url)
    if not isinstance(data, dict) or not isinstance(data.get("events"), list):
        raise ValueError(f"Invalid ESPN scoreboard response: {url}")
    return data


def event_scores(data):
    scores = {}
    for event in data["events"]:
        competition = event["competitions"][0]
        competitors = {c["homeAway"]: c for c in competition["competitors"]}
        away, home = competitors["away"], competitors["home"]
        when = timestamp(competition.get("date") or event["date"]).astimezone(ET).date()
        key = (when, normalize_team(away["team"]["abbreviation"]),
               normalize_team(home["team"]["abbreviation"]))
        status = competition.get("status", event.get("status", {})).get("type", {})
        if status.get("completed") is True and status.get("name") == "STATUS_FINAL":
            if key in scores:
                raise ValueError(f"Duplicate ESPN event for {key}")
            scores[key] = (int(away["score"]), int(home["score"]))
    return scores


def grade(decision, score):
    if score is None:
        return "PENDING"
    total = sum(score)
    if total == decision.line:
        return "PUSH"
    won = total > decision.line if decision.side == "OVER" else total < decision.line
    return "WIN" if won else "LOSS"


def record(decision, scores):
    score = scores.get(decision.key)
    return {
        "date": decision.key[0].isoformat(), "season": decision.season, "week": decision.week,
        "kickoff_et": decision.kickoff.astimezone(ET).isoformat(),
        "matchup": f"{decision.away} @ {decision.home}", "tier": decision.tier,
        "side": decision.side, "line": str(decision.line),
        "observed_at_utc": decision.observed.astimezone(timezone.utc).isoformat(),
        "source": decision.source, "score": f"{score[0]}-{score[1]}" if score else "",
        "total": sum(score) if score else "", "result": grade(decision, score),
    }


def table(rows):
    output = ["| Tier | W | L | P | Pending | Win % |",
              "|---|---:|---:|---:|---:|---:|"]
    for tier in TIERS:
        counts = Counter(row["result"] for row in rows if row["tier"] == tier)
        wins, losses = counts["WIN"], counts["LOSS"]
        rate = f"{100 * wins / (wins + losses):.1f}%" if wins + losses else "—"
        output.append(f"| {tier} | {wins} | {losses} | {counts['PUSH']} | {counts['PENDING']} | {rate} |")
    return output


def render(rows, season, week, now):
    current = [r for r in rows if r["season"] == season and r["week"] >= 13]
    historical = [r for r in current if r["week"] in (13, 14)]
    finished = [r for r in current if r["result"] != "PENDING"]
    last = max((r["date"] for r in finished), default=None)
    slate = [r for r in current if r["date"] == last]
    week_rows = [r for r in current if r["week"] == week]
    lines = ["# NFL performance", "",
             f"ESPN current season: **{season}** | Current NFL week: **{week}**", "",
             "Win % excludes pushes and pending games. Scores are away–home; only ESPN completed games are graded.",
             "Lines are model-recommended totals, not verified sportsbook offers.",
             "Week 13 picks are a retrospective transcription, not independently verified as pre-kickoff.",
             "Week 14 and later use the final published pre-kickoff decision; pre-kickoff PASS withdraws a pick.",
             "", f"## Last Slate ({last or 'no completed picks'})", ""]
    lines += table(slate)
    if slate:
        lines += ["", "| Matchup | Pick | Tier | Score | Total | Result |",
                  "|---|---|---|---:|---:|---|"]
        lines += [f"| {r['matchup']} | {r['side']} {r['line']} | {r['tier']} | {r['score']} | {r['total']} | {r['result']} |" for r in slate]
    lines += ["", f"## Current NFL Week ({week})", ""] + table(week_rows)
    lines += ["", "## Week 13–14 Historical", ""] + table(historical)
    if historical:
        lines += ["", "| Week | Date (ET) | Matchup | Pick | Tier | Score | Total | Result |",
                  "|---:|---|---|---|---|---:|---:|---|"]
        lines += [f"| {r['week']} | {r['date']} | {r['matchup']} | {r['side']} {r['line']} | {r['tier']} | {r['score'] or '—'} | {r['total'] if r['total'] != '' else '—'} | {r['result']} |" for r in historical]
    lines += ["", f"## Season-to-Date (Week 13+, {season})", ""] + table(current)
    unresolved = [r for r in current if r["result"] == "PENDING" and r["date"] <= now.astimezone(ET).date().isoformat()]
    if unresolved:
        lines += ["", f"**Pending verification:** {len(unresolved)} pick(s) have no matching completed ESPN score."]
    return "\n".join(lines) + "\n"


def main():
    decisions = reconstruct()
    now = datetime.now(timezone.utc)
    current = scoreboard()
    season, week = int(current["season"]["year"]), int(current["week"]["number"])
    scores = {}
    for day in sorted({d.key[0] for d in decisions if d.key[0] <= now.astimezone(ET).date()}):
        scores.update(event_scores(scoreboard({"dates": day.strftime("%Y%m%d"), "limit": 100})))
    rows = [record(d, scores) for d in decisions]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    report = render(rows, season, week, now)
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(output.getvalue())
    REPORT.write_text(report)
    print(f"Recorded {len(rows)} picks; {sum(r['result'] != 'PENDING' for r in rows)} graded.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"NFL grading failed: {exc}", file=sys.stderr)
        sys.exit(1)
