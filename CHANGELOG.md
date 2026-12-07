# Changelog

## Unreleased

- The watchlist agent and breaking news use NVIDIA-hosted models instead of Claude: four at once, majority vote, at least
  two answers. The key is read from `C:\Trading\secrets\nvidia.key`. The review keeps Claude's past days apart.

- 23-hour trading day (Nasdaq and NYSE Arca, from 2026-12-06): breaking news now runs day and night, weekends too. Its calls outside regular hours carry to the next regular session and survive the 9:00 AM
  watchlist research. Night phone alerts are silent. The clock line names the session. Entries, fills and the flat-by
  time are unchanged.

- G1 step 1 run 0 is void (docs/MEME.md 27.2): three of four fills were into pools holding $8 to $39. `step1.py` now
  ignores bonding-curve pairs (DexScreener `pumpfun`, GeckoTerminal `pump-fun`), treats an entry read under $1,000
  liquidity as no price (the leg keeps waiting inside its 120 s window), and logs `dex` and `pair` on every fill and
  close. Exits unchanged. Nothing is started or registered; run 1 needs a fresh pin and a fresh folder.

- G1 step 1 code (docs/MEME.md section 27), paper only, **not started and not registered**: `research/g1/step1.py` enters
  a paper buy on a pump.fun graduation read by `grads.py` (unchanged), with a random-entry control, DexScreener then
  GeckoTerminal prices, the outage rule and voiding, and the dev looks and holdout. Logs and state only in
  `C:\Trading\research\g1s1\`. `research/g1/run_g1s1.ps1` and `register_g1s1.ps1` (task "G1 step 1") are written, not run.

- Telegram, strong only (`TG_STRONG_ONLY = True` in research/copy/fastpath.py): Telegram gets only buys and
  [COPY NOW] whose final tier is STRONG (a rug-filter downgrade is not sent) and the sells of buys it sent.
  calls.jsonl, ntfy, digests and paper files unchanged. False = as before.
- Desk tab, TradingView style: today's tickers on the left (find box: Enter charts any
  ticker), a candle chart in the middle (1m, 5m, 1D; session VWAP, EMA 9 and 20, volume;
  pre-market, prior-day and opening-range levels plus the slip's entry, stop and target),
  the account and limits on the right. `GET /api/chart` serves the data. Movers that swing
  5% a day or more are tagged Risky. New look: OKLCH colours, Geist and Schibsted Grotesk.
- Paper buy: a button under the chart buys any ticker in the paper record at the last
  finished candle's close, with a 2% stop and 4% target, sized to your limits. Paper mode
  only; no order is sent anywhere. Record the exit as usual.
- The watchlist agent finds `claude` in ~/.local/bin and other usual places when the desk
  starts without your shell's PATH.
- Breaking news watch: during market hours Claude rates fresh heavy headlines and the desk
  acts on high-impact ones (add to today's watchlist, close auto paper's trade, or drop the
  stock), with a phone alert and the article. Settings > Breaking news.
- Formula against Claude: both morning lists are kept with their rules and replayed long
  and short after the close (shadow only); the review compares them per name-day. The odds
  check adds a Brier score and odds bands, labelled too few under 30 decided replays.
- Claude watchlist agent picks the day's movers from screener candidates with reasons;
  supports dry runs, `--apply`, and a 9:00 AM Settings toggle, with formula fallback.
- Phone alerts through ntfy: each new Ready slip, with its headlines, is
  pushed to an ntfy topic set in Settings (off by default, never in the demo),
  plus a **Send test alert** button.
- Daily watchlist research at 9:00 AM New York: the scan list becomes your core
  tickers plus the day's most volatile movers from Yahoo's free screeners
  (Settings > Daily watchlist research). Shown under Today's movers.
- Trades per day: 0 means no cap, and 0 is the new default.
- Graph tab: running made-or-lost lines for the bot (auto paper), you and the
  total, every paper account side by side, and results by day.
- Extra paper accounts: `python3 -m desk --account NAME --tickers "..."` runs a
  separate practice desk with its own cash, journal and tickers on its own port.

## 1.1.0 (2026-11-18)

- **Short side, off by default.** Opening-range breakdowns, the long rule
  mirrored: long, short or nothing per stock. Shorts are practice only unless
  your account can really short (margin, $2,000 or more, and the approval
  switch on). Auto paper can practise shorts in paper mode. Every scan logs
  the decision per stock and why. Both chart studies can draw the short
  levels. See docs/SHORTING.md.
- **Risk stops over more than a day**: weekly loss limit, drop from the best
  point, losers in a row, with a Reset stops button. They stop new entries
  only. Ideas from CloddsBot, see docs/CLODDSBOT.md.
- **Richer review**: odds by edge band, why signals were held back, stop trips
  and resets, profit factor, best and worst trade, worst day, scan decisions,
  results by side.
- **Auto paper "Take weak signals too" switch**, off by default.
- **Paper mode learning profile** (paper only, live unchanged): no
  trades-a-day cap, sales settle at once, bolder risk limits and 4x buying
  power, so the practice record shows more. Rule stamps record the paper
  rules in force.
- **Replay retry**: after-close replays that got no candles are retried with a
  longer history.
- Still broker-neutral: the desk never places a real order.

## 1.0.0 (2026-11-11)

First public release: the opening-range-breakout signal desk on the 11
day-trader-skill tools, paper and live journals, auto paper trading in a
pretend practice account, the review report and after-the-close replays, the
dashboard, the thinkorswim and TradingView studies, watchlist export and the
Mac screenshot reader. Broker-neutral: it never places a real order.
