# M1: a machine learning stock ranker. Rules fixed before any model was trained

Written 2026-12-15. Paper only. The model has no order path and nothing in `desk/` reads it.

## Question

Can a model that learns from price, volume and our event data pick S&P 500 stocks that beat the average S&P 500 stock over
the next week, after costs?

## Data

- Prices: DATA/yahoo, daily. Universe: DATA/events/universe.json, one share class per company. A stock counts only from its
  "Date added" in DATA/events/sp500.wiki. Companies that left the index are missing, so some survivor bias remains.
- Every feature must be unchanged when a stock's whole price history is multiplied by a constant and its volume divided by
  it, because later splits do that to old Yahoo prices (PREREG3.md, deviation 1). A test enforces this.
- Features, known at the close of the decision day:
  - returns over 1, 5, 20, 60, 120 and 250 sessions, and 250 sessions skipping the last 20
  - volatility over 20 and 60 sessions, beta to SPY over 250, distance from the 250-session high, distance from the 50 and
    200-session means
  - volume against its 60-session mean, log dollar volume over 20 sessions, mean absolute return over dollar volume over 20
    sessions, high-low range over 20 sessions, overnight and intraday return sums over 20 sessions
  - sector as one-hot, and the stock's 20-session return less its sector's
  - our events: number of each event type in the last 20 and 60 sessions, from physical_events.csv, records_events.csv and
    round2_events.csv, by the date the event was public
- Each numeric feature is turned into its rank among that day's members, from -0.5 to 0.5. Missing becomes 0.

## Model and timing

- Decision on the last session of each week, at the close. Trade at the next session's open. Sell at the open after the next
  decision. Target: the rank of that open-to-open return among that week's members.
- Two models with fixed settings, never tuned: ridge regression (alpha 1000) and gradient boosted trees (scikit-learn
  HistGradientBoostingRegressor: 300 trees, learning rate 0.03, 15 leaves, 500 rows a leaf at least, L2 10, no early
  stopping, seed 20261215). M1 is the mean of their two ranks.
- Walk forward: for each calendar year from 2012 the models are trained again on every earlier week from 2005 on, leaving out
  weeks whose sale is less than 10 sessions before the year starts.
- The portfolio holds the top fifth by M1, equal weights. Cost: 0.05% of traded value a side, at 0x, 1x and 2x.

## Tests

- Development: 2012 to 2020. Judging: 2021 on, run once. No choice is made from the development result.
- Primary, one test: weekly return of the M1 top fifth minus the equal-weight members, after 1x cost, judging period. Pass:
  the mean is positive, the 95% quarter-block bootstrap interval is above zero and p is under 0.05.
- Secondary, with Holm over them: ridge alone, trees alone, M1 top fifth minus bottom fifth, M1 without the event features.
- Baselines without learning: 250-session momentum skipping the last 20, and 5-session reversal. Beating the average stock
  but not these is reported as such.
- Controls: targets shuffled within each week must give nothing before cost. A planted signal must be found.
- Also reported: rank correlation by year, turnover, result by year, beta to the average member and the mean after removing
  it, the ten most important features.
- Deflated Sharpe: the trial count is this study's tests plus the 40 event tests and the 416 alphas, because all of them
  were judged on the same years.

## What the result can mean

The judging years were already used for the event tests (PREREG2.md) and the alpha test (PREREG3.md). No feature was chosen
from those results, but the period is not fresh. A pass earns a forward paper test, nothing more. A fail is reported as a
fail, and the model is not changed and judged again on these years.

## Deviations

None yet.
