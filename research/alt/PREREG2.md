# Real-world events against stock prices: rules fixed before any return was computed

Written 2026-12-15. Research only. No parameter is tuned. Both periods run once with the same rules.

## How language models are used

NVIDIA-hosted models do three jobs: propose event types, name a company's main sites, and match a firm name in a
government record to a ticker. They never see a price and are never asked whether an event was good or bad for a
stock, because they were trained after most of these events and would already know the answer. A site or a match is
kept only when at least two of three models agree.

## Stocks and prices

- Universe: today's S&P 500 (Wikipedia list, 2026-12-15), common.bars prices. These are companies that did well enough
  to be in the index today, so every stock has an upward bias. The baseline below removes the average of that bias.
- Event period: 2012-01-01 onward, or from where the source starts. Development: entries to 2020-12-31. Holdout: after.

## Formulas (quant.py)

- Beta: market model against SPY on the 250 sessions ending 21 sessions before entry, at least 120 needed.
- Abnormal return: stock return - beta x SPY return, over the same open and close.
- Baseline: the same stock's mean abnormal return over every possible entry day in the same calendar year and horizon.
- Trade result: direction x (abnormal return - baseline) - cost. Cost 0.05% a side. Also shown at 0x and 2x, and
  without the baseline.
- Entry: the first open after the calendar date on which the event was public. Exit: close of the 5th and 20th session.
- Reaction, descriptive and not tradable: close before the event day to the close of the session after it.
- One open event per stock, test and horizon.
- Confidence: 95% bootstrap interval and two-sided p, resampling whole calendar quarters, 10,000 draws.
- Sharpe: annualised, daily equal-weight portfolio of open trades, zero on days without one. Deflated Sharpe uses the
  number of primary tests in this file.
- Multiple tests: Holm and Benjamini-Hochberg over all primary tests, 5 and 20 sessions, holdout period.

A signal passes only if the holdout mean after 1x cost is positive, its Holm p is under 0.05, and the development mean
is positive too. Fewer than 30 holdout trades or 5 quarters: "too few", never a pass.

## Primary tests

Direction is fixed here. "Site" means headquarters plus the production sites that the models agreed on.

| id | event | public date | direction |
| --- | --- | --- | --- |
| SNOW-HQ | 6 inches (152 mm) or more of snow in a day at the station nearest headquarters, within 50 km | that day | short |
| SNOW-SITE | the same at any production site | that day | short |
| COLD-SITE | daily low at or below -20 C at headquarters or a site | that day | short |
| HEAT-SITE | daily high at or above 38 C at headquarters or a site, third day in a row | that day | short |
| STORM-SITE | NOAA storm event with $10 million or more of property damage within 50 km | event end date | short |
| QUAKE-SITE | USGS magnitude 5.5 or more within 150 km | that day | short |
| FEMA-SITE | FEMA major disaster declaration for the site's county | declaration date | short |
| FDA | FDA Class I recall by the company or its subsidiary | report date | short |
| NHTSA | vehicle recall of 100,000 units or more | report received date | short |
| CPSC | consumer product recall | recall date | short |
| DOJ | Justice Department press release whose title names the company | release date | short |
| WIKI | English Wikipedia views at 5 or more times the median of the previous 60 days | that day | long |
| NEWS-STRIKE | GDELT coverage spike: company with strike or walkout | that day | short |
| NEWS-PLANT | GDELT coverage spike: company with plant fire, explosion or shutdown | that day | short |
| NEWS-CYBER | GDELT coverage spike: company with cyberattack, data breach or outage | that day | short |

- For weather, an event starts a new 30-day quiet period per stock and test, so one cold spell is one event.
- A GDELT spike is a day whose article count is at least 10 and at least 5 times the median of the previous 60 days.
- WIKI follows published attention studies, which find a short rise and later reversal. 20 sessions is also run long.

## Round 2 primary tests

Added 2026-12-15 from the models' idea list, after the weather and disaster returns were seen and before any return for
these events was computed. Same formulas, periods and pass rule. Holm, Benjamini-Hochberg and the deflated Sharpe count
the tests of both rounds together. 8-K tests use original 8-Ks of the universe's companies. Their public date is the
Eastern calendar date of acceptance, moved back one day when accepted before 09:30, so entry is the next open.

| id | event | public date | direction |
| --- | --- | --- | --- |
| 8K-EXEC | 8-K item 5.02, officer or director change, without item 2.02 | acceptance | short |
| 8K-LAYOFF | 8-K item 2.05, exit or layoff costs | acceptance | short |
| 8K-IMPAIR | 8-K item 2.06, impairment | acceptance | short |
| 8K-CYBER | 8-K item 1.05, material cyber incident (from 2023-12) | acceptance | short |
| KEV | CISA adds an actively exploited flaw in the company's product (from 2021-11) | date added | short |
| RAIL | FRA rail accident with $1 million or more of reported damage, CSX, NSC or UNP | accident day | short |
| FIRE-SITE | wildfire of 10,000 acres or more within 50 km of a site | 3 days after discovery | short |
| UNION | NLRB union election at the company | election tally date | short |

8K-CYBER and KEV have no development period, so they cannot pass. They are reported for information.

## Known limits

- Headquarters and sites are today's, not those at the time.
- Government records can be corrected later. The date fields used are the published ones.
- A recall or a prosecution is often known from company news before the official date.

## Deviations

1. 2026-12-15, after the weather and disaster returns were seen and before any recall, court, attention or news return.
   Snow shorts lost money in both periods, but a calendar-year baseline cannot tell snow from winter. Every test now
   also shows a same-day control: the trade minus the mean of all S&P 500 stocks entered on the same day. It is
   descriptive. It does not change which tests pass.
2. DOJ, 2026-12-15, after its first returns were seen. A hand check found only 5 of 14 matched titles right: most of the
   rest had the company as the victim. The same three models were asked again whether the company itself is the accused.
   The corrected run counts; the first run is reported beside it.
3. NEWS-STRIKE, NEWS-PLANT and NEWS-CYBER, 2026-12-15. GDELT refused 413 of 420 queries. These tests were not run and are
   left out of the report and of the multiple-test count.
