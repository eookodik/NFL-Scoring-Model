# NFL Scoring Model

Private research project for independent NFL team-score and game-total forecasting. Initial repository implementation, not a validated production model.

## Run
Python 3.11+; install with `pip install -r requirements.txt`.
Run `python scripts/collect.py --season 2026` to retrieve nflverse schedules and play-by-play. Run `python scripts/backtest.py --season 2026 --cutoff 12` for chronological score-based baseline forecasts and grading. Run `python scripts/audit.py` to grade the recorded Week 13 predictions. Outputs go in reports/. The collection workflow supports manual execution and an initial push-triggered validation. Run `python scripts/advanced.py --season 2026 --cutoff 12` to compare V1–V4 and an equal-weight ensemble on identical week-frozen samples. See docs/advanced_model.md for exact feature definitions and limitations.

## Rules
Forecast each offense against opposing defense independently before looking at sportsbook lines. Use only pregame information. Record original forecast, market, target market minus 3, actual available half-point line, and final result separately. No ATS inputs. Do not assume consensus totals are FanDuel. Preserve timestamps and versions. Prefer lower half-point if exact target unavailable; do not claim availability without verification. No calibrated confidence until independently validated.

Advanced features (EPA, explosive rushing/passing, red zone, drives, tempo, turnovers, roster and weather) must be fitted and tested with point-in-time data; missing values are not zero. See docs/methodology.md. The score-based baseline here is a new reproducible implementation, not a reproduction of earlier workbook coefficients. The Week 13 archive is transcribed from prior conversation, not independently reverified.

## Status
Data ingestion and baseline code are initial implementations; remote execution and source availability must be verified. No historical advanced model, sportsbook feed, or automatic injury/weather adjustment has been validated.

## Advanced implementation
Advanced models and input schemas have been added; execution and data quality must be verified. Raw data snapshots are retained as workflow artifacts for 90 days, not permanently committed. No verified historical injury, weather, or FanDuel-specific dataset is yet present.

## Production slate

Run `python scripts/production.py --season 2026 --week 14` to generate `results/README.md` and `results/nfl_slate.json`. The production layer applies guardrails, live FanDuel totals/spreads when `ODDS_API_KEY` is available, ESPN injuries, and Open-Meteo weather. Missing live data is marked as `DATA_MISSING`; no missing-critical-input Over is recommended.

Production reads the generated `reports/generated/advanced_predictions.csv` (equal-weight ensemble), falling back to `baseline_<season>_through_w<week-1>.csv`. Files in `predictions/` are historical grading records, not production forecasts. The workflow trains through the week before the active slate; its optional manual cutoff must match that week. A run with no prediction rows or no matched games fails after writing its audit rather than publishing an empty slate.

When prior-week scoring and `team_game_features.csv` are complete, production replaces the upstream team scores with direct offense-versus-defense ability estimates. The heuristic combines each offense's points per game with its EPA per play, yards per play and red-zone touchdown rate, and the opposing defense's points and yards allowed; league rates normalize these factors, not shrink the score toward the league mean. This heuristic is not fitted or validated. If either side lacks the required data, production retains the upstream prediction and identifies its `projection_source` as `upstream_model`; missing upstream predictions remain missing. The recommendation projection blends 75% market and 25% model, with the existing edge cap and injury adjustments.

The complementary style layer uses the collected nflverse play-by-play for each team's last five completed regular-season games **before the current week** (fewer early in the season). Explosive rate counts 20+ yard runs and passes per run/pass play; red-zone TD rate is offensive TDs per drive reaching the 20; pass-defense leakiness is 20+ yard passes allowed per pass. The league reference is the mean of available teams' recent rates. For each offense, if all three rates exceed their league references, the layer adds up to 1.25 points; if all three are below, it subtracts up to 1.25. It averages differences scaled by 5 percentage points, 20 percentage points, and 5 percentage points respectively, capped to one in magnitude. Mixed signals add zero. The game adjustment is applied after the market blend, capped at ±2.5 before the existing projection/edge bounds; missing inputs leave it unavailable, not zero. The slate JSON records the rates and adjustment. These heuristic thresholds are not fitted or validated.

Questionable QBs retain the existing no-penalty behavior. For an ESPN game with a questionable QB, the live check compares the reported athlete ID to ESPN's current QB1 depth chart and the game-specific injury feed; only an explicit active/cleared/available status for the same player is marked confirmed. Missing, ambiguous, or unavailable feeds are not confirmation, and unrelated guardrails still apply. The feed may not publish an explicit active status; roster membership or absence from an injury list alone does not establish game-day availability.

For spreads of at least 10.5, the favorite's prior-week scoring determines the blowout guardrail. At 27 or more points per game and a buy-down of 42.5 or less, `BLOWOUT_HIGH_OFFENSE` downgrades the normal edge-based decision by one tier; other guardrails still apply. Above-average but sub-27 offenses at those totals are not blocked by the blowout flag. Below-average offenses, totals above 42.5, and cases where the necessary offensive ability is unknown remain blocked.

The workflow collects the schedule before its final week detection, so an unavailable ESPN scoreboard can fall back to the collected schedule. Manual runs on a non-main branch upload results as artifacts without committing them to main.

The collection workflow runs daily at 10:13 AM, 1:43 PM, and 6:13 PM Eastern, including Friday and Saturday. GitHub may delay scheduled runs. After a successful main-branch publish it sends a `model-updated` repository dispatch to Cross-Sport-Parlay-Builder; configure the `GH_PAT` secret with access to that repository (the default `GITHUB_TOKEN` is normally limited to this repository). An authorization failure produces a warning instead of failing the published run. The active week's slate includes Friday and Saturday games, and started games retain their earlier predictions and are locked.

ESPN's scoreboard is queried with an explicit date range from two days ago through seven days ahead in `America/New_York`, including Friday and Saturday games even when the default scoreboard rolls forward. Valid NFL Odds API matchups kicking off within the next seven days supplement missing ESPN events without duplicating ESPN games; when a collected schedule is available, only matchups in the active week are added. Games without a model prediction are still evaluated but marked `DATA_MISSING` and passed; no projection or venue/weather data is invented. The audit reports ESPN, schedule fallback, and Odds API fallback counts separately.

## Performance grading

Run `python grade_nfl.py` from a full Git checkout to reconstruct the final published pre-kickoff decisions and grade completed games using ESPN's public scoreboard. The deduplicated ledger is `data/nfl_settled_log.csv`; the tier breakdown and Week 13–14 historical picks are in `results/NFL_PERFORMANCE.md`. A pre-kickoff PASS withdraws an earlier pick, while post-kickoff game locks do not. Week 13's CSV is a retrospective transcription and its pre-kickoff provenance cannot be verified; its grading line follows the audit's market-minus-three target. PLAY remains its own tier. Other market-only CSVs contain no decisions and cannot establish picks. Percentages exclude pushes and pending games; season-to-date begins at Week 13. The grading workflow runs at 8:25 AM Eastern, adjusting for daylight saving time, and can also be started manually.
