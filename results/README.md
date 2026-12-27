# Latest NFL slate

**Context model update:** Future evaluations log last-five weather restoration, indoor boosts, defensive attrition, outdoor weather deductions, missing inputs, cap effects, and `SLOW_GRINDER` / `RUN_CLOCK_SCRIPT` in each Full Week Slate row and the JSON ledger. Context points are applied after the market blend, before the existing +5.00 edge cap. See `NFL_INSTRUCTIONS.md` for thresholds and required evidence.

**Historical context coverage:** All 16 game rows below are `CONTEXT_UNAVAILABLE (historical ledger)`. This saved slate predates the contextual upgrade; no new boosts, weather values, health assumptions, or recommendations have been fabricated from unavailable inputs. Started games remain frozen; the next production run evaluates upcoming games with the upgraded math.

**Season:** 2026  |  **Week:** 16  |  **Updated:** 2026-12-27T02:34:47+00:00

## 1. Best Individual Straight Bets to Play Today

| Time (ET) | Rank | Matchup | FD Main | Buy-Down Over | Ensemble Proj | Edge | Decision |
|---|---:|---|---:|---:|---:|---:|---|
| Sun 1:00 PM | #4 | TB @ ATL | 41.5 | 38.5 | 41.1 | 2.61 | LEAN |
| Sun 4:25 PM | #2 | SF @ KC | 47.5 | 44.5 | 49.4 | 4.88 | TOP PRIORITY |
| Sun 8:20 PM | #1 | JAX @ DAL | 54.5 | 51.5 | 56.5 | 5.00 | TOP PRIORITY |
| Mon 8:15 PM | #3 | NYG @ DET | 49.5 | 46.5 | 51.2 | 4.69 | TOP PRIORITY |

## 2. TOP PRIORITY and STRONG LEAN

| Time (ET) | Matchup | FD Main | Buy-Down Over | Ensemble Proj | Edge | Decision |
|---|---|---:|---:|---:|---:|---|
| Sun 4:25 PM | SF @ KC | 47.5 | 44.5 | 49.4 | 4.88 | TOP PRIORITY |
| Sun 8:20 PM | JAX @ DAL | 54.5 | 51.5 | 56.5 | 5.00 | TOP PRIORITY |
| Mon 8:15 PM | NYG @ DET | 49.5 | 46.5 | 51.2 | 4.69 | TOP PRIORITY |

## Live odds audit

- Odds API status: OK
- Odds API status code: 200
- Odds API events returned: 25
- ESPN events: 0
- Schedule fallback events: 16
- ODDS_API_KEY: present
- Sample bookmaker keys: betmgm, betonlineag, betrivers, betus, bovada, circasports, draftkings, fanatics
- Matched games: 16
- Odds API message: None
- FanDuel is preferred when available; other US bookmakers supply fallback market lines.
- 3-point buy-down Overs are hypothetical alternate lines, not verified sportsbook offers.
- Started games are retained in the ledger and excluded from actionable tables.

## 3. Ranked zero-overlap parlays

### Parlay #1

| Time (ET) | Matchup | FD Main | Buy-Down Over | Ensemble Proj | Edge | Decision |
|---|---|---:|---:|---:|---:|---|
| Sun 4:25 PM | SF @ KC | 47.5 | 44.5 | 49.4 | 4.88 | TOP PRIORITY |
| Sun 8:20 PM | JAX @ DAL | 54.5 | 51.5 | 56.5 | 5.00 | TOP PRIORITY |
| Mon 8:15 PM | NYG @ DET | 49.5 | 46.5 | 51.2 | 4.69 | TOP PRIORITY |

## 4. Secondary LEANS

| Time (ET) | Matchup | FD Main | Buy-Down Over | Ensemble Proj | Edge | Decision |
|---|---|---:|---:|---:|---:|---|
| Sun 1:00 PM | TB @ ATL | 41.5 | 38.5 | 41.1 | 2.61 | LEAN |

## Full Week Slate Breakdown

| Time (ET) | Matchup | FD Main | Buy-Down Over | Ensemble Proj | Edge | Decision | Guardrail / Notes |
|---|---|---:|---:|---:|---:|---|---|
| Thu 8:15 PM | HOU @ PHI | 35.5 | 32.5 | 36.1 | 3.60 | PASS | GAME_LOCK, STYLE=-0.62 |
| Fri 1:00 PM | GB @ CHI | 47.5 | 44.5 | 48.7 | 4.23 | PASS | ANTI_STEAM, GAME_LOCK, STYLE=+0.00 |
| Fri 4:30 PM | BUF @ DEN | 52.5 | 49.5 | 48.5 | -1.00 | PASS | QB_OUT, GAME_LOCK, STYLE=+0.59, HOME_QB_UNAVAILABLE |
| Fri 8:15 PM | LA @ SEA | 38.5 | 35.5 | 38.7 | 3.22 | PASS | ANTI_STEAM, GAME_LOCK, STYLE=-0.27 |
| Sat 4:30 PM | CIN @ IND | 53.5 | 50.5 | 52.3 | 1.79 | PASS | GAME_LOCK, STYLE=-0.39 |
| Sat 8:00 PM | WAS @ MIN | 42.5 | 39.5 | 40.5 | 1.04 | PASS | GAME_LOCK, STYLE=+0.00 |
| Sun 1:00 PM | ARI @ NO | 44.5 | 41.5 | 38.4 | -3.07 | PASS | QB_OUT, STYLE=+0.25, AWAY_QB_UNAVAILABLE, HOME_QB_UNAVAILABLE |
| Sun 1:00 PM | CAR @ PIT | 42.5 | 39.5 | 37.7 | -1.76 | PASS | QB_OUT, STYLE=+0.00, HOME_QB_UNAVAILABLE |
| Sun 1:00 PM | CLE @ BAL | 41.5 | 38.5 | 40.8 | 2.29 | PASS | STYLE=+0.06 |
| Sun 1:00 PM | LAC @ MIA | 41.5 | 38.5 | 37.9 | -0.56 | PASS | STYLE=-0.67 |
| Sun 1:00 PM | NE @ NYJ | 40.5 | 37.5 | 34.4 | -3.13 | PASS | QB_OUT, STYLE=+0.00, AWAY_QB_UNAVAILABLE |
| Sun 1:00 PM | TB @ ATL | 41.5 | 38.5 | 41.1 | 2.61 | LEAN | STYLE=+0.00 |
| Sun 4:05 PM | TEN @ LV | 51.5 | 48.5 | 50.9 | 2.43 | PASS | STYLE=+0.00 |
| Sun 4:25 PM | SF @ KC | 47.5 | 44.5 | 49.4 | 4.88 | TOP PRIORITY | STYLE=-0.50 |
| Sun 8:20 PM | JAX @ DAL | 54.5 | 51.5 | 56.5 | 5.00 | TOP PRIORITY | STYLE=+0.00 |
| Mon 8:15 PM | NYG @ DET | 49.5 | 46.5 | 51.2 | 4.69 | TOP PRIORITY | STYLE=+0.00 |
