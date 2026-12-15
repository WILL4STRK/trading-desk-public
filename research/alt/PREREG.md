# Alternative-data signals: rules fixed before any return was computed

Written 2026-12-15. Research only. Nothing here places an order or changes the desk.
No parameter is tuned. Development and holdout periods both run once with the same rules.
Any later change to a rule is listed under "Deviations" with its reason.

## Shared rules (event studies)

- Prices: Yahoo daily bars, split and dividend adjusted. Entry at an open, exit at a close.
- Entry: the first regular open strictly after the information was public.
- Exit: close of the 20th and the 60th session, counting the entry session as 1.
- Excess return: position return minus SPY over the same open and close. IWM is reported as a second benchmark.
- Filters at the last close before entry: unadjusted price >= $5, median 20-session dollar volume >= $1 million.
- Cost: 0.25% a side on the stock. Also shown at 0x and 2x.
- One open event per company, test and horizon. A new event inside the holding window is skipped.
- Confidence: 95% bootstrap interval, resampling whole calendar quarters of entry, 10,000 draws, seed 20261215.
  Two-sided p from the same bootstrap, centred on zero.
- Primary tests: I-20, I-60, K-bad-20, K-bad-60, K-earn-20, K-earn-60 and W. Holm over those that run.
- A test passes only if the holdout mean excess after 1x cost has the predicted sign, its Holm p is under 0.05,
  and the development mean has the same sign.
- Coverage: count every event and why it was dropped. If more than 20% of events have no price, the test is VOID:
  numbers are still shown, marked as biased by missing delisted companies.

## I: insider cluster buying (Form 4)

- Source: SEC Insider Transactions Data Sets, 2006 onward.
- Open-market purchases only: code P, acquired, non-derivative common stock, price > 0, original Form 4 only.
- Signal: the filing that makes at least 3 different reporting owners with purchases filed in the last 30 calendar days.
- The data has a filing date with no time, so entry is the first open after that date. Direction: long.
- Development: entries to 2018-12-31. Holdout: 2019-01-01 onward.

## K: 8-K events

- Universe: 1,500 companies drawn with seed 20261215 from all filers in the SEC XBRL frame Assets CY2015Q4I.
  That list is from the time, so companies that later died are in it and are counted.
- Events: original 8-Ks accepted from 2016-01-01. Public time is `acceptanceDateTime` (UTC).
- K-bad: items 3.01 (listing notice), 4.02 (accounts not reliable) or 2.06 (impairment). Direction: short.
  Borrow fees are not modelled, so a short result is optimistic.
- K-earn: item 2.02. Reaction is the return from the last close before acceptance to the first regular close after it,
  minus SPY. Entry is the next open after that close. Long if the reaction is >= +5%, short if <= -5%, else no trade.
- Development: entries to 2021-12-31. Holdout: 2022-01-01 onward.

## W: weather and soybeans

- Source: NASA POWER daily, 1981 onward: PRECTOTCORR, T2M_MAX, GWETROOT.
- Points, equal weight. US: central IA, IL, MN, IN, NE, OH, SD, MO. Brazil: MT, PR, RS, GO, MS.
- Windows: US decisions in July and August, Brazil in December to February.
- Each Friday close, use weather only up to 7 days earlier. Over the trailing 30 days take each variable's z-score
  against the same calendar window in earlier years only (at least 15 years).
- Stress = mean of z(T2M_MAX), -z(PRECTOTCORR), -z(GWETROOT), averaged over the points.
- Trade: stress > +0.5 long, stress < -0.5 short, else flat. Enter the next session's open, exit the close of the
  5th session. Cost 0.10% a side. Absolute return, no benchmark.
- Primary instrument: SOYB (from 2011-09). Secondary, not a primary test: ZS=F from 2000, whose roll jumps distort it.
- Development: entries to 2019-06-30. Holdout after. Bootstrap resamples whole seasons (country and crop year).
- Known limit: POWER values are today's revised values, not the ones seen at the time.

## C: collectors (no test possible yet)

Jobs, app ranks, weather forecasts and aircraft counts have no free point-in-time history here. They are saved raw
from the first run. No result may be claimed until a separate rule file is written and enough history exists.

## Deviations

1. W, 2026-12-15, made after the first returns were seen. "Averaged over the points" did not say which points. The first
   run averaged all 13 for every decision, so Brazilian winter weather drove US summer trades. The corrected run uses
   only the deciding country's points. Both runs are reported. Because the first result was already known, the
   corrected run is weaker evidence than an untouched test, whatever it shows.
2. I, 2026-12-15, made before any insider return was computed. Filers that sign one Form 4 together, or share an owner
   across filings, count as one buyer. Otherwise one fund filing under three names would count as a cluster.
