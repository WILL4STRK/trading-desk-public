# Real-world events against stock prices: results

Run 2026-12-15 with the rules in PREREG2.md. Research only. The desk is unchanged.

## Summary

1. **No signal passed.** 20 event types, two holding periods, 40 primary tests, today's S&P 500, 2012 to 2026.
2. The smallest Holm p is 0.18 (SNOW-SITE, 5 sessions), and there the short lost money. The bar is 0.05.
3. The highest deflated Sharpe is 0.57 (8K-CYBER, 20 sessions) on 13 trades. The bar usually used is 0.95.
4. Snow at headquarters or plants: stocks rose afterwards, so the short lost. Most of the rise is shared by other stocks
   entered on the same days, which points to winter rather than snow.
5. Three news tests (strikes, plant accidents, cyberattacks) did not run. GDELT refused 413 of 420 queries.

## All tests

Mean per trade after 1x cost (0.05% a side), in the predicted direction. Holdout is 2021 on. "Same-day, before cost"
compares each stock with the average S&P 500 stock entered that day. It is descriptive.

| test | days | dev n | dev mean | holdout n | holdout mean | 95% interval | p | Holm p | BH p | Sharpe | deflated | same-day, before cost | verdict |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| SNOW-HQ | 5 | 1568 | -0.27% | 697 | -0.33% | -0.60% to -0.04% | 0.030 | 1.00 | 0.20 | -0.23 | 0.00 | -0.13% | fail |
| SNOW-HQ | 20 | 1568 | -0.39% | 695 | -1.21% | -2.08% to -0.21% | 0.014 | 0.54 | 0.18 | -0.46 | 0.00 | -0.25% | fail |
| SNOW-SITE | 5 | 3000 | -0.21% | 1404 | -0.47% | -0.77% to -0.17% | 0.004 | 0.18 | 0.18 | -0.95 | 0.00 | -0.26% | fail |
| SNOW-SITE | 20 | 3000 | -0.27% | 1397 | -1.10% | -2.00% to -0.26% | 0.014 | 0.54 | 0.18 | -0.61 | 0.00 | -0.33% | fail |
| COLD-SITE | 5 | 2094 | -0.30% | 1497 | -0.21% | -0.49% to +0.14% | 0.172 | 1.00 | 0.58 | -0.28 | 0.00 | -0.10% | fail |
| COLD-SITE | 20 | 2073 | -0.70% | 1490 | -0.91% | -2.28% to +0.38% | 0.187 | 1.00 | 0.58 | 0.32 | 0.08 | -0.10% | fail |
| HEAT-SITE | 5 | 2350 | -0.24% | 1866 | -0.12% | -0.31% to +0.11% | 0.267 | 1.00 | 0.66 | -0.52 | 0.00 | -0.06% | fail |
| HEAT-SITE | 20 | 2350 | +0.30% | 1787 | +0.04% | -0.51% to +0.60% | 0.871 | 1.00 | 0.97 | -0.01 | 0.02 | +0.03% | fail |
| STORM-SITE | 5 | 1412 | -0.01% | 928 | -0.08% | -0.50% to +0.34% | 0.704 | 1.00 | 0.93 | -0.19 | 0.01 | -0.05% | fail |
| STORM-SITE | 20 | 1412 | -0.00% | 928 | +0.16% | -0.39% to +0.75% | 0.580 | 1.00 | 0.93 | 0.16 | 0.04 | -0.27% | fail |
| QUAKE-SITE | 5 | 103 | -0.95% | 16 | -0.27% |  |  |  |  | 0.30 | 0.05 | -0.97% | too few |
| QUAKE-SITE | 20 | 103 | +0.64% | 16 | +0.72% |  |  |  |  | 0.20 | 0.05 | -0.84% | too few |
| FEMA-SITE | 5 | 3318 | -0.15% | 2483 | -0.08% | -0.37% to +0.24% | 0.623 | 1.00 | 0.93 | 0.16 | 0.03 | -0.11% | fail |
| FEMA-SITE | 20 | 3318 | -0.18% | 2441 | -0.14% | -0.75% to +0.47% | 0.660 | 1.00 | 0.93 | 0.47 | 0.14 | -0.08% | fail |
| FDA | 5 | 144 | -0.15% | 152 | -0.16% | -0.71% to +0.42% | 0.569 | 1.00 | 0.93 | -0.17 | 0.00 | -0.19% | fail |
| FDA | 20 | 124 | -0.41% | 128 | +0.17% | -0.84% to +1.32% | 0.756 | 1.00 | 0.93 | -0.08 | 0.01 | -0.03% | fail |
| NHTSA | 5 | 113 | -0.11% | 112 | +0.44% | -0.19% to +1.11% | 0.180 | 1.00 | 0.58 | 0.39 | 0.10 | +0.42% | fail |
| NHTSA | 20 | 86 | -0.37% | 69 | +1.22% | -0.56% to +2.77% | 0.147 | 1.00 | 0.58 | 0.40 | 0.11 | +1.15% | fail |
| CPSC | 5 | 155 | -0.08% | 123 | -0.67% | -1.26% to -0.12% | 0.024 | 0.87 | 0.19 | -0.72 | 0.00 | -0.54% | fail |
| CPSC | 20 | 144 | -0.34% | 118 | +0.00% | -1.32% to +1.21% | 0.999 | 1.00 | 1.00 | -0.15 | 0.00 | +0.28% | fail |
| WIKI | 5 | 1388 | -0.08% | 1350 | -0.20% | -0.50% to +0.11% | 0.206 | 1.00 | 0.59 | -0.32 | 0.00 | -0.08% | fail |
| WIKI | 20 | 1079 | +0.09% | 1016 | -0.16% | -0.87% to +0.58% | 0.659 | 1.00 | 0.93 | 0.01 | 0.01 | +0.03% | fail |
| DOJ | 5 | 216 | -0.07% | 129 | -0.31% | -1.14% to +0.48% | 0.446 | 1.00 | 0.89 | -0.39 | 0.00 | -0.38% | fail |
| DOJ | 20 | 209 | -0.78% | 126 | +0.51% | -1.22% to +2.25% | 0.555 | 1.00 | 0.93 | 0.03 | 0.02 | +0.21% | fail |
| 8K-EXEC | 5 | 9119 | -0.10% | 6467 | -0.02% | -0.13% to +0.09% | 0.777 | 1.00 | 0.93 | -0.02 | 0.01 | +0.09% | fail |
| 8K-EXEC | 20 | 7986 | -0.19% | 5650 | +0.04% | -0.28% to +0.34% | 0.805 | 1.00 | 0.93 | 0.10 | 0.02 | +0.11% | fail |
| 8K-LAYOFF | 5 | 271 | +0.27% | 136 | -1.16% | -2.35% to -0.07% | 0.046 | 1.00 | 0.26 | -0.99 | 0.00 | -1.07% | fail |
| 8K-LAYOFF | 20 | 266 | +0.24% | 132 | -1.84% | -3.40% to -0.35% | 0.018 | 0.68 | 0.18 | -0.56 | 0.00 | -1.50% | fail |
| 8K-IMPAIR | 5 | 151 | -0.33% | 56 | +0.56% | -0.54% to +1.68% | 0.315 | 1.00 | 0.66 | 0.45 | 0.13 | +0.65% | fail |
| 8K-IMPAIR | 20 | 149 | -0.52% | 53 | -0.34% | -2.89% to +2.21% | 0.803 | 1.00 | 0.93 | -0.04 | 0.01 | +0.01% | fail |
| 8K-CYBER | 5 | 0 |  | 13 | +1.90% | +0.59% to +5.19% | 0.076 | 1.00 | 0.38 | 0.71 | 0.36 | +2.32% | too few |
| 8K-CYBER | 20 | 0 |  | 13 | +4.27% | -0.05% to +12.07% | 0.122 | 1.00 | 0.54 | 1.02 | 0.57 | +4.63% | too few |
| KEV | 5 | 0 |  | 348 | +0.04% | -0.16% to +0.25% | 0.714 | 1.00 | 0.93 | 0.04 | 0.02 | +0.11% | fail |
| KEV | 20 | 0 |  | 239 | +0.13% | -0.63% to +0.91% | 0.745 | 1.00 | 0.93 | 0.05 | 0.03 | +0.11% | fail |
| RAIL | 5 | 227 | +0.13% | 197 | +0.01% | -0.37% to +0.33% | 0.966 | 1.00 | 1.00 | -0.20 | 0.00 | +0.06% | fail |
| RAIL | 20 | 141 | +0.40% | 107 | +0.31% | -0.62% to +1.25% | 0.517 | 1.00 | 0.93 | 0.00 | 0.01 | +0.37% | fail |
| FIRE-SITE | 5 | 256 | -0.17% | 213 | -0.40% | -1.07% to +0.25% | 0.314 | 1.00 | 0.66 | -0.03 | 0.01 | -0.50% | fail |
| FIRE-SITE | 20 | 256 | +0.89% | 213 | +0.19% | -1.38% to +1.50% | 0.811 | 1.00 | 0.93 | -0.06 | 0.01 | -0.68% | fail |
| UNION | 5 | 618 | +0.06% | 689 | -0.19% | -0.52% to +0.13% | 0.241 | 1.00 | 0.64 | -0.42 | 0.00 | -0.12% | fail |
| UNION | 20 | 555 | -0.16% | 500 | -0.44% | -1.29% to +0.39% | 0.295 | 1.00 | 0.66 | -0.44 | 0.00 | -0.30% | fail |

