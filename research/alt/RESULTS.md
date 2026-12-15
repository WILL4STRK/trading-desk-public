# Alternative-data signals: results

Run 2026-12-15 with the rules in PREREG.md. Research only; the desk is unchanged.

## Summary

1. **Nothing here is worth trading.** No finished test passed.
2. **Weather and soybeans: fail.** The holdout average is +0.08% a trade after cost, p = 0.78. Before cost it matches
   holding SOYB in the same weeks.
3. **8-K events: void.** Too many companies have no price on Yahoo (59% of K-bad events, 31% of K-earn events; the limit
   is 20%). The numbers below cover survivors only.
4. **Insider buying: not run.** The code is tested on made-up data only. The SEC download needs a contact name and email.
5. **Collectors: working.** 38 sources saved on 2026-12-15. No signal can be tested until history builds up.

## Numbers, after 1x cost

Average excess return per trade against SPY for K, plain return for W. Raw p values, before the Holm correction.
Holm is not applied, because it can only raise them and no test is close to passing.

| test | period | trades | mean | 95% interval | p |
| --- | --- | --- | --- | --- | --- |
| W SOYB, 5 sessions | development | 60 | +0.13% | -0.39% to +0.64% | 0.61 |
| W SOYB, 5 sessions | holdout | 118 | +0.08% | -0.44% to +0.61% | 0.78 |
| K-bad-20 (void) | development | 94 | -0.71% | -2.95% to +1.50% | 0.51 |
| K-bad-20 (void) | holdout | 74 | -0.06% | -2.34% to +2.42% | 0.96 |
| K-bad-60 (void) | development | 91 | +0.11% | -5.11% to +5.35% | 0.97 |
| K-bad-60 (void) | holdout | 67 | +4.37% | -4.98% to +12.04% | 0.31 |
| K-earn-20 (void) | development | 2,715 | -0.48% | -1.06% to +0.05% | 0.09 |
| K-earn-20 (void) | holdout | 2,894 | -0.52% | -0.96% to -0.08% | 0.02 |
| K-earn-60 (void) | development | 2,417 | -0.29% | -1.43% to +0.83% | 0.61 |
| K-earn-60 (void) | holdout | 2,408 | -0.78% | -1.44% to -0.08% | 0.03 |

## Reading them

- **K-earn:** the holdout losses are mostly the 0.50% round-trip cost. Before cost the 20-session average is -0.02% and
  the 60-session average is -0.28%, and both intervals include zero. Trading the opposite way would not pay either.
- **K-bad-60:** +4.37% comes from 67 trades and its interval runs from -5% to +12%. Borrow fees are not included.
- **W:** the first run mixed both countries' weather (PREREG.md, Deviation 1). Its holdout average was +0.23%, p = 0.41.

## Limits

- Most missing 8-K companies have no current ticker, so the failures are the ones left out. Fixing this needs a price
  source with delisted stocks. The free ones used here do not have them.
- A company's current ticker is used for its old filings. Renamed companies can map to the wrong price history.
- Early-close days are treated as closing at 16:00.
- NASA POWER weather is today's revised data, not what was visible at the time.
- FRED values are the latest revisions as of each snapshot.

Raw data, trade lists and full JSON: `C:\Trading\research\alt\`.
