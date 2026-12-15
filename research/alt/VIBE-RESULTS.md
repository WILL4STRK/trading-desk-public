# Vibe-Trading alpha library on S&P 500 stocks: no edge found

2026-12-15. Rules: PREREG3.md, including deviation 1. Code: zoo_test.py. Software: HKUDS/Vibe-Trading, commit 6f5078f, run in
Docker without network, keys or broker. The library has 478 alphas. 416 ran; 62 need data we do not have or gave no output.

The 20 best alphas of 2012 to 2020, mixed, judged from 2021-01-04 to 2026-12-14, long the top fifth and short the bottom fifth:

| run | alphas | return a year after cost | Sharpe | p |
| --- | --- | --- | --- | --- |
| A, first run, has two faults | 416 | 10.1% | 0.95 | 0.002 |
| B, alphas that depend on the price level removed | 262 | 7.1% | 0.56 | 0.049 |
| **C, and stocks only from the day they joined the index (decides)** | 262 | 4.3% | 0.35 | **0.22** |

- Run C fails. After removing its market exposure (beta 0.40) its mean is slightly below zero (p 0.71).
- Long only, after cost: 16.7% a year against 14.0% for the average stock of the same universe. The gap is not significant
  (p 0.12), and the Sharpe is lower (0.86 against 0.88).
- No single alpha passes after correction for the number of alphas tried.
- Random signals through the same steps earn nothing before cost, so the steps themselves add no bias.
- Vibe-Trading's own rule calls none of the 416 alphas alive on these stocks, in either period.

## The two faults of run A

1. Yahoo divides old prices by every later split. Alphas that compare price levels between stocks then buy the stocks that
   will split later, after rising. 154 alphas depend on the price level, 7 of run A's 20 among them.
2. Stocks counted before they were in the index. 92 of them were added after 2021-01-01.

## Limits

- Companies that left the index are missing and borrow fees are left out. Both make every run look better than it was.
- Runs B and C were made after the result of run A was seen, on the same years.
- This tests the library on large US stocks with a five-day holding period. It says nothing about other markets.
