# M1 stock ranker: no edge found

2026-12-15. Rules: PREREG4.md, no deviations. Code: ml.py. Judged once, 2021-01 to 2026-12, 309 weeks, about 500 stocks.

| M1 top fifth minus the average member | a week | a year | Sharpe | p |
| --- | --- | --- | --- | --- |
| before cost | +0.100% | +5.2% | 0.68 | 0.058 |
| **after cost (decides)** | **+0.043%** | **+2.2%** | **0.29** | **0.42** |
| after twice the cost | -0.015% | -0.8% | -0.10 | 0.78 |

- The primary test fails. Development (2012 to 2020) after cost: +1.0% a year, p 0.65.
- After removing market exposure (beta 1.19) the mean is slightly below zero.
- None of the four secondary tests passes: ridge alone, trees alone, long minus short, without event features.
- Our event data did not clearly help: +0.043% a week with it, +0.022% without. Neither differs from zero.
- M1 does not clearly beat plain momentum (p 0.87) or five-day reversal (p 0.48).
- Deflated Sharpe 0.45 with 463 trials, where 0.95 would be convincing.
- Controls work: shuffled targets earn nothing before cost (p 0.75), and a planted signal is found (p 0.0001).

## Checks

All open-to-open returns used in judging were recomputed from the raw prices and match. The mean before cost was recomputed
from the saved scores: 0.101% a week, the small rest comes from tied scores.

## Limits

Companies that left the index are missing, which flatters the result. Event data starts in 2012 or later. The judging years
had been used by earlier studies. By the rules, M1 is not changed and judged again on these years.
