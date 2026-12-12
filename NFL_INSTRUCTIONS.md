# NFL Picks Instructions

When a user says "NFL picks", read `results/README.md` directly and present the latest slate.

- Use the standardized table fields and preserve the V1-V6 and Ensemble model labels.
- Do not recommend started games or pass/dismissed games as active bets.
- Buy-down totals are hypothetical alternate lines, not verified FanDuel offers.
- Apply the production guardrails before any Over recommendation.
- Preserve strict chronological kickoff ordering in Section 1 and retain its `Rank` column; rank is confidence/edge order, independent of row order.
- Always display the kickoff `Time (ET)` on every parlay leg, with legs sorted chronologically within each parlay.