## What the NVIDIA models did

- 12 models proposed 1,293 event ideas from 14 angles, which group into 725 event types.
- Three models named company sites. 803 plants were kept where at least two agreed.
- Three models matched firm names in government records to tickers. They never saw prices.

## Checks

- Nine events were traced by hand to the raw record and price. Three of them were recomputed in full, including beta.
- Name matches: 16 of 16 sampled recall matches and 19 of 20 sampled union and software matches were right.
- DOJ: the first matching was poor (5 of 14). After the second pass 49 of 50 sampled titles were sorted correctly.
  22 of its 195 model calls failed, so a few real cases may be missing. First-run holdout means were -0.26% (5 sessions)
  and -0.05% (20 sessions).

## Limits

- Today's S&P 500 only, with today's headquarters and plants. Small companies, where one site matters more, are not tested.
- 43% of storms with $10 million or more of damage have no coordinates, including most hurricanes and winter storms.
- Storm damage and wildfire size were known later than the date used, which would flatter those tests. They still failed.
- Wikipedia views may be undercounted where the article link is a redirect.
- Short results leave out borrow fees.
- Not tested: hurricanes as such, floods apart from storms, drought, volcanic ash, ships, nuclear, pipelines, aviation.

Raw data, events and trades: `C:\Trading\research\alt\`.
