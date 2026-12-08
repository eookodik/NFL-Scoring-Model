# Release criteria
A successful job is not evidence of forecast accuracy. A release is complete only when the model, data, and validation are traceable.
- Week-frozen forecasts and explicit cutoff, complete-game coverage check, no market inputs in independent forecast.
- Compare versions on identical forecast dates; threshold selection requires a later untouched test set. Report actual available half-point market and executed wager separately.
- Injury/weather inputs must be time-stamped and available pregame. No generic injury count, no treating absence as a zero adjustment. Missing sources must be flagged, not imputed as confirmed healthy/clear.
- Weather at kickoff in schedule data can be useful as an observational research feature but cannot substitute for historical forecasts. Historical injury reports must be verified for season availability and player IDs. Do not claim model fitted if dataset missing.
- Archive pregame projections with commit and input snapshot; postgame reconstruction must be labeled as such.
- Excel and CSV outputs; automated refresh after completed week; source snapshots retained.
- Predictions are not guarantees; empirical residual frequencies are exploratory, not calibrated probabilities.
