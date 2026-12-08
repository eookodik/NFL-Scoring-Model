# NFL Scoring Model

Private research project for independent NFL team-score and game-total forecasting. Initial repository implementation, not a validated production model.

## Run
Python 3.11+; install with `pip install -r requirements.txt`.
Run `python scripts/collect.py --season 2026` to retrieve nflverse schedules and play-by-play. Run `python scripts/backtest.py --season 2026 --cutoff 12` for chronological score-based baseline forecasts and grading. Run `python scripts/audit.py` to grade the recorded Week 13 predictions. Outputs go in reports/. The collection workflow is manually triggered.

## Rules
Forecast each offense against opposing defense independently before looking at sportsbook lines. Use only pregame information. Record original forecast, market, target market minus 3, actual available half-point line, and final result separately. No ATS inputs. Do not assume consensus totals are FanDuel. Preserve timestamps and versions. Prefer lower half-point if exact target unavailable; do not claim availability without verification. No calibrated confidence until independently validated.

Advanced features (EPA, explosive rushing/passing, red zone, drives, tempo, turnovers, roster and weather) must be fitted and tested with point-in-time data; missing values are not zero. See docs/methodology.md. The score-based baseline here is a new reproducible implementation, not a reproduction of earlier workbook coefficients. The Week 13 archive is transcribed from prior conversation, not independently reverified.

## Status
Data ingestion and baseline code are initial implementations; remote execution and source availability must be verified. No historical advanced model, sportsbook feed, or automatic injury/weather adjustment has been validated.
