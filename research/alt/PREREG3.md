# Vibe-Trading alpha library on our prices: rules fixed before any return was computed

Written 2026-12-15. Research only. Software: HKUDS/Vibe-Trading, commit 6f5078f, MIT licence, run in Docker with no
network, no API key and no broker. Prices are ours (DATA/yahoo, daily, adjusted), mounted read-only.

## Why not use its own score

`alpha bench` ranks each alpha by the correlation between the signal at today's close and the return from that same
close to the next one. Nobody can trade at a close that the signal still needs. It also leaves out costs unless asked.
Its labels are reported, but they do not decide anything here.

## Rules

- Universe: today's S&P 500 in DATA/events/universe.json, one share class per company. Same survivor bias as PREREG2.md.
- Alphas: every alpha in alpha101, gtja191, qlib158, academic and fundamental that computes from daily price and volume.
  An alpha that needs other data is skipped and counted.
- Signal: known at the close of day t. Trade at the open of day t+1.
- Portfolio: each day, long the top fifth and short the bottom fifth by signal, equal weights, 100% long and 100% short.
  Held five days: the weights are the mean of the last five daily portfolios. Returns run open to open.
- Cost: 0.05% of traded value a side. Also shown at 0x and 2x. Borrow fees are left out, so results are optimistic.
- Choosing, 2012-01-01 to 2020-12-31 only: the side of each alpha is the sign of its mean return before cost. Alphas are
  ranked by Sharpe after 1x cost.
- Judging, 2021-01-01 onward, run once.

## Tests

- Primary, one test: the equal-weight mix of the 20 best alphas from the choosing period, after 1x cost, judging period.
  It passes if the mean is positive, the 95% quarter-block bootstrap interval is above zero and the p is under 0.05.
- Secondary: every alpha by itself in the judging period, Holm and Benjamini-Hochberg over all alphas, and the deflated
  Sharpe of the best one with the number of alphas as trials.
- Descriptive: long only, the top fifth of the mix against the equal-weight universe, after cost, because a small account
  may not be able to short. Also how many alphas that its own rule calls alive in the choosing period stay alive later.

## Deviations

1. 2026-12-15, after the first judging result was seen (Sharpe 0.95 after cost, p = 0.002). Two faults in the test made
   it look better than it is. Both fixes can only be judged on data already seen once, so the corrected run is weaker
   evidence than a fresh test. Both runs are reported. The corrected run C decides.
   - Look-ahead through split adjustment. Yahoo divides old prices by every later split. An alpha that compares price
     levels between stocks, such as gtja191_126 = (close+high+low)/3, then buys the stocks that will split later, which
     are the ones that will rise. Fix: multiply each stock's prices by a random constant and divide its volume by it. An
     alpha whose daily portfolio changes by more than 2% of gross weight is dropped from both periods.
   - Stocks counted before they were in the index. A stock added in 2024 because it had risen was bought in 2021. Fix: a
     stock has a signal only from its "Date added" in the Wikipedia table. Companies that left the index are still
     missing, so some survivor bias remains.
   - Runs: A as first made, B with the first fix, C with both. The 20 best are chosen again in each.
