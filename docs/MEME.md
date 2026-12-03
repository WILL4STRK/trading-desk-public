# Model 4: memecoins (paper only)

Written 2026-11-20, **before any test below was run**. It moves the memebot handoff (cloud session, 2026-11-20)
onto the desk. The old memebot's code and its 3 hours of snapshots did not survive (the cloud container was
reclaimed and nothing was pushed), so this is a rebuild from the handoff's description, with the same process the
stocks models use: rules written down first, a sealed held-out test, its own practice account, a tab, a review
section, and no real orders ever.

Nothing here is advice. Paper only. The desk has no wallet, no keys and no code path to a real swap.

## 0. What is already known (from the handoff)

- 7 of 7 live paper trades lost ($100 to about $94.7).
- On 46,367 recorded snapshots the mean forward 15-minute return was **-1.08 % before costs**, and every feature
  bucket was negative. Hype was *inversely* predictive: hype score >= 7 gave -14.5 %, a 1-hour gain over 100 %
  gave -65.4 %, pairs under 1 hour old gave -73.3 %. Only pairs 24 to 168 hours old came close to flat (+0.28 %).
- Published work (the handoff's Codex review: MELT v2, Early-Buyer Groups, the Kamat bot, the meme_traderv1 and
  MOAI postmortems) shows no validated positive-return entry rule for this population after about 1.5 % cost.
  Real round-trip cost was measured at about 4 % (meme_traderv1, 0.25 SOL across 40 pools).
- One correction to the request: memecoins are far *more* volatile than stocks, not less. A 15 % move in an hour
  is ordinary for them.

So the goal is honest measurement: a risk screen that keeps the account out of rugs and honeypots, a forward
record of every candidate, and a model that trades only what a held-out test supports. "No edge" is an allowed
answer and, on the evidence so far, the likely one.

## 1. Data

| source | what | limit | key |
|---|---|---|---|
| DexScreener `api.dexscreener.com` | discovery feeds (boosts latest/top, profiles latest/updates, community takeovers, ads, trending metas) and `/tokens/v1/{chain}/{addrs}` snapshots | 60/min feeds, 300/min tokens | none |
| GeckoTerminal `api.geckoterminal.com/api/v2` | 5-minute OHLCV per pool, back at least 60 days (checked 2026-11-20) | 30/min | none |
| RugCheck `api.rugcheck.xyz/v1/tokens/{mint}/report/summary` | Solana: `score_normalised` (0 safe to 100 risky), `risks[]` with `level` (`warn`/`danger`), `lpLockedPct` | about 1/s | none |
| GoPlus `api.gopluslabs.io/api/v1/token_security/{chain_id}` | BSC 56, Base 8453, Ethereum 1: honeypot, taxes, sell limits, open source, owner and holder shares | 30/min | none |

Chains: solana, base, bsc, ethereum.

**Survivorship.** GeckoTerminal's new-pool list reaches back only minutes (10 pages), so a historical universe can
only be built from tokens that are listed *today*. Tokens that rugged and vanished are under-represented. A
backtest on that universe is biased upward, so it **can rule a policy out but cannot confirm one**. The honest
universe is the forward discovery log (section 4), which records every token at first sighting.

## 2. Costs (fixed)

- **3.5 % round trip** by default (`meme_cost_pct`), charged half on the buy price and half on the sell price:
  buy fill = price x (1 + 0.0175), sell fill = price x (1 - 0.0175). Break-even therefore needs a gross gain of
  about +3.56 %. The forward account adds price impact on each side: trade size / (pool liquidity / 2).
- A stop fills at the stop, or at the bar's open if the bar opened below it (a gap). If a bar touches both the
  stop and the target, the **stop is assumed first**.
- A pool whose liquidity has fallen under $1,000, or which has no price at all when the trade must close, is a
  **total loss** (-100 %). Missing data is never dropped from the sample.

## 3. The policies (fixed before any test)

Features at a decision time t, from 5-minute candles in the backtest and from the DexScreener snapshot forward:
`age` (since the pool was created), `r5` (last 5 minutes), `r1h`, `r6h`, `r24h` (price change, %),
`v1h` (USD volume in the last hour), `vacc` = (5-minute volume x 12) / v1h, `rvol` = v1h / (v24h / 24).

| # | name | buys when | why it is here |
|---|---|---|---|
| P0 | `all` | v1h >= $20k (any token) | the drift: what buying at random costs |
| P1 | `hype` | age >= 30 min, 0.5 % <= r5 <= 25 %, 0 % <= r1h <= 150 %, vacc >= 1.1, v1h >= $20k (forward also: 5-min buys / (buys + sells) >= 0.55 with >= 20 trades) | the old memebot rule; expected to lose |
| P2 | `breakout` | the stocks desk's rule moved over: rvol >= 1.5 (in play), price above the high of the 6 hours before the last hour, r1h <= 100 %, age >= 6 h, v1h >= $20k | Q asked for the stocks strategy; tested, not assumed |
| P3 | `calm_aged` | 24 h <= age <= 7 d, -10 % <= r1h <= +10 %, r6h > -30 %, r24h < +100 %, v1h >= $20k | the only bucket the old data did not condemn; avoids hype on purpose |
| P4 | `dip_aged` | 24 h <= age <= 7 d, r1h <= -10 %, r6h > -50 %, v1h >= $20k | the handoff's "aged dip"; its earlier +10.9 % was one token, so tested fresh |

Forward only: each policy is also logged with the **safety screen** (`+screen`). A screen passes only if every
check has data: Solana: RugCheck `score_normalised` <= 30 and no `danger` risk; EVM chains: GoPlus says not a
honeypot, buy and sell tax <= 10 %, `cannot_sell_all` is not 1, and the contract is open source. Anything missing
is `unknown`, and **unknown is never a pass**.

**Decision points.** One every 15 minutes per token (every third 5-minute bar). After a policy buys a token it
cannot buy that token again until 60 minutes after the exit.

**Exits (primary, the same for every policy).** Stop -15 %, target +30 %, time stop 4 hours, all from the buy
price before costs. Secondary, reported but not used to choose: fixed exits at +15, +60 and +240 minutes.

## 4. The forward record (desk/meme.py)

While the desk runs, every 60 seconds (crypto does not close, so this ignores NYSE hours):

1. Read the discovery feeds (every 5 minutes) and snapshot every tracked token (`/tokens/v1`, 30 per call).
2. On a token's first sighting, write a **discovery** line: time, chain, token, pool, feed tags, snapshot. Queue
   its safety screen.
3. At each decision point, run every policy and write a **shadow** line for each one that buys, screened or not,
   traded or not.
4. Close shadows and paper trades on the bracket from the desk's own 60-second price samples. Anything left open
   while the desk was off is replayed from GeckoTerminal 5-minute candles when it comes back.

How the forward record reads the data (settled while building it, before any forward result existed):

- A pump.fun bonding-curve pool has no liquidity figure on DexScreener. Missing liquidity is **unknown**, not $0, so
  it is never counted as a rug. The record may log such a coin; the paper account does not buy it (no pool size means
  no price impact). Once the coin graduates, its tracked pool moves to the real one.
- A coin whose pool already reports under $1,000 is not logged as a new buy for any rule: it is dead before the buy.

The **paper account** ($100 by default, its own folder `data/accounts/meme/`) trades one policy with the screen:
20 % of equity a position, at most 4 open, at most one position per token. Which policy, and whether it is labelled
"passed" or "did not pass", comes from section 5.

**Learning mode (Q's decision, 2026-11-20, the default).** Q wants the paper account to trade often so it learns, as
with the stocks paper bot. In learning mode it buys when any of P1 to P4 fires on a coin that passed the screen.
This changes only the practice account: every policy's own forward record is kept and scored exactly as above, and
the pass bar is then read on the account's own closed trades. `meme_policy: auto` goes back to the backtest's pick.

### 4.1 Note, 2026-12-01: network outage 06:29 to 11:10 UTC (no rule change; nothing lost is filled in)

On 2026-12-01 this PC's internet link failed from about **06:29 to 11:10 UTC**. Other processes logged name lookups
failing (`getaddrinfo failed`), and at 06:30 and 11:09 UTC a self-signed TLS certificate in place of the real server's.
The desk process stayed up (no restart). Read from `data/accounts/meme/shadows.jsonl` and `r4.jsonl`:

- **Last pass before:** 06:29:03 UTC. **First pass after:** 11:11:09 UTC, 4 h 42 min later.
- In between, 18 passes (06:30:58 to 10:21:02) got some price samples. No shadow opened on any line in the window, and
  36 open shadows closed on their time limit at those passes' own clocks.
- **Replayed from candles after the gap** (whole-minute `exit_ts` inside the gap; the rule in 4 item 4):
  - P0 `all`: **2** (both stops, exits 06:50 and 07:15).
  - P9 `quick`: **1** (stop, exit 06:30).
  - P10 (`yellow` and its controls): **2** (both stops, `yellow` at 06:50 and `yellow_clean` at 07:15).
  - Closed on the time limit at an in-gap pass clock: P0 11, P9 2, P10 11.
- **R4 recorder** (`desk/memer4.py`): **0**. R4 never replays from candles. No R4 or P0r position was open across the
  gap, and R4 logged no event in it. Its first fills after the gap were at 11:12:09. R4's own pre-registration is in
  the Meambot repo and is not edited here.

Signals the desk never saw during the outage are not reconstructed: they stay out of every forward record. The
replays above used the same candles and rules as any other time the desk was away. Nothing in sections 2 to 22
changes.

## 5. The test and the pass bar

Backtest (`research/meme/`): 5-minute GeckoTerminal candles for every token on the discovery feeds when it runs,
about 7 days back. Chronological split: the first 60 % of the window is **dev**, the last 40 % is the **holdout**,
looked at once. Results by distinct token as well as by trade.

The paper account's policy is the best of P1 to P4 on **dev** mean net return per trade (primary exits). It
**passes** only if, on the holdout:

- mean **and** median net return per trade are above 0;
- the mean is still above 0 with its 3 best trades removed;
- at least 100 trades on at least 50 distinct tokens;
- the mean is positive in at least 3 of 4 equal time folds of the whole window;
- and it beats P0 (`all`) on the same holdout.

Because of survivorship (section 1), a backtest pass only earns the policy a forward test. Before any real money
could even be discussed, the **forward** record must meet the same bar on at least 100 distinct-token trades.
If nothing passes, the account still trades the dev-best policy as a labelled forward experiment, the way model 3
runs, and the tab says so.

Changing any number in sections 2, 3 or 5 after a result is seen restarts the count and is logged in
docs/CHANGES.md.

## 6. Additions after the deep research (written 2026-11-20, before any of their data)

Source: [docs/MEME-RESEARCH.md](MEME-RESEARCH.md). Nothing in sections 2 to 5 changes. These are new measured variants
on the forward record only (the backtest cannot see liquidity, boosts, holders or news in the past).

**Two new policies** (forward only; both join learning mode's "any rule"):

| # | name | buys when | why |
|---|---|---|---|
| P5 | `aged_liquid` | 72 h <= age <= 14 d, liquidity >= $50k, liquidity / market cap >= 0.10, v24 >= $50k, -15 % <= r24h <= +25 %, -5 % <= r1h <= +5 %, no active boost | research R4: the least-bad bucket; expected about minus the cost |
| P6 | `news` | the coin's symbol or name matches a word from today's news (the desk's catalyst headlines and Q's "Events to watch" lines) or the coin came from a trending DexScreener narrative; age >= 1 h; v1h >= $20k; -10 % <= r1h <= +50 % | Q asked (news like the GTA 6 launch); the stocks desk uses catalysts. No study supports it for memecoins: a measured hypothesis |

**Evidence filters (vetoes, research R1 to R3)**, recorded on every shadow, never blocking the record:
R1 age under 24 h; R2 an active paid boost, or seen on the boost or ad feeds in the last 24 h; R3 rvol >= 5 with
|r1h| < 5 % (flat volume burst, a wash-trading sign).

**Strict safety check (research S1 to S3)**, recorded beside the plain check: Solana: RugCheck full report, top-10
holders (leaving out pools and known accounts) <= 30 %, creator <= 5 %, the traded pool's LP locked or burned >= 90 %.
EVM: creator + owner share <= 5 %, top-10 holders (leaving out contracts, locked and dead addresses) <= 30 %, no owner
powers (mint, hidden owner, take back ownership, change balances, pause, slippage change, blacklist, cooldown, proxy,
external call) unless ownership is renounced, `honeypot_with_same_creator` 0; Uniswap v3/v4 pools skip the LP part
(GoPlus cannot see NFT locks). Missing data is unknown and fails. S4 (trade flow) is left out: it needs GeckoTerminal
calls the desk cannot spare.

**Cost by chain:** Ethereum gas makes a $20 round trip about 5 to 7 %, so Ethereum is charged 6 % instead of 3.5 %.

**Reading it, the stocks desk's way:** each variant's forward line also shows a 95 % range for its average (bootstrap
that resamples whole coins, so one coin's many trades move together) and a Wilson 95 % range for its win rate. The
pass bar in section 5 is unchanged. With 7 rules x 4 variants, about 1 in 20 will look good by luck at 95 %, so a
variant that clears the bar is only a candidate for its own fresh forward test.

From 2026-11-21 P6's news words come from the daily topic checker (C:\Trading\topics, history.jsonl); P6 results before and after this date are reported separately.

## 7. More practice accounts (Q, 2026-11-20: "run as many models as you need, more than one account")

Besides the main learning account, each of the 7 rules trades its own $100 practice account, only its own buys, on
coins that passed the safety check, with the same size, limits, costs and exits. One more, **careful**, trades any of
the six rules but only coins that pass the strict check and none of the research filters (the research's best guess).
They change nothing in the forward record or the pass bar; they turn each rule's shadow line into a balance Q can read.
Every account being above its start at one moment is shown, but it is not the finish line: with 9 accounts that can
happen by luck. The loop still ends only on the pass bar (section 5) or a clear no-edge result.

## 8. This desk's copy (2026-11-20, before any of its forward data)

Installed on WILL4STRK/trading-desk-public from the model kit. Rules, numbers, exits and costs in sections 2, 3 and 6
are unchanged (`desk/memerules.py` is the kit's file as is). What differs, and why:

- **Time slices in the pass bar.** Section 5 asks for a positive mean in at least 3 of 4 equal time slices. The kit left
  that check for later; here `meme.stats()` reports it for every forward line and `bar()` and `verdict()` require it.
  The tab shows it as "Slices up".
- **One more discovery source** (`meme_search_new`, on by default): every feed pass also asks DexScreener's search for
  3 of 12 rotating words and keeps pools under 24 hours old (tag `search-new`). The feeds alone found about 15 new coins
  an hour in the meambot loop. It widens the universe only: every rule, check and exit is the same.
- **News words come from a setting** (`meme_news_words`), because this desk has no catalyst journal. Trending
  DexScreener narratives still count as news.
- **The tab** is built from this desk's own styles with an inline SVG candle chart (no chart library), and it holds the
  meambot research loop's status at the bottom (the old Memebot tab). There is no Graph tab or money table here, so the
  account is not mirrored into a journal.
- Files are read and written as UTF-8 so coin names in any script work on Windows.

## 9. Rule P7: buy after a launchpad migration (pre-registered 2026-11-21, before any of its data)

Source: test C in [WILL4STRK/meambot `research/meme/OTHER-METHODS.md`](https://github.com/WILL4STRK/meambot/blob/main/research/meme/OTHER-METHODS.md)
(commit 2914c2f). Nothing in sections 2 to 8 changes. P7 is forward only: the backtest cannot see buyers or
migrations in the past. The code lives in `desk/memigrate.py` (pure rules) and `desk/meme.py` (the plumbing).

**The event.** A Solana coin launched on pump.fun (mint ends in `pump`) or LetsBonk (mint ends in `bonk`) whose
tracked DexScreener pool is no longer the launchpad's own curve (`dexId` not `pumpfun` or `launchlab`). The
**anchor** is that pool's `pairCreatedAt`: the migration. One decision per mint, taken by the first run between
**15 and 17 minutes** after the anchor. A coin first seen later, or a run that misses the window, is logged as
attrition and never caught up. *Data-fetch note, 2026-11-21 (no rule change):* when
GeckoTerminal's trade list cannot be fetched (a 429 cool-down shared with other programs on the same internet
address, or no request budget left in the run), the decision is retried on the next run while the window is still
open, instead of being taken on missing data; a graduate still without data at minute 17 is logged as missed with the
reason. Every 429 is logged in `api_errors.jsonl`. Only a coin the desk first saw within an hour of its migration counts as a missed
graduate; coins that graduated earlier than that are outside the study and are not logged (added 2026-11-21, after a
dry run in a scratch folder and before any recorded data).

**Two lines, decided at the same moment:**

| # | name | buys when | why |
|---|---|---|---|
| P7 | `migration` | pool liquidity >= $50k; pool volume in the last hour >= $20k; >= 25 distinct buying wallets since the anchor (the creator left out when RugCheck names one); price now between 90 % and 120 % of the first traded price after the anchor | test C: stabilized flow after graduation |
| P7b | `migration_base` | the same coin, liquidity and volume floors only (no buyer or price test) | test C's control: every graduate that passes the same safety and volume bar at minute 15 |

Both require the **strict** safety check to pass (unknown fails) and no R2 (paid promotion) or R3 (flat volume
burst) veto. R1 (under 24 h old) is waived: every graduate is young by definition.

**Data.** Liquidity, volume and price from the DexScreener snapshot. Buyers and the first traded price from
GeckoTerminal's last-300-trades list for the pool (`kind` = buy, `tx_from_address`). If that list does not reach
back to within 60 s of the anchor, the first price comes from GeckoTerminal's first 1-minute candle at or after the
anchor, and the buyer count is what the list shows (a lower bound). A missing field is a no, with the reason logged.

**Fill (the report's shared contract, stricter than sections 2 and 3).** The buy is taken at the first snapshot
price at least **60 s** after the decision and no later than **150 s** after it (the desk samples about once a
minute); otherwise it is cancelled and logged. Exits are the shared stop -15 %, target +30 % and 4 hours from the
fill price. Cost is the larger of 4 % and the Settings cost, round trip.

**Accounts.** Each line is recorded as shadow trades. P7 also trades its own practice account (desk sizing, $100
start). Neither changes the main or careful accounts.

**Pass bar.** Section 5's bar (with section 8's time slices), plus the report's extras: at least **10 trades in
each of the 4 time slices**, and P7 must beat **P7b** (its own control) as well as buy-everything. The report asks
for 120 days; the desk reads the bar continuously but a pass before 120 days is labelled early.

**Known differences from the report, decided now:** the hour's volume counts the new pool only (curve trades before
the migration are not in DexScreener's pool figure, so this is stricter); exits are not delayed a further 60 s (the
desk's once-a-minute sample already lags); sizing follows the desk, not $100 on $1,000 (the bar is per trade, so
size does not change it); the creator is excluded only when RugCheck names one. Every graduate the desk sees is
written to `migrations.jsonl` with the outcome and the reason, so attrition can be audited.

## 10. Rule P8: moonshot, ride young coins that are taking off (pre-registered 2026-11-21, before any of its data)

P8 and P8b decision lines and shadows record LP and pool-flow diagnostics for a future v2; these fields change nothing in v1.

The user asked for a bot whose goal is the coins that go up very far, very fast. Every rule above sells at +30 %, so
none of them can catch a 5x. P8 is the opposite bet: small positions on young coins that are accelerating, no
target, and a trailing stop that lets a winner run, so a few large winners have to pay for many losers. Section 0
already says hype was inversely predictive on average (coins under an hour old: -73 % in 15 minutes); P8 tests
whether the right tail is fat enough to pay for that. It is written before the missed-winners research (any rule
fitted to those winners would be hindsight) and before any of its own data. Code: `desk/memoon.py` (pure rules)
and `desk/meme.py` (plumbing).

**Decisions.** Every 5 minutes per tracked coin (the other rules use 15).

| # | name | buys when |
|---|---|---|
| P8 | `moonshot` | age 1 h to 48 h; price up 20 % to 150 % in the last hour and up over the last 5 minutes; 5-minute volume x 12 at least 1.5 x the last hour's volume; at least 50 trades in the last 5 minutes with buys >= 55 % of them; hour volume >= $50k; pool liquidity >= $25k |
| P8b | `moonshot_base` | the control: same age band, hour volume and liquidity floors, no momentum test |

Both need the **plain** safety check to pass (honeypot, taxes, RugCheck score; unknown fails). The strict check is
recorded but not required: young coins nearly always fail its holder-concentration part. R3 (flat volume burst,
a wash-trading sign) vetoes; R1 (age) is waived; R2 (paid promotion) is recorded on the shadow but does not veto,
so its effect can be read afterwards.

**Fill.** As section 9: the first price sample at least 60 s after the decision and no later than 150 s, else
cancelled. Cost: the larger of 4 % and the Settings cost, round trip (Ethereum 6 %), plus price impact.

**Exits (no target).** From the fill price:
- stop at -25 %;
- once the peak is +40 % or more, sell if the price falls 25 % below the peak;
- once the peak is +150 % or more, sell if the price falls 30 % below the peak;
- time stop 24 hours; liquidity falling under half of its level at the buy sells at once; a dead pool (under $1,000)
  is a total loss.
- *Correction, 2026-11-21, before any P8 trade had closed:* as first written, crossing +150 % loosened the stop (from
  25 % under a 2.5x peak, 1.875x, to 30 % under it, 1.75x). A trailing stop must never fall as the peak rises, so the
  level is now the higher of the current step and the level the step below reached at its top (from +150 %: the
  higher of 30 % under the peak and 1.875x). Flagged by research/meme/MOONSHOT-V2.md in WILL4STRK/meambot (6fec63d).
Forward samples are about a minute apart and a stop fills at the sampled price (a gap is real). When the desk was off,
5-minute candles are replayed: in each bar the stop level from the peak *before* the bar is checked against the low
first (filling at the bar's open if it opened below it), then the peak is updated from the high.

**Account.** P8 trades its own practice account ($100): **5 %** of the account a position, at most **10** open, one
per coin, 60 minutes before the same coin can be bought again. P8b is shadow-only.

**Pass bar.** Section 5's bar with section 8's time slices and section 9's 10 trades per slice, and P8 must beat P8b
and buy-everything. Because P8 is built for a skewed payoff, its **median is expected to be negative**; that check
stays (a rule that only works through its top three trades fails "still above 0 without the 3 best" anyway), so the
bar is not loosened for it. Report also its largest win, the share of trades above +100 %, and its result without
its best 3 and best 10 trades.

## 11. Main practice drawdown (prototype registration, 2026-11-21, before any of its data)

**Account.** Opt in with `meme_practice_drawdown: true` in the desk settings JSON. The companion starts with
`meme_starting_balance` on its first enabled pass. It uses the main practice account's new paper fills and
corresponding exits as its event tape. At entry it uses the desk's position percentage on its own marked
equity, capped by the main fill's dollar size and its own cash, with the same $1 minimum. Entry and exit charge
the desk's costs and price impact at the companion's own size. The companion uses the liquidity saved on the
main close for exit impact and falls back to entry liquidity when that field is missing or unknown. The main
book's slots, cooldown and execution timing define this prototype's opportunity set.

**Halt.** Realized equity is cash plus the entry cost of positions still open. Start the peak at starting
cash and update it on each matched close in the order the desk books them. At a realized loss of 15 % or more
from that peak, latch the halt before copying any new entries that pass. Already open positions close on
their reference exits. A later recovery or switching the setting off and on preserves the latch. Switching
off stops copying entries while still processing exits. The existing main-account reset or a changed starting
balance starts a new companion record. The review and `/api/meme` report the peak and halt state.

**Control and readout.** Compare with the simultaneous main practice account from a common empty-account start,
with settings frozen over the comparison. Read net ending equity, maximum realized drawdown and the count and
net result of matched and skipped opportunities. This account overlay is evaluated on its own ledger. It consumes
finalized paper events locally. Source inspiration: [ClaudeFi's
README](https://github.com/claudefi/claudefi/blob/e86dea3d3c5777d1145137c935de8e5487bcf0bf/README.md)
(MIT as declared there).

## 12. N1 shadow. Same-mint two-stop lockout (pre-registered 2026-11-22)

**Question.** Does skipping a repeat after two stops improve the net result of the same Careful fills?
FIONA's losses and later target motivated the test. All historical fills are outside the study.
[Meambot N1 and the source tape](https://github.com/WILL4STRK/Meambot/blob/b7e32f2a4cef7578006427e09a2c1f8f3d6b960f/research/models/NEW-IDEAS.md#n1--same-mint-two-stop-lockout)

**Opportunity and control.** Use the named `careful` book's actual new Solana practice fills from P1–P6,
with at least $25k pool liquidity and $20k trailing-hour pool volume at entry. The book supplies its existing
strict screen, vetoes, slots, 60-minute re-entry cooldown, fill clock, size, exits and cost model. Take every
eligible fill in the control. An accepted shadow copies that fill and its closed net P&L, including price
impact at the reference size. A blocked shadow stays in cash at zero P&L and retains the control's eventual
outcome. This is the paired part of N1, conditional on recorded Careful fills. Testing replacement trades or
independent size-aware quotes would require a separately registered study.

**Lock.** Key by chain and exact token mint, across rule and pool changes. Count only accepted shadow fills
that the reference book closes with reason `stop`, including gap fills. If the latest two accepted stops are
less than 24 hours apart by exit timestamp, block new fills until 24 hours after the second exit. An entry at
the expiry is eligible. Only a booked close can affect a decision. Process closes before entries on a pass
and record both exit time and the pass time, so candle catch-up cannot change an earlier decision. Exits
labelled `rug` or `liquidity pulled` do not count toward the two-stop lock. Neither do targets, time exits
or the control outcomes of blocked fills.

**Window and record.** Opt in with `meme_reentry_shadow: true` in Settings JSON. The first enabled pass sets
the start to the next midnight UTC. Enroll for 120 consecutive days in four fixed 30-day UTC slices, then
allow four hours and 150 seconds for final closes. Start with empty lock history. Freeze the desk source,
starting balance, size, slots, cost, chains and discovery setting. The ordinary daily topic feed is part of the
source protocol. Disabling the observer or changing a frozen setting before enrollment ends marks the window
incomplete and stops new enrollment. An observer error is recorded on the study and also marks it incomplete.
Retain unmatched fills as unresolved. Store inputs, lock decisions and
reference outcomes under `reentry_shadow_v1` in the same atomic `model.json` save. The observer makes zero
provider requests. Existing practice books and P0–P8 use their registered paths.

**Readout.** Score once after the window. Assign fills to slices by their entry time and use the observed
close order for realized drawdown. Report accepted and blocked counts, distinct mints, foregone winners,
avoided losses, net P&L for each arm, difference per eligible fill, and realized drawdown from the same starting
balance. Compute the paired 95% UTC-day block-bootstrap interval with mint-cluster sensitivity. Require 100
resolved accepted fills on at least 50 mints, ten accepted fills in each slice, and 30 resolved blocks on at
least 15 mints. A favorable result also needs the paired interval's lower bound above zero and drawdown no
worse than the control. An incomplete window, unresolved outcomes or too few observations is inconclusive.
A less negative result can show loss avoidance. Any entry-edge claim requires the separate N1 arms and their
full controls and pass bar.

## 15. Rule P9: quick, a tight bracket on P0's own entries (pre-registered 2026-11-22, before any of its data)

**Question.** P0 (`all`) entries on coins that passed the plain safety check lose on average with the section 3
exits (-15 % stop, +30 % target, 4 hours). Would the same entries do better with a short, tight bracket? Paper only.
This section is written and pushed before any P9 code or P9 data exists. Sections 2 to 8 are unchanged.

**Entry.** Exactly P0's decision: hour volume >= $20k, one decision point per coin every 15 minutes, on coins whose
plain safety check (`screen` verdict) is `pass`. Unknown is no. Same fill as P0: the snapshot price at the decision.
Same guards as P0: no buy of a coin whose pool already reports under $1,000, none while that coin's P9 shadow is open,
none inside the 60-minute cooldown that follows that coin's last P9 exit. Each entry also logs the pool's `dexId`
(`dex`) so results can be re-priced per venue later.

**Exits (from the buy price, before costs).** Target +10 %, stop -5 %, time limit 30 minutes. A pool whose liquidity
falls under $1,000, a missing price, or a drop of liquidity under half of its level at the buy (practice account) closes
as in section 2. Samples arrive about every 60 seconds, so a stop fills at the **sampled** price, which can be well
under -5 % (gaps are real); a target fills at the target, as a limit order would. When one sample or candle touches
both stop and target the **stop is first**. Order of checks on one sample: dead pool, stop, target, time, liquidity pull.
If the desk was away, an open item is replayed from 5-minute candles as in section 4 (a candle that opens below the
stop fills at its open).

**Cost.** The desk cost, 3.5 % round trip and 6 % on Ethereum (section 2 and 6), half on each side. The practice account
also pays price impact on each side (size / half the pool's liquidity), as P0's account does. The shadow line, like every
shadow line, is net of the round-trip cost only.

**Break-even win rate.** At 3.5 % cost a win nets about +6.2 % and a stop about -8.3 %, so a bracket needs about **57 %**
of trades to win to break even (on Ethereum's 6 % cost, about 75 %). The readout reports P9's win rate (net above 0) with
its 95 % range, and its target-hit rate, next to 57 %.

**Control.** The same rule's entries with P0's exits (-15 % / +30 % / 4 hours) are the existing `all+screen` line. P9
must beat it. Because P9 exits sooner and its cooldown starts at its own exit, its entry times are not identical to the
control's, so the two share the decision rule and the coins but not every entry. To keep the comparison fair, the control
and the buy-everything line (`all`, P0 with no screen) are both restricted to entries on or after the first P9 shadow.
Older P0 history is not used for the comparison.

**Practice account.** Its own $100 account (`quick`), desk sizing: 20 % of equity a position, at most 4 open, one
position per coin, the P0 entries above, the P9 exits and cost. A shadow is recorded for every entry whether or not the
account can take it. The account is a readable balance. The pass bar is read on the shadows.

**Pass bar.** Section 5 plus section 8's time slices, on P9's closed shadows: at least 100 trades on at least 50 distinct
coins; mean and median net return above 0; mean above 0 without its 3 best trades; positive mean in at least 3 of 4 equal
time slices of its own entries; **at least 10 trades in every slice**; and a mean above both the control and
buy-everything lines (entries since the first P9 shadow). The 95 % range of the mean, by whole coins, is reported.
The same rule applies to a pass as to every rule here: it earns a fresh forward test and nothing more.

**Changes.** Changing any number in this section after a result is seen restarts the count and is logged in
docs/CHANGES.md.

### 15.1 Note, 2026-12-01: network outage (no rule change)

During the 2026-12-01 network outage (06:29 to 11:10 UTC; see 4.1), no P9 shadow opened. One P9 shadow was replayed
from candles (a stop), and 2 closed on the time limit at in-gap passes. Signals the desk did not see stay unseen.
Nothing in section 15 changes.

## 16. Rule F1: Chronos zero-shot forecast gate (pre-registered 2026-11-22, before any code, forecast or data)

**Question.** Does a pretrained time-series model (Amazon Chronos, zero-shot, no training on our data) pick a better set of
P0's own entries than P0 itself and than a naive "it kept rising" rule? Paper only. No wallet, key or order path. "No edge" is
an allowed and the likely answer (section 0).

**Model.** `chronos-forecasting` 2.3.2 in `C:\Trading\forecast-venv` (Python 3.13, torch 2.15.0 CPU, transformers 5.24.0, pandas
3.1.1, numpy 2.5.5; pins in `research/forecast/requirements.txt`). Checkpoint: `amazon/chronos-2`. Its Hugging Face commit hash
is written to `research/forecast/MODEL_REVISION` at the first download and never changed; a different checkpoint or revision is
a new rule. Zero-shot only: no fine-tuning, no fitting to dev or holdout, so dev is a smoke test of the code and cannot tune a number.

**Data.** The same 5-minute GeckoTerminal candles and discovery list as the section 5 backtest (`research/meme/`). Desk data
(`discoveries.jsonl`, `model.json`) is read only through a copy placed under `C:\Trading\research\forecast\input\`; the live
desk folder and `C:\Trading\memebot` are never opened by the code. GeckoTerminal: 5 calls a minute or fewer, one process.
Chronos sees only closes dated on or before the decision time.

**Decision points and floor (same as P0 plus a history floor).** One every 15 minutes per token. Eligible when `age` >= 24 h
and `v1h` >= $20k. The 24 h floor guarantees a full context. Same 60-minute re-buy cooldown after an exit as section 3.

**Entry F1.** Context = the last 288 five-minute closes (24 h). Forecast the next 48 steps (4 h). Buy when **both** hold:
the median forecast close at +4 h is at least **+8 %** above the last close, and the 20th-percentile forecast close at +4 h is at
least **-10 %** versus the last close. (+8 % is the 3.56 % break-even plus a 4.4-point margin; -10 % caps the forecast downside
inside the -15 % stop.) Both numbers are fixed here and not tuned.

**Exit and cost.** The section 3 primary exits (stop -15 %, target +30 %, time stop 4 h, all from the buy price before costs,
stop first when a bar touches both) and the section 2 costs (3.5 % round trip, half each side, plus price impact size / half the
pool liquidity per side; a pool under $1,000 or without a price is -100 %). Secondary fixed exits at +15, +60, +240 minutes
are reported only.

**Controls, on the same holdout and the same decision points.**
1. **P0** `all`: every eligible decision point buys (the section 5 control).
2. **C-persist**: buy when the token's own last-4-hour return is at least +8 % and its 1-hour return is >= 0. This is the naive
   forecast "what rose keeps rising" at the same threshold, so a Chronos win must beat plain momentum too.
Report also the share of eligible points F1 selects, and F1's result on the points it rejected.

**Test and pass bar (section 5, unchanged).** Chronological split of the window: first 60 % dev, last 40 % holdout, holdout
looked at once and locked with a lock file as in `research/meme/backtest.py`. F1 **passes** only if, on the holdout:
mean and median net return per trade are above 0; the mean is above 0 with its 3 best trades removed; at least 100 trades on
at least 50 distinct tokens (if the window cannot supply that, the result is reported as inconclusive, never as a pass);
the mean is positive in at least 3 of 4 equal time folds of the whole window; and F1 beats **both** P0 and C-persist on the
same holdout. Results by distinct token as well as by trade.

**Limits stated now.** The sample has the survivorship bias of section 1: a backtest can rule F1 out but cannot confirm it, and a
pass earns only a forward test (a shadow recorder logging F1 beside P0, no new account) that must meet the same bar on at least
100 distinct-token trades. The window is short (about 7 days of 5-minute candles), so one market regime. CPU inference is slow;
if the number of forecasts needed exceeds what finishes in a day, forecast every second decision point (every 30 minutes), a
choice made by calendar and not by results.

**Changes.** Changing any number in this section after a result is seen restarts the count and is logged in docs/CHANGES.md.

### 16.1 Amendment, 2026-11-22 (after review, before any F1 code, forecast or data)

No F1 code, no forecast, no model download and no desk-data copy exists yet; the only files on this branch are this section and `research/forecast/requirements.txt`. This amendment fixes ambiguities only. It changes no threshold, exit, cost, control or pass-bar number of section 16, and it was written without seeing any F1, P0 or C-persist result. It also corrects two Windows paths above that had been saved with control characters (they now read `C:\Trading\forecast-venv` and `C:\Trading\research\forecast\input\`).

1. **Input cutoff.** GeckoTerminal stamps a bar by its open time. A bar is usable at decision time `t` only if its close time (bar timestamp + 300 s) is at or before `t`. Decision times are the same as `research/meme/backtest.py`: `t` is a bar's close time that falls on the 15-minute grid. No bar that closes after `t` reaches Chronos or any feature.
2. **Fill.** An entry fills at the **open of the first bar after the input window** (the bar that opens at `t`), with the section 2 cost (`net_pct`, 3.5 % round trip, half each side). This is the rule `backtest.py` uses (`bars[i + 1]` open), and it applies unchanged to F1, P0 and C-persist.
3. **Gaps and eligibility.** The 288 context closes are placed on a regular 5-minute grid ending at the last usable bar. GeckoTerminal omits bars with no trades, so a missing step takes the previous close (forward fill). A decision point is **ineligible** if more than 20 % of its 288 steps (more than 57) were filled, or if the first step has no earlier close to fill from. The same eligibility applies to all three arms, so P0 and C-persist in this study are "P0 and C-persist on F1-eligible points", not the section 5 P0. The age >= 24 h and `v1h` >= $20k floors still apply.
4. **Liquidity and dead pools.** The backtest uses what `backtest.py` uses for P0: one liquidity figure per token, `liq_usd` of its highest-liquidity pool when `research/meme/data.py` fetched it, and the token's `dead` flag (`liq_usd` under $1,000, a missing figure also counted as dead, as `data.py` stores it). The same flag applies to every arm. The backtest charges no size-dependent price impact (`net_pct` is flat 3.5 %) for any arm. The missing-liquidity-treated-as-alive sensitivity from `backtest.py` is reported, not used to decide. The forward recorder, if one is ever built, adds the section 2 price impact.
5. **One position per token per arm.** No new buy of a token by an arm while that arm's position in it is open; a position still open at the end of the data blocks that arm for the rest of the data, and the section 3 60-minute cooldown after an exit stays. Arms do not block each other.
6. **15 versus 30 minute decision points.** The default is 15 minutes (as for every rule). The choice of 30 is allowed only by a rule that uses no price result: after the model is downloaded and the desk-data copy exists, a timing run on **synthetic series** (50 random walks of 288 steps, batch of one, 48-step horizon, on this PC's CPU) gives the median seconds per forecast `s`. The estimated number of forecasts is `N = (tokens in the input copy that are at least 24 h old) x 7 days x 96`, using only a token count. If `s x N` is 12 hours or less, decide every 15 minutes; otherwise every 30 minutes (the `:00` and `:30` grid points) for all three arms. The numbers `s`, `N` and the choice are committed to `research/forecast/TIMING-NOTE.md` with its date **before** any real price series is forecast.
7. **Order of work.** After sign-off: (a) the first model download, writing `research/forecast/MODEL_REVISION`; (b) the copy of desk data to `C:\Trading\research\forecast\input\`; (c) the timing run and its note; (d) code and tests; (e) the real run. GeckoTerminal stays at 5 calls a minute or fewer, one process. No merge and no deploy.

### 16.2 Amendment, 2026-11-22 (universe correction, before any forecast and before the code change)

No forecast has run: no Chronos call on any real series, no dev run, no holdout run, no result of any arm has been computed (the forecast cache folder does not exist). Only synthetic series were forecast, for the timing note.

**Error found in review.** The candle fetcher (`research/forecast/data.py`, commit `b6af716` and earlier) selected tokens with a rule that is not in section 16 or 16.1: a maximum liquidity over **all** sightings of at least $25,000. That figure includes sightings after any decision point, so it keeps tokens that stayed alive and drops tokens that fell below $25k, a survivorship bias that would lift every arm's absolute mean. The section 5 universe (`research/meme/data.py`) has no such filter. The rule is withdrawn.

**The universe, exactly.** Every token in the copied `discoveries.jsonl` whose **first sighting** has `age_h` >= 24 and which has a pool address, and nothing else: **no liquidity filter** in the selection. Each token's pool is the one on its first sighting. Eligibility of a decision point is still decided by section 16 and 16.1 (age >= 24 h at the point, `v1h` >= $20k from the bars, at most 20 % filled steps), the same for F1, P0 and C-persist. A pool that has died is handled by the 16.1 item 4 dead flag (liquidity under $1,000, missing counts as dead), the same for all arms. For this study the flag is read from the token's **last sighting** in the copy, the nearest equivalent of the fetch-time figure `research/meme/data.py` stores. Like section 5, this uses later information to mark a dead pool, which treats every arm alike and is stated here as a limit.

**Data already fetched.** 32 token candle files were downloaded under the withdrawn rule; they are a subset of the 442-token universe, are kept (a token's candles do not depend on the rule), and nothing was computed from them. The remaining tokens are fetched at 4 GeckoTerminal calls a minute or fewer, one process. The timing note stands: its N already used the 442 tokens of this universe.

Nothing else in section 16 or 16.1 changes. A number changed after a result is seen would restart the count (docs/CHANGES.md).

## 17. D1: downside vetoes on P0's own entries (pre-registered 2026-11-22, before any code and before any outcome was looked at)

**Why.** Both Chronos studies (section 16 and the Meambot F1 holdout) found the model picking coins that had just run up, and those hit the
stop early (on the Meambot F1 holdout, 19 of 32 kept trades stopped within the first hour). D1 tests that directly, without Chronos: would a
simple "do not buy a coin that just ran up, or whose last 5 minutes were mostly selling" rule have avoided downside on P0's own entries?
Paper only. Nothing here changes any running rule.

**What was seen before this section.** Only counts of the copied `shadows.jsonl` (1,456 rows; 714 with policy `all` and screen `pass` on 335
distinct coins over about 2.3 days; none open; 148 of the 714 without an entry liquidity figure; 16 without `buy_ratio_m5`) and its field names.
No return, exit reason, feature value, veto count or outcome of any shadow was looked at.

**Population (the forward window).** Shadows in `data/accounts/meme/shadows.jsonl` with `policy == "all"` and `screen == "pass"` whose entry
time `ts` is **after the author time of the commit that adds this section** (read from git by `d1.py --since`) and before that time plus
**7 days**. Every such shadow is one signal; a coin may give several. The read-out waits until 4 hours and 150 seconds after the window ends so
shadows can close; a signal still open then is unresolved, excluded and counted, and more than 2 % unresolved makes the result inconclusive.
The desk source for P0, the screen and the shadow exits and costs (sections 2 and 3) is frozen for the window: a change logged in
docs/CHANGES.md during it marks the window incomplete (inconclusive). Shadows use the desk's section 3 exits (stop -15 %, target +30 %, 4 h time
stop) and the section 2 cost as recorded in `net_pct`; D1 does not re-price anything.

**Vetoes, each tested on its own (fixed, not tuned).** Fields are those the desk writes: `f.r1h` (percent change over the last hour at entry) and
`f.buy_ratio_m5` (buys / (buys + sells) over 5 minutes at entry).
- **V1 run-up:** skip the signal if `f.r1h` >= **+5**.
- **V2 sell pressure:** skip the signal if `f.buy_ratio_m5` < **0.50**.
- A missing (null or absent) feature means **no veto**.

**Outcomes.**
- (a) **Net return per original signal:** a kept signal contributes its shadow's `net_pct`; a vetoed signal contributes **0**. The mean is over all
  original signals.
- (b) **Severe-loss rate:** a signal is severe when its shadow exited with `why == "stop"` within 60 minutes of `ts` (`exit_ts - ts` <= 3600), or
  `net_pct` <= -15. The rate is severe kept signals over all original signals (a vetoed signal cannot lose).

**Control: a random veto, same skip count in every stratum.** Strata = chain x entry-liquidity tercile x 6-hour UTC entry block
(`floor(ts / 21600)`). Entry liquidity is the shadow's own `f.liq`; the terciles are the 33rd and 67th percentile of `f.liq` over the window's
signals with a liquidity figure; a signal with a missing or zero figure goes to its own "unknown" liquidity stratum. In each stratum the random veto
skips exactly as many signals as the real veto skipped there, chosen at random. **1,000 draws, fixed seed 17.** The random veto's severe-loss rate
and its spread of gains come from the 1,000 draws. For the bootstrap the random veto's expected return is computed exactly (the average over all
possible draws within each stratum is the stratum's mean return times its kept count), which equals the limit of infinite draws.

**Gain.** Per-signal gain of a veto = (mean return per original signal with the real veto) - (the random veto's expected mean return per original
signal). It measures what the veto adds beyond skipping the same number of signals at random in the same strata.

**Pass bar, per veto (V1 and V2 are two separate tests, no correction; a pass is a lead only).** All of:
1. at least **300 signals** on at least **100 distinct coins** (`key`) in the window;
2. the **95 % lower bound** of the per-signal gain is above 0, by a bootstrap that resamples **whole coins** (all signals of a `key` together),
   1,000 resamples, seed 17, percentile interval;
3. the gain is positive in at least **3 of 4** equal slices of the window by entry time;
4. the severe-loss rate with the veto is **below** the random veto's mean severe-loss rate.
If the floor in 1 is not met the veto is **inconclusive**, not failed. **The forward window is read once**: `d1.py forward` writes
`research/downside/out/forward.lock` and refuses a second run; deleting the lock restarts the count and is logged in docs/CHANGES.md.

**Earlier shadows (before this section).** Reported as **description only, labelled exploratory**: per veto, the skip share, the kept mean against the
skipped mean, the gain against random with its 95 % range, and the severe-loss rates. They are never used to change a number here, and they do not count
toward the pass bar (one coin can repeat across days and both windows).

**Limits.** Shadows use the desk's section 3 exits and section 2 cost. The population is P0 entries that passed the safety screen, on the desk's
discovery feeds (section 1 survivorship applies). One regime, one week. A pass earns only a further forward test and a separate pre-registration;
it changes no live rule.

**Changes.** Changing any number in this section after a result is seen restarts the count and is logged in docs/CHANGES.md.

### 17.1 Amendment, 2026-11-23 (before the forward window was read: no D1 forward result has been seen)

**Duplicate closes.** When a desk save of model.json fails after a shadow's close was already appended to shadows.jsonl,
the next run can close the same shadow again, so shadows.jsonl holds two lines for one entry. A duplicate is the same
`key`, `policy` and entry `ts`. Before any scoring, the D1 read keeps only the **first** close of each (the earliest
`exit_ts`, the one the paper logic took) and drops the rest. It reports the number of lines removed. One such case is
known in the window: `solana:8WW5B189mPntQQ85HTPvQNsYxXhQbAhdjXvZ6qaapump`, policy `all`, entry 2026-11-23 21:14:58 UTC,
closed at 21:20:00 (stop, -17.985 %) and again at 21:21:01 (stop, -26.216 %), around a failed save at 21:20:11; the
21:20:00 close is kept. This changes no number in section 17. The desk's save now retries the replace (PR #19).

### 17.2 Note, 2026-11-24 (before the forward window was read)

While building the desk's memecoin play-money accounts (PR #27), a development dry-run on a copy of the desk's files on
2026-11-24 computed interim D1 V1 and V2 virtual balances from shadows already in the forward window. They were not
shared and not acted on. The desk now hides the D1 cards' numbers until `research/downside/out/forward.lock` exists.
No number in section 17 changes, and the forward window is still read once, as section 17 says.

### 17.3 Note, 2026-11-25 (before the forward window was read)

On 2026-11-24 (about 17:40 UTC) an exploratory table for rule P10 (section 21, PR #35) grouped closed P0 `all` shadows
by their coin's latest safety-screen flags and showed each group's count, mean, median and win rate. Its rows included P0
returns from inside the D1 forward window. No D1 veto, V1 or V2 split, stratum, random-veto draw or D1 number was
computed, and nothing was acted on. Nothing in section 17 changes, and the forward window is still read once.
### 17.4 Result, 2026-11-30: both vetoes fail (no change to section 17)

The forward window (2026-11-23 03:21:52 to 2026-11-30 03:21:52 UTC, from the author time of the section 17 commit
`92be491`) was read once, on 2026-11-30 at 14:54 UTC, with `research/downside/d1.py forward` at `27a78c1`. It ran in a
separate checkout (`C:\Trading\research\downside\repo`), on a share-safe copy of the desk's `shadows.jsonl` (9,502 lines,
sha256 `0340c4ae06cbedacd90b612a4532dc7accd545a34591d9d3fb04f26c97031e8a`).
- Lock: `forward.lock`, "forward window read 2026-11-30 14:54 UTC".
- `forward.json` sha256: `86f3e331a5b3629e79b4add1849c1851cc953dbebd55cdecb64600ade7e880e6`.
- Before the read, `docs/CHANGES.md` had no P0, screen or section 2/3 entry inside the window.
- The longest desk restart gap in the window was 63 s (2026-11-26 03:34:38 to 03:35:41 UTC).

17.1's duplicate rule removed **1** close, the one it names. There were **2,438** signals on 1,164 coins in the window,
and **0** unresolved.

| | V1 | V2 |
|---|---|---|
| Skip share | 53.5 % (1,305) | 24.8 % (604) |
| Kept mean vs skipped mean | -8.27 vs -11.45 | -10.56 vs -8.21 |
| Mean with the veto vs a random veto | -3.85 vs -4.24 | -7.94 vs -7.52 |
| **Per-signal gain vs random (95 % whole-coin range)** | **+0.38 [-0.08, +0.76]** | **-0.42 [-0.75, -0.06]** |
| Slice gains, 4 time slices | +0.83, +0.01, +0.57, -0.54 (3 of 4 positive) | -0.39, -0.46, -0.56, -0.03 (0 of 4) |
| Severe rate: veto vs random (no veto) | 20.4 % vs 23.6 % (56.0 %) | 44.9 % vs 42.9 % (56.0 %) |
| Floor: 300 signals, 100 coins | met | met |
| Gain's lower bound above 0 | no | no |
| Positive in 3 of 4 slices | yes | no |
| Severe rate below random | yes | no |
| **Verdict** | **fail** | **fail** |

**Both vetoes fail. V1's gain range [-0.08, +0.76] crosses 0, and V2 does worse than a random veto.** Neither veto is
adopted, and no number or rule in section 17 changes. A new veto would need its own pre-registration and a new forward
window; nothing from this window's numbers may be used to choose its rules or numbers. The desk's D1 cards may show
these numbers now that `forward.lock` exists (17.2).

**Note, 2026-11-30 (after the read; no number in this section changes).** On 2026-11-27 at 22:54:57 UTC, inside the
window, the desk's practice books were refilled. Until PR #49 (deployed 2026-11-30) book positions and open shadows
shared one candle budget after more than 180 s without a look at an item, positions first, so a refill could move a
shadow's candle replay by a pass. The desk keeps no per-pass log, so the gaps between passes cannot be listed. The
replays themselves can: an exit found in candles carries a whole-minute `exit_ts`, while an exit from a live sample
carries the pass's clock. From the refill to the end of the window, **15 of the 841** P0 `all` shadows that opened
after the refill closed through a candle replay (all 15 opened and closed on 2026-11-28). All 15 closed at a fixed
level found in the candles (12 stops at -17.92 %, 3 targets). A replay one pass later sees the same bars and the
same first hit. A replay one pass earlier could have run before the hit bar existed and left the exit to a live
sample. So at most these 15 of the 2,438 scored signals could have been moved, and none provably was. The D1
verdicts (both fail) are not re-read and do not change.

## 18. L1: a continuously learning model on P0's entries (pre-registered 2026-11-23, before any code and before any of its data)

**Why.** Sections 16 and 17 test fixed rules on P0's entries. L1 tests whether a small model that keeps learning from P0's own closed
shadows can pick the better entries. **Paper only.** L1 has no order path: it never signs, swaps or sends anything. It reads the desk's files
and never writes them. It changes no running rule. The D1 freeze (section 17) holds: nothing here changes P0, the safety screen, or the
section 2 cost or section 3 exits.

**What was seen before this section.** The field names that `desk/meme.py` and `memerules.features_from_pair` write; the fact that
`shadows.jsonl` holds closed shadows only (the desk appends a shadow there when it closes) and that open shadows live in `model.json`
(`"shadows"`, rewritten atomically about every 60 s); the chain and dex names in `model.json` `"tracked"`. No return, exit reason or feature value
of any shadow was looked at for this section.

**Start time.** `T18` = the author time of the commit that adds this section's heading to docs/MEME.md (read from git by the learner).

**Population.** Every shadow with `policy == "all"` and `screen == "pass"` whose entry time `ts` is after `T18`. A shadow is identified by
`(key, ts)`. The learner polls the desk's folder `data/accounts/meme/` **read-only** every **30 s**:
- `model.json` `"shadows"`: a population shadow seen there (open) for the first time is **predicted** at once.
- `shadows.jsonl`: only new complete lines are parsed (a byte offset; a line without its final newline waits). Each population line is a close.
- A population shadow whose first sighting is its closed line in `shadows.jsonl` (for example after an outage, or before the learner first
  ran) is **missed**: counted, never predicted, never scored.

**Features (fixed).** From the shadow's `f` at entry: `r5`, `r1h`, `r6h`, `r24h`, `v1h`, `vacc`, `rvol`, `tx_m5`, `buy_ratio_m5`, `liq`,
`age_h` (11 numeric). The dollar fields `v1h`, `liq` and the age `age_h` are transformed to `ln(1 + max(x, 0))`; the others are used as
written. A missing (null, absent or non-finite) value is set to **0** after standardisation, and its own **missing flag** (1/0) is a feature
(11 flags). Standardisation: each numeric feature uses a running mean and variance (Welford) over the training data only: a value enters the
running statistics only when its shadow closes and trains the model; missing values do not enter them. While a feature has fewer than 2 values
its standardised value is 0. One-hot **chain**: `solana`, `ethereum`, `base`, `bsc`, other (5). One-hot **dex**: `pumpswap`, `raydium`,
`uniswap`, `pumpfun`, `pancakeswap`, `meteora`, other, missing (8). Policy `all` shadows carry no `dex`, so dex is the token's
`model.json` `"tracked"[key]["dex"]` read when the shadow is first seen (an entry-time field). Plus a bias term. No other input: a shadow's exit
fields (`exit_at`, `exit_ts`, `exit_px`, `why`, `net_pct`, `peak`, `checked`) never reach a prediction.

**Model (fixed).** Online linear regression, squared loss, plain SGD. Target `y = clip(net_pct, -30, +30)`. Learning rate **0.01**, L2
**1e-4** on the weights (not on the bias). Starting weights and bias are 0. The weights change **only when a population shadow closes** (predicted,
void or missed), one step per close in the order closes are read: first the close's raw features enter the running statistics, then the
standardised vector `x` is built and `w <- w - 0.01 * ((w.x + b - y) * x + 1e-4 * w)`, `b <- b - 0.01 * (w.x + b - y)`. A predicted shadow trains
on the features logged with its prediction; a missed shadow on the `f` in its closed line and the tracked dex at that time (missing if gone).
The model version is the number of steps taken; the weight hash is the first 16 hex of SHA-256 of the canonical JSON of weights, bias and running
statistics.

**Take rule.** Take if the predicted net is **> 0**. **Warm-up:** the first **300** population closes after `T18` only train. A prediction is
**scored** only if, when it is made, at least 300 closes have trained the model, and it is not void. Predictions during warm-up are logged and
never scored.

**Log.** `C:\Trading\research\learner\out\predictions.jsonl`, append-only, one line per prediction: `key`, `entry_ts`, `pred_ts`, `features`
(raw and the vector used), `pred`, `take`, `warmup`, `model_version`, `weight_hash`, `prev` (SHA-256 of the previous line's bytes; 64 zeros for the
first). A prediction is written as soon as the shadow is first seen open. A prediction whose `pred_ts` is at or after that shadow's `exit_ts` is
**void**: counted, trains, never scored. Each close is logged the same way in `out/closes.jsonl` (hash-chained: key, entry ts, exit ts, net_pct,
predicted / void / missed, model version after the step). The weights are snapshotted once per UTC day to `out/weights/YYYY-MM-DD.json`. The
learner's own state is in `C:\Trading\research\learner\state\`, written atomically; it resumes after a restart without duplicate lines.

**Controls.** Both on the same scored signals as L1 (below).
- **P0:** every scored signal (take or not), i.e. what P0 itself did.
- **Random take:** in each 6-hour UTC entry block (`floor(entry_ts / 21600)`), take exactly as many signals as L1 took in that block, chosen at
  random. **1,000 draws, seed 18** give its spread; its expected mean (each block's mean net times L1's take count there, over all takes) is
  computed exactly, as in section 17.

**Formal looks (at most 4).** Only at **150, 300, 600 and 1,200** scored takes. Look `N` uses the first `N` scored takes in prediction order and
every scored signal predicted at or before the `N`-th take (its "signals"), and runs once all of them have closed. It writes
`out/look-N.json` and refuses a second run. The alpha (0.05, one-sided) is split 4 ways: each look uses **0.0125**. Anything read between looks
(a live readout) is descriptive, labelled so, and never a verdict.

**Pass bar at a look (all of):**
1. at least **100 takes** on at least **50 distinct coins** (`key`);
2. mean and median `net_pct` of the takes above 0;
3. mean of the takes above 0 without its best 3 takes;
4. mean of the takes positive in at least **3 of 4** equal slices of the look's entry-time range (a slice with no take is not positive);
5. mean of the takes above P0's mean over the look's signals;
6. gain = (mean of the takes) - (random take's expected mean): the **98.75 % one-sided lower bound** (1.25th percentile, i.e. the 95 % bound at
   alpha/4) of a bootstrap that resamples **whole coins** (all of a `key`'s signals together, takes and non-takes), **10,000** resamples, seed 18,
   is above 0.
L1 passes at the first look that meets all six; it then stops. No pass by the 1,200 look is a fail. A pass is a lead only: it earns a separate
pre-registration and changes no live rule.

**Changes.** Only the weights (and running statistics) change on their own. Any change to the features, learning rate, L2, clip, take rule or
warm-up makes a new study, **L2**: a new section, a new log, and the count starts over.

### 18.1 Amendment, 2026-11-23 (after review, before deploy, before any L1 outcome)

**What was seen before this amendment.** No L1 outcome. The learner has not been deployed and the warm-up (300 closes) has not been reached.
The only run was a trial on copies of the desk's files in a scratch folder; it looked at counts only (opens predicted, closes missed, the hash
chains). No `net_pct`, prediction value, take or weight was looked at. Its output has been deleted, so the real `predictions.jsonl` starts empty.

**Why.** Review found that one shadow with an extreme feature (for example `r24h` = 889) gives a standardised value far from 0; with plain SGD
at learning rate 0.01 a single such step can throw the weights far off. These two changes bound every step. They are made before any data, so
this stays L1 (not L2); `T18` stays the start.

**Changes (they replace the matching text of section 18).**
- Each standardised numeric feature is **capped to [-5, +5]** after standardisation (the missing flags and one-hots are 0/1 already). The cap
  applies to predictions and training alike, and the logged vector is the capped one.
- The SGD step is **normalised**. With `err = y - (w.x + b)` and `n2 = ||x||^2` (the sum of squares of the 35 features, the bias not included):
  `w <- w + 0.01 * (err * x / (1 + n2) - 1e-4 * w)` and `b <- b + 0.01 * err / (1 + n2)`. Learning rate 0.01, L2 1e-4 and the clip to [-30, +30]
  are unchanged.

Everything else in section 18 is unchanged.

### 18.2 Note, 2026-12-01: network outage (no rule change)

During the 2026-12-01 network outage (06:29 to 11:10 UTC; see 4.1), L1 stayed up. The learner watchdog shows:

- At 06:29:32 and at 11:09:32: `predicted` 2,334, `missed` 455, `closes` 2,775. None of the three moved in the window.
- **0** predictions were made and **0** were missed, because no P0 shadow opened in the window.
- For scale, the same hours on 2026-11-30 had 47 predictions.
- Predictions resumed at the first pass after the gap: 2,341 by 11:14:32.

The P0 entries the desk never saw are not predicted, scored or trained on later. The desk recorded 11 P0 closes inside
the window (4.1), but L1's `closes` count did not move until 11:14. This note records that and does not explain it.
Nothing else in section 18 changes.

## 19. C1: copy niche Solana wallets that buy early in runners, and C1-S: side wallets of popular callers (pre-registered 2026-11-23, before any code and before any wallet data)

**Why.** Every rule above decides from price and volume. C1 asks a different question: do a few small Solana wallets that kept buying runners
early, and made money doing it, keep doing it, so that a paper copy that is a few seconds late still makes money? C1-S asks the same of
**side wallets** linked to popular public callers ("KOLs"), and whether a side wallet beats the caller's public main wallet. **Paper only.**
C1 has no order path: no wallet, no signing key, no swap code. It sends phone alerts. Section 0 applies: "no edge" is an allowed and likely
answer, and callers often sell into the people who follow them.

**Isolation.** C1 runs as its own process (`research/copy/follow.py`) with its own scheduled task, from its own pinned clone
`C:\Trading\copy\repo`, never from the live desk folder and never inside `desk/meme.py`. It changes no running rule. The D1 freeze (section 17)
holds: nothing here changes P0, the safety screen, or the section 2 cost or section 3 exits. Desk files are read only through copies under
`C:\Trading\research\copy\input\`, except the desk's `settings.json`, which `follow.py` reads for `meme_ntfy_topic` only (shared-delete
handle, closed at once, at most once an hour).

**Secrets.** The Helius key is read at run time from `C:\Trading\secrets\helius.key`. It is never committed, logged or printed; any URL that
is logged has its `api-key` value replaced by `***`. The caller-name map (C1-S) lives only in `C:\Trading\secrets\kol-map.json` and never
reaches the repo, a log or an alert.

**What was seen before this section.** Field names and line counts of the desk's `discoveries.jsonl` (7,292 lines, 1,572 distinct Solana
coins, first line 2026-11-20 20:24 UTC), `shadows.jsonl` and `model.json`; the desk's `memeterminal.cant_sell` reasons; Helius's public docs
(plans, credits, rate limits). No price path, return, wallet address, swap or caller of any coin was looked at.

**T19.** The author time of the commit that adds this section's heading to docs/MEME.md (read from git by `discover.py`). The **dev window**
is all data stamped before T19. Discovery runs after T19 and must not use anything stamped at or after T19 (block time, candle close time,
desk line `ts`).

### 19.A Discovery (dev window only)

**Data.** Desk: a copy of `discoveries.jsonl` in `C:\Trading\research\copy\input\`, lines with `ts < T19` only. Prices: GeckoTerminal 5-minute
OHLCV, at most 5 calls a minute, one process. Swaps and transfers: Helius `getTransactionsForAddress` (full transactions, ascending, with a
`blockTime` filter `lt T19`); if the free plan refuses it, `getSignaturesForAddress` plus `getTransaction` (1 credit each, at most 8 calls a
second). Coin creator: RugCheck `tokens/{mint}/report` (`creator`), about 1 a second.

**Swap, buy and sell (used everywhere in section 19).** A successful transaction is a swap by wallet `W` of mint `M` when `W` signed it, `W`'s
own balance of `M` changed (sum of `postTokenBalances` minus `preTokenBalances` over token accounts whose `owner` is `W`), and `W`'s SOL plus
wrapped-SOL balance changed the other way. **Buy**: `M` up, SOL down. **Sell**: `M` down, SOL up. Its SOL amount is the change in `W`'s
lamports plus wrapped SOL, fees included. Transfers (no opposite SOL change) and token-for-token swaps without SOL are not swaps.

**Runner coins.** Every coin in the copy with `chain == "solana"` whose **first sighting** `ts0` (its first line) satisfies `ts0 + 24 h <= T19`.
Base price `p0` = that line's `px` (DexScreener `priceUsd` at first sighting). Pool = that line's `pool`. Candles: GeckoTerminal 5-minute OHLCV
(USD) of that pool. A coin is a **runner** if some 5-minute candle with open time `>= ts0` and close time (open + 300 s) `<= ts0 + 24 h` has a
**close** `>= 2.0 x p0` (+100 %). Closes, not highs, so one wick does not make a runner. A coin with no candles in that range is not a runner
(counted). **Run start** `t_run` = the open time of the first candle in that range whose close is `>= 1.25 x p0`.

**Early buyers.** Pool creation `t_c = ts0 - 3600 x features.age_h` from the first-sighting line (DexScreener `pairCreatedAt`). A buy of the
runner's mint (any venue, launchpad curve or pool, found through the mint address) is **early** if its block time is in `[t_c, t_c + 30 min)`
or in `[max(t_c, t_run - 6 h), t_run)`, and before T19. Wallets with at least one early buy are the **early buyers**.

**Exclusions (applied in this order, each counted in the report).**
1. Creator and dev: RugCheck's `creator` for that mint, and the fee payer of the mint's earliest transaction; excluded for every runner.
2. Bots and MEV, from each wallet's dev-window swaps (all mints): more than **20 swaps in any 60 s**; or a **sandwich pattern** (a buy and a
   sell of the same mint in the same slot, around another wallet's swap of that mint in that slot) on 2 or more slots.
3. Heavy traders: more than **50 swaps of any one mint in any one UTC day**.
4. Exchanges and services: **10,000 or more** signatures in the dev window.
5. Not niche: the **top 100** early buyers by total SOL spent on early buys across all runners.

**Score (all of).** Early buys on at least **5 distinct runners**; and **positive realized P&L** over the wallet's own dev-window swaps after its
costs: per mint, average-cost basis in SOL; realized = SOL received from sells minus the basis of the tokens sold; SOL figures include the
wallet's network and priority fees; summed over mints. Unsold tokens count nothing.

**C1 list.** Rank qualifying wallets by distinct runners (desc), then realized P&L in SOL (desc), then address. Freeze the top **30** (fewer if
fewer qualify) into `research/copy/WALLETS-C1.json`: address, tag (`C1-01`...), dev stats (runners, early buys, swaps, swaps a day, realized
SOL, share of closed mints in profit), plus T19, the input file's SHA-256 and the Helius credits used. **If fewer than 10 wallets qualify, C1
does not start**; the report says so, and any retry is a new section with a new dev window. `discover.py` also writes
`research/copy/DISCOVERY-C1.md`: runners, coins without candles, early buyers, each exclusion's count, candidates, qualifiers.

**Random control list.** Early buyers that passed exclusions 1 to 5 but did **not** meet the score are binned into quintiles of swaps a day
(dev window). For each frozen C1 wallet, in rank order, one wallet is drawn from its quintile without replacement (Python
`random.Random(19)`, candidates sorted by address). Frozen in the same file as `random`, with the same dev stats.

**Credit cap.** Discovery stops at **600,000** Helius credits (60 % of a free month). If the cap would be passed, runners are processed in order
of SHA-256(mint) and the rest are dropped and counted; the order does not depend on any result.

### 19.S C1-S: side wallets of popular callers (dev window only)

**Seed list.** Public main wallets of popular Solana callers from public KOL trackers: the top **30** Solana wallets of the kolscan.io
leaderboard (monthly), read once within 48 h after T19; if it cannot be read, another public KOL tracker the user names, read the same way. For
each: the source URL and read date. Committed files carry cluster IDs only (`K01`, `K02`... in leaderboard order); the name-to-cluster map is
only in `C:\Trading\secrets\kol-map.json`. A main wallet that is an exchange (exclusion 4) is dropped.

**Candidates.** For each main wallet `M`: wallets that received SOL from `M` in the dev window; wallets that received SOL from an intermediary
`I` that `M` funded in the dev window; and wallets that bought a mint 10 s to 30 min before `M`'s first buy of that mint (`M`'s dev-window
buys, at most its first 200 mints by time).

**Linking rules.** `W` links to `M` if any holds; every rule that holds is recorded.
- **(a) funded:** `W`'s first incoming SOL transfer came directly from `M`, or from a **fresh** intermediary `I` (`I`'s first transaction at
  most 7 days earlier, and `I` received SOL from `M` before funding `W`), and that transfer was within **7 days before** `W`'s first swap.
- **(b) lead:** `W` bought the same mint **10 s to 30 min before** `M`'s first buy of it, on at least **3 distinct mints**.
- **(c) sweep:** `W` sent SOL or tokens (a transfer, not a swap) to `M` or to `M`'s funder (the source of `M`'s first incoming SOL), unless
  that funder is an exchange (exclusion 4).

**Exclusions:** C1 exclusions 2 to 4 (bots and MEV, heavy traders, exchanges), every main wallet, and any wallet linked to **more than one
cluster**. Each rule's link count is reported before and after exclusions. No score: every linked wallet is followed.

**Frozen list.** `research/copy/WALLETS-C1S.json`: per side wallet, address, tag (`K03-side-1`...), cluster, rules, lead stats (rule (b) count
and median lead), dev stats as in C1; and the main wallets as `main` (`K03-main`) with their dev stats. No names and no URL that carries a name.

### 19.B Copy rules (the same for every arm and control)

**Forward window.** C1 and its random control start at the author time of the commit that adds `WALLETS-C1.json`; C1-S and its main-wallet
control at the commit that adds `WALLETS-C1S.json`. The lists never change during the study; a new list is C2 (a new section, a fresh count).
`follow.py` checks each file's SHA-256 against the one recorded at its freeze commit at every start, and stops on a mismatch.

**Detection.** `follow.py` subscribes to every frozen wallet over Helius standard WebSocket `logsSubscribe` (`mentions`, `confirmed`) and
fetches each new signature with `getTransaction`. After a reconnect or restart it back-fills from the last processed signature with
`getSignaturesForAddress`. Detection time `t_det` = local UTC time the transaction was parsed; **detection lag** = `t_det - blockTime`, logged.
A swap first seen more than 120 s after its block time is logged as **missed**, never copied.

**Buy.** A followed wallet's buy (SOL to token) is our paper buy at the **first DexScreener price sample taken at least 3 s after `t_det`**
(`/tokens/v1/solana/{mint}`, the pair with the most liquidity; a sample every 5 s; none within 120 s cancels the copy, logged). Size **$20**.
Fill = `priceUsd x (1 + 0.0175 + 20 / (liquidity_usd / 2))`. No liquidity figure means no fill (logged). At most **10 open** per arm and **one
per coin** per arm; a buy over either limit is skipped and logged.

**Sells.** When the wallet that opened our position sells, we sell the same **fraction** of our remaining tokens: fraction = tokens it sold /
its balance just before that sale. Same 3 s rule and sample; fill = `priceUsd x (1 - 0.0175 - value / (liquidity_usd / 2))`.

**Other exits.** Every open position is priced every 30 s: liquidity under **$1,000** closes the rest at **-100 %**; **24 h** after our buy the
rest is sold at the next sample (time exit).

**Can't-sell skip.** Before a buy the mint is checked (cached per mint). Helius `getAccountInfo` (jsonParsed) of the mint: blocked if a freeze
authority is set, or if it is Token-2022 with a permanent delegate, transfer hook, non-transferable flag, default frozen account state, or a
transfer fee over 10 %. RugCheck summary: blocked on the desk's `memeterminal.cant_sell` reasons (honeypot, freeze authority, Token-2022 traps,
a tax over 10 %). A check that cannot be completed is **unknown**, and unknown is a skip. Every skip is logged with its reasons.

**Net per copied buy.** `(dollars returned over all its sells) / 20 - 1`, in %, once fully closed. **Own result** of the copied wallet on the
same trade: SOL received for the matching fractions of its tokens / SOL it paid, minus 1, fees included (when we exit on our own rule, its
remaining tokens are valued at our exit sample's `priceNative`). **Copy gap** = own result - our net.

**Logs.** `C:\Trading\research\copy\`: append-only JSONL (one flushed line per write) and `state.json` replaced atomically. Every event has a
unique id (signature + leg), so a restart resumes with no duplicate line.

**Alerts.** One ntfy push per followed-wallet buy or sell (C1 and C1-S, not the controls): `[PAPER COPY] <tag> BUY|SELL <SYMBOL>`, the
DexScreener, Solscan and RugCheck links, the wallet's dev stats, and "Paper. Callers often sell into followers." Topic: the desk setting
`meme_ntfy_topic`. At most **20 an hour**. C1-S tags are cluster IDs only.

### 19.C Controls and measures

C1: (1) the **random** wallets, copied the same way; (2) **P0**: the desk's `all` shadows on Solana with entry `ts` in the forward window (from
a copy of `shadows.jsonl`, net as recorded), descriptive; (3) the copied wallets' **own** results on the same trades, giving the copy gap.
C1-S: (1) the clusters' **main** wallets, copied the same way ("does the side wallet beat the public one?"); (2) C1's random wallets. For every
side-wallet trade: **lead** = its buy time minus the main wallet's first buy of the same mint (within 24 h either way, else none); **dump** =
it sold while the main wallet still held that mint, or within 1 h after a main-wallet buy of it. The dump share is reported.

### 19.D Pass bar (C1 and C1-S each, against its own controls)

Formal looks only at **100, 200, 400 and 800** closed copied buys (the first N by entry time, once all have closed); each writes
`look-<arm>-N.json` and refuses a second run. Alpha 0.05 one-sided, split 4 ways: **0.0125** a look. A live readout is descriptive only.
An arm passes at a look if all hold:
1. at least **100** copied buys on at least **50** distinct coins;
2. mean and median net above 0;
3. mean above 0 without its **best 3**;
4. mean positive in at least **3 of 4** equal slices of the look's entry-time range (a slice with no buy is not positive);
5. gain = arm mean - random-control mean (C1-S: and arm mean - main-wallet mean, both): the **1.25th percentile** of a bootstrap that
   resamples **whole coins** (all copies of a mint in both arms together), **10,000** resamples, seed 19, is above 0;
6. no single wallet makes more than **25 %** of the arm's net dollar profit.
No pass by the 800 look is a fail. A pass is a lead only: it changes no live rule and earns a separate pre-registration.

**Helius budget (free plan, read 2026-11-23: 1M credits a month, 10 RPC calls/s, 5 WebSocket connections, 1,000 subscriptions per connection,
WebSocket data 2 credits per 0.1 MB).** If the month's credits run out, swaps not seen are logged as missed, never filled in later.

**Changes.** Changing any number here after a result is seen restarts the count and is logged in docs/CHANGES.md.

### 19.1 Amendment, 2026-11-23 (written with the code, before discovery ran and before any wallet, swap, candle or caller was fetched)

No Helius, GeckoTerminal, RugCheck or KOL-tracker call has been made, and the desk-data copy for C1 does not exist yet. This fixes what
section 19 left open, as `research/copy/` implements it. It changes no threshold, cost, exit, control or pass-bar number above.

1. **History window.** A wallet's dev-window swaps (exclusions 2 to 4, score, dev stats, C1-S candidates) are those with block time in
   `[D0, T19)`, where `D0` is the `ts` of the earliest line of the desk copy (about 2026-11-20 20:24 UTC). Swaps a day = swaps / window days.
   The runner universe therefore spans about 2 days of first sightings (`ts0 + 24 h <= T19`): a short dev window, stated as a limit.
2. **Order of exclusions.** 1 (creator and dev), then 5 (top 100 by early SOL, ranked among the early buyers left after 1; it needs no
   history), then 2 to 4 on fetched histories. A wallet with more than **3,000** transactions in the history window is excluded as
   **too active to score** (counted on its own). Exclusion 4 counts signatures in the history window, up to 10,000.
3. **Sandwich pattern.** One wallet's buy and sell of the same mint in the same slot (separate transactions), on 2 or more slots. Whether
   another wallet's swap sits between them is not checked (it needs every slot's full data).
4. **Early-window fetch.** Transactions of the runner's mint and of its first-sighting pool, successful only, ascending, the earliest
   **10,000** per address and window. A truncated window is counted.
5. **Random control pool.** Early buyers left after exclusions 1 and 5 that are not C1 candidates (fewer than 5 runners), sampled with
   `random.Random(19)` to **300** (sorted addresses), plus candidates that failed only the P&L test; exclusions 2 to 4 then apply. Quintiles
   are over that pool. A quintile that runs dry draws from the nearest one (lower first).
6. **Creator and dev.** RugCheck's full-report `creator`, and the fee payer of the mint's earliest transaction (before T19).
7. **C1-S.** `M`'s funder and `W`'s first incoming SOL are read from each address's first 20 transactions; `W`'s first swap from those or
   from its history. Rule (b) candidates are fetched from the mint's transactions in `[t_M - 30 min, t_M - 10 s)`, at most 2,000 per mint,
   in round-robin order over clusters by mint index. C1-S discovery stops at **300,000** Helius credits; mints not fetched are counted.
8. **Follower.** On its very first start a wallet's back-fill begins at its newest signature (nothing older is replayed). An unknown
   can't-sell check is retried after 10 minutes. The open limit counts buys waiting for their fill. A position is checked every 30 s, so the
   time exit fills at the first such sample at or after 24 h. Alerts are sent at detection (not for missed swaps and not for controls). The
   copied wallet's own price for its remaining lot uses DexScreener `priceNative` when the pair is quoted in SOL, else `priceUsd` / SOL's USD
   price from the same request.
9. **Looks.** A control's rows at look N are its closed copies entered at or before the arm's N-th copied buy. The 1.25th percentile is the
   `ceil(0.0125 x B)`-th smallest of the B usable resamples; a resample with an empty side is dropped and counted.
10. **P0 readout.** The desk's `all` shadows with `chain == "solana"` (no screen filter), net as recorded, entered after C1's start.

### 19.2 Amendment, 2026-11-23 (before discovery ran and before any wallet data)

The section 19.A fallback (if the plan refuses `getTransactionsForAddress`) pages `getSignaturesForAddress` backwards from the newest
signature, at most **3,000** pages of 1,000 per address and window, keeps successful signatures with block time in the window and before
T19, and fetches each with `getTransaction`. A window cut by the page cap is counted as truncated. Once refused, the fallback is used for the
rest of the run. Nothing else changes.

### 19.3 Data-fetch note, 2026-11-24 (no rule change; no wallet list, P&L or score had been computed)

C1 discovery stopped at its first Helius transaction fetch: Solana now has version-1 transactions, and asking with
`maxSupportedTransactionVersion: 0` is refused (-32015). Version 0 had also made the first `getTransactionsForAddress` call fail, which the
code took for "the plan refuses it" and so switched to the section 19.2 fallback. Fix: every request asks for version 1, and the fallback is used
only when the method itself is unavailable. GeckoTerminal candles (all 993 coins, 102 runners by the section 19.A rule) are kept; no transaction
was cached and no early buyer, exclusion or score was computed before the stop. Nothing in sections 19 to 19.2 changes.
"Unavailable" means the error contains `-32601`, `method not found` or `not available on your plan`, nothing broader.
Three real version-1 buys (PumpSwap, pump.fun curve, Raydium LaunchLab; tests/fixtures/helius_v1) are read by the C1 and C2
parsers with the same signer, mint, token and SOL amounts, block time and slot as Helius's own enhanced parse. In the ~1,850
version-1 transactions searched, the message has no `header` and no `addressTableLookups`, every account key is listed
in the transaction itself, and meta has no `loadedAddresses`; the parsers read the jsonParsed signer flags, so this needs no change.

### 19.4 C1-S closed, 2026-11-29 (no forward test; no rule in 19 to 19.3 changes)

**Decision.** C1-S is closed without a frozen list. It gets no forward test. C1 is unaffected: its list was frozen in commit `3bd009d`
(2026-11-29 12:59:27 -05:00), and its forward window runs as section 19 says.

**Why.** The discovery run (`discover.py kol`, report `research/copy/DISCOVERY-C1S.md`, generated 2026-11-29 19:35:44 UTC) does not
support a list:
- **Credit cap.** It used the whole 19.1 budget of 300,000 Helius credits. After that, **53,750 candidates** were skipped unscored
  (`excluded.credit_cap`). So the list depends on the order in which the run reached candidates, not on a full scan.
- **One rule made the links.** After exclusions, **491 of 494 links** came from rule (b), lead buys. Only **1** came from rule (a), funded, and
  **2** from rule (c), sweep. Rule (b) does not tie a wallet to the caller's money; (a) and (c) do.
- **One cluster dominated.** Of the 493 side wallets, **338** were in cluster K30. Only 7 of the 16 main wallets that passed the exchange
  check had any side wallet. Hundreds of wallets buying shortly before one caller fit copy-bots or a crowd that follows the same signals,
  not side wallets of that caller.

**Records.** `DISCOVERY-C1S.md` is committed as the record of the run. It holds counts only, no address, name or cluster map.
`WALLETS-C1S.json` is **not** committed, and nothing reads it. The name-to-cluster map stays only in `C:\Trading\secrets\kol-map.json`.

**A retry is a new study.** It needs its own pre-registration. It links wallets by rules (a) and (c) only, with no rule (b), and its budget
must be big enough that no candidate is left unscored. Nothing from this run's lists is reused to choose its rules or numbers.

### 19.5 C1 follower gap at the start of the forward window, 2026-11-30 (no rule change; missed swaps stay missed)

**Times (UTC), from the freeze commit and the follower's run log (`C:\Trading\research\copy\runner.log`, `follow.log`).**

| Span | From | To | Length |
|---|---|---|---|
| Forward window opens (author time of freeze commit `3bd009d`) | 2026-11-29 17:59:27 | | |
| Follower not running (tasks not yet registered) | 2026-11-29 17:59:27 | 2026-11-30 03:51:51 | 9 h 52 min 24 s |
| Crash loop (10 starts, each exited with 1) | 2026-11-30 03:51:51 | 2026-11-30 03:53:37 | 106 s |
| First clean start: `start: 60 wallets, lists {'C1': '6f235c564d0d'}` | 2026-11-30 03:53:37 | | |

The crash loop was caused by an untracked `WALLETS-C1S.json` left in the run clone by the C1-S discovery run. The follower loads any such file it finds and stops if the file is not frozen (`0 commits touch it; a frozen list has exactly one`). Moving the file out of the clone ended the loop. No git change was made in the clone.

**Swaps that happened in the gap.** Counted read-only with Helius (`getSignaturesForAddress` plus `getTransaction`, 8,403 credits), parsed with the follower's own `parse_swaps` at `3bd009d`. These are counts only; no swap was priced or copied.

| Span | C1 buys | C1 sells | C1 wallets with a swap | Random buys | Random sells | Random wallets with a swap |
|---|---|---|---|---|---|---|
| Not running | 2,196 | 2,302 | 23 of 30 | 1,263 | 1,208 | 23 of 30 |
| Crash loop | 4 | 2 | 5 | 2 | 3 | 3 |
| **Total** | **2,200** | **2,304** | | **1,265** | **1,211** | |

6,375 failed transactions in the same span were skipped: a failed transaction is never a swap (19.B).

**Missed swaps stay missed.** None of these swaps was seen by the follower. Section 19.1 item 8 says a wallet's back-fill starts at its newest signature on the very first start, so they are not in `events.jsonl` and are never filled in later. The C1 arm and its random controls lost the same span. The paper record begins at the first clean start, 2026-11-30 03:53:37 UTC.

### 19.6 C1 phone alerts come from the fast path only, 2026-11-30 (no rule, fill or delay change)

**Change.** The paper engine no longer sends the `[PAPER COPY]` push that 19.B "Alerts" describes. C1's phone alerts now come only from the
fast path (`research/copy/fastpath.py`, started by `follow.py run --fast-alerts`). It sends one `[COPY] <tag> BUY|SELL <SYMBOL>` push per
C1 buy or sell, at "processed", before any price lookup, with the DexScreener, Solscan and RugCheck links. A sell adds the move since the
matching buy. A call whose transaction never lands, or fails, gets a "was dropped" follow-up. The cap stays at **20 an hour**. The random
controls get no push, as before.

**Alerts are display, never scoring.** No alert, call or `calls.jsonl` line is read by the paper engine or by any measure in 19.C and
19.D. The paper copy still sees each swap at "confirmed" through its own subscription. It fills, waits and exits exactly as in 19.B, so
`events.jsonl`, `fills.jsonl`, `skips.jsonl`, `closes.jsonl` and `state.json` are the same with or without the fast path (tested).

**Venues.** pump.fun swaps are read straight from the "processed" logs. A swap on any other venue is pushed once its transaction can be
read, which is at "confirmed" speed.

Nothing in sections 19 to 19.4 changes.

### 19.7 Fast-path damage, 2026-11-30 (no rule change; the missed swaps stay missed)

The fast path (19.6) ran with the follower from **2026-11-30 17:10:46 UTC** (re-pin to `5464ce2`) until about **18:58:30
UTC** (last call 18:58:30, last detection 18:58:21; the follower was restarted without it at 18:58:46). Its Helius
calls, mostly `getTransaction` polled every 0.25 s for swaps not on pump.fun, pushed the account over its rate limit.
The follower's own reads were then refused (HTTP 429) every 1 to 2 s, and from about 18:10 to 18:55 its detections ran
about 20 minutes late. Every `[COPY]` push also failed (ntfy.sh 429).

| Arm | Detections before (03:53:37 to 17:10:46) | p90 lag | Missed | Detections during the fast path | p90 lag | Missed |
|---|---|---|---|---|---|---|
| C1 | 4,212 | 2.3 s | 256 (6.1 %) | 1,019 | 1,074.8 s | **330 (32.4 %)** |
| Random | 2,056 | 1.7 s | 102 (5.0 %) | 605 | 1,160.4 s | **216 (35.7 %)** |

At the earlier rates about 62 C1 and 30 random swaps would have been missed in that time. So **about 268 C1 and 186
random** swaps were lost to the Helius 429s. The follower did not log each 429, so this is an estimate by rate, not a
per-swap count. These are infrastructure losses, not rule changes. Like every missed swap (19.1 item 8) they are never
filled in later, and C1 and its random controls lost the same window. The restart without the fast path (18:58:46)
drew more 429s while the follower caught up; by 19:08 another 25 C1 swaps (63 detections) and 23 random swaps
(46) were missed. Last 429 at 19:06:55 UTC. From 19:08 the C1 p90 lag was 1.6 s with no misses. The fast path stays off until its fix (PR #54)
is merged, re-pinned and has run one hour with C1's detection lag p90 at or under 10 s and no swap missed after a
Helius 429. A guard in the follower pauses it on either breach.

**Pushes (display only).** From PR #54 the phone gets only a wallet's **first buy of each coin** and the sells of
that position. Every call is still written to `calls.jsonl` and shown in the Terminal.

**Catch-up order (infrastructure, 2026-11-30, PR #56; no rule, fill or delay change).** After a restart the follower
used to read each wallet's missed signatures in turn, oldest first, so swaps still inside the 120 s window waited behind
older ones that were already lost. It now lists every wallet's unseen signatures first. It reads those whose block is
at most 120 s old first, then the rest, oldest first within each group. A wallet's buy is still read before its own sell,
and C1 and the random controls are mixed by time. The rules are the same: a swap first seen more than 120 s after its
block is missed, a copy fills at the first sample at least 3 s after it is seen, and missed swaps stay missed. The
fast-path guard also ignores the first 10 minutes after each start (the catch-up) and judges only later detections.

Nothing in sections 19 to 19.6 changes.

### 19.8 Network outage, 2026-12-01 (no rule change; the missed swaps stay missed)

On 2026-12-01 this PC's internet link failed (4.1). The follower stayed up throughout, but its stream was cut:
- The last live detection was at 06:28:02 UTC. The stream failed at 06:29:06 (`WinError 10054`, then `getaddrinfo failed` every 60 s).
- At 11:09:41 it refused a self-signed TLS certificate.
- It reconnected and detected again from **11:10:42 UTC**, 4 h 42 min later.

The counts below come from Helius, read-only, after the event. The script was `C:\Trading\research\copy\gap-19.8-count.py` with `parse_swaps` from the pinned clone at `f47c544`. It made 2,140 `getTransaction` reads and used 2,200 credits, at 1 call a second so the live follower kept Helius first. No address was written down.

| Arm | Swaps on chain in the gap (buy / sell) | Wallets with swaps | Logged by the reconnect catch-up | Never logged |
|---|---|---|---|---|
| C1 | **979** (484 / 495) | 21 of 30 | 843 | 136 |
| Random | **617** (309 / 308) | 18 of 30 | 554 | 63 |

Every one of these swaps was first seen more than 120 s after its block, so under 19.1 item 8 all of them are **missed**: no copy was filled, and none ever will be. The catch-up wrote 1,409 of its lines with `missed` set. The "never logged" swaps fell outside the catch-up's per-wallet signature read; they too stay missed. C1 and its random controls lost the same window, so the comparison in 19.C keeps its like-for-like clock.

Nothing in sections 19 to 19.7 changes.

### 19.9 Telegram filter and tiers, 2026-12-01 (alerts only; no rule, fill or delay change)

**Filter.** Telegram gets only: first buys where the wallet spent at least **1 SOL**, the sells of positions whose buy was sent, and
every `[COPY NOW]`. Every call is still written to `calls.jsonl`, so the Terminal still shows every call.

**Tiers** (the first characters of each message):
- 🔴 STRONG: 3 or more distinct C1 wallets first-bought the coin within 10 minutes, or one of C1-01 to C1-05 bought 2 SOL or more. The
  coin must also have no rug badge, liquidity of at least $5k (DexScreener, at the call; $20k in the first draft, lowered by the owner before merge), and no can't-sell reason (19.B's check:
  the paper engine's cached answer, read only, else the fast path's own; an unknown answer is not STRONG).
- 🟡 normal: passes the 1 SOL filter but is not STRONG.
- 🟡 ⚠️: the creator has rug history (it is never 🔴).
- Sells: 🟢 in profit since the buy call, ⚪ not.

Each call line now also records `liq`, `wallets_10m` and `tg` (the tier sent, or null). The paper engine reads none of them; its files
stay byte for byte the same (tested).

**Replay, 2026-11-30 15:13 to 2026-12-01 15:13 UTC** (includes the 19.8 outage). With the 1 SOL minimum: 118 messages (34 buys, 65 sells,
19 `[COPY NOW]`), an average of 4.9 an hour and 60 in the busiest hour. The average is under 30, so the minimum stays 1 SOL. At 2 SOL it
would have been 65 (2.7 an hour, 32 at most). Before the liquidity gate, 5 buys met every STRONG condition (2 on 11-30, 3 on 12-01).
Liquidity was not recorded at the call. Read afterwards, none of those 5 coins had $5k of liquidity; of all 32 coins bought with
1 SOL or more, 24 had no DexScreener liquidity at all and the highest had about $8k. The real rate of 🔴 will only be known from the
`liq` the calls now record. After one day live: the 🔴 count, and how those coins moved 1 h and 4 h after the call (descriptive only).

Nothing in sections 19 to 19.8 changes.

### 19.10 Follower loop pace: DexScreener re-asks and state saves at most once a second, 2026-12-01 (written before the code)

**What changes.** These are infrastructure changes in `research/copy/follow.py`; the code follows this note in a separate commit.
- **Fill price re-asks.** A copy waiting for its price sample (19.B: the first DexScreener sample at least 3 s after `t_det`)
  asks DexScreener **at most once a second**.
- **State saves.** `state.json` (about 2.85 MB) is saved at most once a second, and always on exit.

**Why.** The main loop did both after *every* stream notification, including the non-swaps it skips without a Helius read.
- On 2026-12-01, copy FFW2CC waited for a price from 18:06:20 to 18:07:08 UTC. During that wait the loop ran about 17 times a
  second (about 15.5 ms per save), 585 non-swap notifications queued ahead of real swaps, and C1 detection lag reached 32.5 s.
- That lag made the fast path's guard pause it at 18:07:10 (p90 26.7 s over 55 detections).

**Effect on the fill rule.**
- 19.B says "a sample every 5 s". The code sampled faster than that: on every loop pass, which means at least once a second when idle
  and up to about 17 a second in a burst.
- After this change a waiting copy is sampled at most once a second. That is still faster than the 5 s in 19.B.
- A fill's sample can come up to 1 s later than under the old code. The 3 s minimum and the 120 s cancel window are unchanged.
- No number in 19.B changes.

**No outcome was looked at for this change.**
- It comes from the loop-throughput measurement above and the 19.11 incident.
- No fill price, net result, close or P&L was read to choose it, and its effect on outcomes was not estimated.
- For the record: C1's closes and fills were read for a descriptive P&L chart earlier on 2026-12-01, before this change was proposed.
- For 19.11, only the count and `delay` field of the 4 fills detected 18:51–19:58 UTC were read, not their prices or results.

Nothing in sections 19 to 19.9 changes.

### 19.11 Follower slowdown, 2026-12-01 18:51 to 19:58 UTC (no rule change; the missed swaps stay missed)

**What happened.**
- The follower (pinned at `d056bff`, started 17:50:48 UTC) stayed up, and its heartbeat and watchdog stayed OK.
- From about 18:51 UTC it fell behind:
  - Its detection lag grew by about one second each second.
  - It worked through chain time 18:51:01 to 18:54:02 in strict slot order between 18:51 and 19:48.
  - Then it caught up between 19:50 and 19:58.
- Its own Helius client made about 16,000 successful reads in that time (state `credits` 963 at 18:44, 16,985 at 19:59; it was about
  1,000 an hour before). That is about 4 reads a second while advancing about 3 minutes of chain time.
- Lag was back to about 1 s from 20:00.

**Missed swaps.** Every swap detected in this span was more than 120 s late, so under 19.1 item 8 it is **missed**: no copy was filled,
and none ever will be.

| Arm | Missed (detected 18:51 to 19:59 UTC) |
|---|---|
| C1 | **356** |
| Random control | **411** |
| Total | **767** (the follower's `missed` count went from 4,145 to 4,912) |

The missed rule already handles this. Both arms lost the same span, so the comparison in 19.C keeps its like-for-like clock.

**Cause, as far as the logs show.**
- The follower's main loop is one consumer of an unbounded queue. Each notification whose logs show a token program costs one
  `getTransaction` at the follower's adaptive pace (5/s, halved on any 429, at most 6/s).
- At about 18:51 the number of such notifications rose far above what that pace could read, so a queue built in slot order.
- The fast path shared the same Helius account and read about 1 transaction a second:
  - It had no non-swap filter, so 3,357 of its 3,467 reads in 17:50–18:50 found no token change.
  - It kept reading the queue it already held after its pause at 18:07:10.
  - It skipped 38 notifications as "Helius busy" at 18:51:30, which means a 429 on that account within the previous 60 s.
- Those reads and 429s cut the follower's pace on a shared account. The fast path's own reads are not in the follower's `credits`.
- **Not known:** what raised the notification rate at 18:51, and how many 429s there were. The Helius call log records only the first
  hour after a start, and that hour ended at 18:50:48. From the code change after this note on, 429s and errors are always logged.
- **Loop overhead was not the cause here.** The per-pass DexScreener re-ask (19.10) applies only while a copy waits for a price. In this
  span one copy waited (up to 120 s, then cancelled) and four filled, so it explains at most about 2 minutes. The state save caps the
  loop near 60 passes a second, far above the 4 reads a second that bound it.

Nothing in sections 19 to 19.10 changes.

## 20. C2: a deep scan for consistently profitable Solana wallets, two windows against luck (pre-registered 2026-11-24, before any C2 code or data)

**Why.** C1 (section 19) picks wallets from about two days of desk data. C2 is the bigger successor: it looks for wallets whose own
trades made money, after desk costs, in **two separate 90-day windows**. Wallets that pass both and clear a shuffle test against luck are
then paper-copied the way section 19 copies. **Paper only.** No wallet, no signing key, no order path. C1 and C1-S carry on unchanged; nothing
here changes their discovery, lists or rules. The D1 freeze (section 17) holds: no change to P0, the safety screen, or the section 2 cost or
section 3 exits.

**Decided with the user before this section (2026-11-24):** the scope (a wallet must have bought at least 3 of the set's coins, history 180
days), the coin source (7 daily DexScreener snapshots), one time split for every wallet, and qualification on coins **outside** the set only.
The budget was estimated before any data: about 17M Helius credits, with a hard stop at 20M.

**What was seen before this section.** C1's code and its frozen rules; Helius's public plans and credit costs; the count of Solana coins in the
desk's discoveries copy (1,638). No wallet, swap, P&L, price path, coin ranking or volume figure was looked at for C2.

**T20.** The author time of the commit that adds this section's heading. The **history period** is `[T20 - 180 d, T20)`: window **A** =
`[T20 - 180 d, T20 - 90 d)`, window **B** = `[T20 - 90 d, T20)`. No transaction at or after T20 is used for selection.

### 20.A Coins

1. **Candidates.** Solana tokens from (a) every `chain == "solana"` token in the desk's `discoveries.jsonl` at the time of each snapshot,
   and (b) the base tokens of the top 500 Solana pairs by 24 h volume on dexscreener.com (its public ranking page, read-only, the first 5
   pages, once, on the first snapshot day; the URL and time are recorded). The union of (a) and (b) is the candidate list. DexScreener's API
   has no ranking endpoint, so (b) is the only way to see coins the desk never tracked.
2. **Snapshots.** Once a day for **7** consecutive UTC days, starting on the first 00:05 UTC after T20: every candidate's 24 h USD volume,
   summed over all its Solana pairs, from DexScreener `/tokens/v1/solana/{addresses}` (30 a call). A candidate missing on a day counts 0 that
   day. No Helius or GeckoTerminal call.
3. **Exclusions:** stablecoins, SOL and liquid-staking SOL tokens, wrapped majors, and the infrastructure and DeFi tokens in
   `research/copy2/coin_exclusions.json` (committed with this section, before any snapshot). Also excluded: any token whose first transaction
   is at or after `T20 - 24 h` (its first 24 h is not complete before T20).
4. **The set.** The **top 300** remaining candidates by summed 7-day volume (ties by mint address), **plus every runner C1's discovery found**
   (section 19.A, from C1's cached candles; no new GeckoTerminal call). The set is written to `research/copy2/COINS-C2.json` with the
   snapshot file hashes.

### 20.B Buyers

- **A coin's first 24 h:** from the block time of its mint's earliest transaction (Helius), for 24 hours, and before T20.
- **Buyers:** every wallet with at least one section 19 **buy** of the coin in its first 24 h, read from the mint's transactions with Helius
  (`getTransactionsForAddress`, full, ascending; or the section 19.2 fallback). There is no cap on the number of wallets. There is a cap of
  **1,000,000** transactions per coin; a coin cut by it is counted.
- **Scope filter:** only wallets that bought **at least 3 distinct coins of the set** in those coins' first 24 h go on to history fetches.
  Everything else is counted, not fetched.
- **Prices** come from the swaps themselves: SOL in per token out, never GeckoTerminal.

### 20.C Exclusions (each counted)

1. **Creator and dev:** the fee payer of each mint's earliest transaction, and RugCheck's `creator`.
2. **Snipers:** a buy of a set coin in the slot of that coin's first swap or the next slot.
3. **Bundlers:** two or more wallets that bought the same set coin in the **same slot** and whose first incoming SOL came from the **same
   source** (read from each wallet's first 20 transactions; a source with 50,000 or more signatures in the history period is an exchange and
   does not make a bundle). Every wallet of such a group is excluded, and so is a wallet in more than one group (multi-cluster).
4. **Bots and MEV, heavy traders:** as section 19 and 19.1, measured over the history period: more than 20 swaps in any 60 s, the sandwich
   pattern on 2 or more slots, more than 50 swaps of one mint in one UTC day.
5. **Exchanges and services:** **50,000** or more signatures in the history period. More than **20,000** transactions in the history period
   is too active to score.

### 20.D Two-window qualification (coins outside the set only)

- **Trades.** From the wallet's section 19 swaps in the history period, per mint, average-cost basis in SOL. Desk cost: each buy's SOL
  counts as `sol x 1.0175`, each sell's SOL as `sol x 0.9825` (3.5 % round trip, half each side). A **trade** is one sell: realized = net SOL
  received minus the basis of the tokens sold. Tokens bought before `T20 - 180 d` have no basis; their sells are not counted. A trade belongs
  to the window of its sell time.
- **Only coins outside the set count.** Trades in the set's coins are reported beside the result, never used to qualify or rank.
- **A wallet qualifies** if, in **each** window: net realized P&L > 0; trades on at least **5 distinct coins**; and its largest single
  trade's profit is at most **40 %** of that window's net P&L.
- **Rank** qualifiers by window B's net P&L divided by its bootstrap standard error: B's trades resampled with replacement **1,000** times,
  `random.Random(20)`; SE = standard deviation of the resampled sums. Ties by address. **Freeze the top 50** in
  `research/copy2/WALLETS-C2.json` with dev stats per window.
- **Against luck.** The eligible wallets are those that passed 20.C with trades on at least 5 distinct outside-set coins in each window. For
  each eligible wallet, its trade P&Ls are permuted across its own trade slots (each slot keeps its coin and window), **1,000** times,
  `random.Random(20)`, and the qualifier count is taken each time. Report the null mean and its 95th and 99th percentiles beside the actual
  count. **Clearly above chance** means the actual count is above the null's 99th percentile **and** at least twice the null mean. If not,
  C2 says so and **stops: no forward test**.
- **Random control:** 50 wallets drawn from eligible wallets that did not qualify, one per C2 wallet from the same quintile of swaps a day
  (history period), without replacement, `random.Random(20)`, candidates sorted by address. Frozen in the same file.

### 20.E Copy rules, controls and pass bar

Exactly as section 19.B, 19.C (random control, P0 descriptive, own result and copy gap) and 19.D. That means a 3 s delay after detection,
desk cost plus price impact, $20 a copy, at most 10 open, one per coin, mirrored sell fractions, a dead-pool exit at -100 %, a 24 h time
exit, the can't-sell skip, looks at 100, 200, 400 and 800 closed copies (alpha 0.0125 each), and no wallet over 25 % of the profit. The
arm is `C2`, its control `C2-random`. The forward window starts at the author time of the commit that adds `WALLETS-C2.json`, which never
changes; a new list is a new study.

### 20.F Budget and running

- Helius at most **8 calls/s**. A credit meter in the scan's state file. A **hard stop at 20,000,000 credits**: the scan stops, and wallets
  not reached are counted.
- Wallets are fetched in SHA-256(address) order, so where the stop falls does not depend on any result.
- The scan does not start before C1's discovery has finished, and not before the user has confirmed the plan and budget.
- It is resumable: an interrupted scan picks up where it stopped.
- It streams per-wallet results to disk and never holds all wallets in memory.

**Changes.** Changing any number here after a result is seen restarts the count and is logged in docs/CHANGES.md.

### 20.1 Amendment, 2026-11-24 (before any snapshot and before any C2 data)

The dexscreener.com ranking page of 20.A item 1 (b) is read once on 2026-11-24, before the first snapshot day, instead of on the
first snapshot day, so the first 00:05 UTC snapshot does not wait on it. Only its list of tokens is used (as candidates); its order
and volumes are not. Nothing else changes.

### 20.2 Amendment, 2026-11-24 (before any snapshot and before any C2 data)

**What exists before this amendment.** No C2 snapshot, buyer list, wallet history, swap, price or P&L exists or has been read. The only
C2 input read so far is the dexscreener.com ranking page of 20.1 (`C:\Trading\research\copy2\input\ranking-page.json`, its token list
only). This amendment also draws on a methods memo, Meambot `research/copy/CODEX-COPY-METHODS.md` (commit `dbff14c`, branch
`codex/copy-research`, 2026-11-24). That memo holds published literature and product documentation only, and no C2 data.
It warns that "the most impressive leader fills may be the least copyable" and that "random wallets may supply a weak counterfactual". Its
Draft 1 proposes selecting leaders by **prior copyable return** against a control matched on activity, size and launch age.

**1. The selection score is the copyable return, not the wallet's own P&L.** In 20.D, "net realized P&L" and every measure built on it
(qualification, rank, against luck) now mean the **copyable P&L** defined here. The wallet's own P&L, as 20.D first defined it, is
kept and reported, never used to select.

- **Replayed follower.** For each wallet, its section 19 swaps of coins outside the set in the history period are replayed in time
  order. A wallet **buy** opens a follower position of **0.1 SOL** when the follower holds none of that mint (one per coin, as 19.B). The
  follower buys at the **first price at least 3 s after the wallet's buy**. A buy while the follower already holds that mint is not copied.
- **Mirrored sells.** On each wallet **sell** of a mint the follower holds, the follower sells the same fraction of its remaining tokens.
  The fraction is the tokens the wallet sold divided by its balance just before that sale, as in 19.B. The follower sells at the **first
  price at least 3 s after the wallet's sell**.
- **Time exit, as 20.E copies forward.** A follower position still open **24 h** after the follower's buy sells the rest at the first
  price at or after that time.
- **A price.** "The first price" is the first successful swap of that mint against SOL, by any signer, with block time at or after the
  given time. Its price is the swapping account's SOL change divided by its token change. Its **liquidity** is twice the pool's SOL
  reserve after that swap (the pool's WSOL token-account post-balance).
  - No such swap within **120 s** of a wallet buy: the buy is not copied, and it is counted.
  - No such swap before T20 for a sell or the time exit: that leg is unfilled. Its tokens stay unrealized and are not counted, as 20.D
    treats tokens still held. The leg is counted.
- **Costs.** These are the desk cost of 20.D plus the price impact of 19.B, both in SOL.
  - Buy fill = `price x (1 + 0.0175 + 0.1 / reserve)`.
  - Sell fill = `price x (1 - 0.0175 - value / reserve)`.
  - `reserve` is the pool's SOL reserve (half the liquidity above), and `value` is the leg's SOL value at `price`.
- **A copyable trade** is one follower sell leg: SOL received minus the cost basis of the tokens sold (average cost). It belongs to the
  window of the follower's sell time. A position opened before `T20 - 180 d` does not exist; a wallet sell before its first copied buy is
  not mirrored.

**2. Qualification, rank and luck use the copyable measure** with the same numbers as 20.D:
- **Qualify:** in **each** window A and B, copyable net P&L > 0, copyable trades on at least **5 distinct coins**, and the largest single
  copyable trade's profit at most **40 %** of that window's copyable net. Only coins outside the set count, as before.
- **Rank:** window B's copyable net P&L divided by its bootstrap standard error. B's copyable trades are resampled with replacement
  **1,000** times, `random.Random(20)`, and the SE is the standard deviation of the resampled sums. Ties go by address. Freeze the top
  **50**.
- **Against luck:** eligible wallets are those that passed 20.C with copyable trades on at least 5 distinct outside-set coins in each
  window. Each eligible wallet's copyable trade P&Ls are permuted across its own copyable trade slots (each slot keeps its coin and
  window), **1,000** times, `random.Random(20)`. The null, the 95th and 99th percentiles, and the "clearly above chance" rule are unchanged.
  If the actual count is not clearly above chance, C2 stops with no forward test.

**3. Report beside each qualifier** (in `WALLETS-C2.json` dev stats and the scan report), per window:
- its **own** realized P&L (20.D as first written, in SOL) and its own return per SOL of basis sold;
- its **copyable** P&L (in SOL, on 0.1 SOL copies) and the copyable return per SOL of follower basis sold;
- the **gap** = own return minus copyable return, in percentage points.

The report gives the **average gap** over the qualifiers, per window, and the counts of uncopied buys and unfilled legs.

**4. The random control is matched on three measures, in terciles** (replacing 20.D's quintile of swaps a day). Following the memo's
matched-control advice:
- **Swaps a day:** buys and sells over the history period, as 20.D's control used.
- **Median entry liquidity:** over the wallet's buys of outside-set coins, the median liquidity (twice the pool's SOL reserve after the
  wallet's own buy).
- **Median token age at entry:** buy time minus the block time of the mint's earliest transaction.

Each measure is cut at its 33rd and 67th percentile over the eligible wallets, which gives 27 cells. Each C2 wallet draws one control from
eligible wallets that did not qualify, in its own cell, without replacement, `random.Random(20)`, candidates sorted by address. If its cell
has no candidate left, the draw comes from the nearest cell: smallest sum of tercile steps, ties to the lower cell in the order swaps,
liquidity, age. Every non-exact match is counted and reported.

**5. Budget and code.**
- The copyable replay and the age measure need Helius calls that 20.F's estimate of about 17M credits did not include: one price lookup
  per copied leg and one earliest-transaction lookup per outside-set mint.
- The hard stop stays at **20,000,000** credits, and the SHA-256 wallet order of 20.F is unchanged.
- A new estimate is given to the user before the scan, which still does not start without the user's confirmation (20.F).
- `research/copy2/scan.py` at this commit still implements 20.D as first written. It is changed to this amendment in a separate commit
  before any scan runs.

Nothing else in section 20 changes: the coins, buyers, exclusions, copy rules, pass bar and T20 stay as written.

## 21. Rule P10: yellow, P0's entries on coins with only one or two warn-level flags (pre-registered 2026-11-24, before any P10 code and before any outcome was looked at)

**Question.** Do P0's own entries do better on coins whose safety screen found nothing worse than one or two
warn-level findings, than on clean coins, on coins with many warnings, or on coins with a danger finding? Paper only.
No wallet, key or order path. "No edge" is an allowed and the likely answer (section 0). This section is written and
pushed before any P10 code exists. Sections 2 to 20 are unchanged.

**What was seen before this section.** Only a copy of `screens.json` (2,152 coins, 2026-11-24, SHA-1 `ee62cae5`) was
read, for its field layout and the number of flags per coin under the definitions below. No shadow, return, exit, price
or account figure was opened. The counts on that copy: 158 coins unknown, 1 tripping the can't-sell block, 1,120 with
no flag, 308 with one or two warn-level flags and no danger flag, 13 with three or more warn-level flags and no danger
flag, and 552 with at least one danger flag.

**How the screen stores a finding (desk/meme.py `screen`, desk/memerules.py).** Each coin's latest screen in
`screens.json` holds `verdict` and `why` (the plain check), `strict` and `strict_why` (the strict check, section 6) and a
slim `report`. For Solana the report keeps RugCheck's `score_normalised` and every RugCheck risk as `{name, level}`;
for BSC, Base and Ethereum it keeps GoPlus's `is_honeypot`, `buy_tax`, `sell_tax`, `cannot_sell_all`,
`is_open_source`, `holder_count`, `owner_percent` and `creator_percent`. GoPlus owner powers and holder shares
are only kept as the strict check's reasons.

**The flags, exactly.** A flag is one entry of the lists below, counted on the coin's screen as `screens.json` holds it
at the decision (the same screen P0's shadow records).
- **Known screen.** `verdict` is `pass` or `fail` **and** `strict` is `pass` or `fail`. Anything else (`unknown`,
  missing, not screened yet), or a Solana risk whose `level` is neither `warn` nor `danger`, makes the screen
  **unknown, and an unknown screen buys in none of the four lines below.**
- **Danger-level flags.** Solana: each RugCheck risk with `level == "danger"`, plus one flag when `score_normalised` is
  above 30 (the plain check's "RugCheck risk N/100" reason). BSC, Base, Ethereum: each reason in the plain check's `why`
  (honeypot, buy tax above 10 %, sell tax above 10 %, cannot sell all, contract not open source).
- **Warn-level flags.** Solana: each RugCheck risk with `level == "warn"`, plus each reason in `strict_why` (top 10
  holders above 30 %, creator above 5 %, traded pool locked under 90 %). BSC, Base, Ethereum: each reason in `strict_why`
  (creator and owner above 5 %, top 10 holders above 30 %, each owner power when ownership is not renounced, creator
  made a honeypot before, UniV2 LP locked under 90 %). A RugCheck holder warning and a strict holder reason are two
  flags (two sources), and each list entry counts once.
- **Not flags.** The research filters R1 to R3 (section 6), a RugCheck score of 30 or less, and the screen's optional
  `pilot` diagnostics.
- **Can't-sell block.** The Terminal's `cant_sell` (desk/memeterminal.py as of this commit: freeze authority, honeypot
  in any risk name or reason or GoPlus `is_honeypot` 1, Token-2022 permanent delegate, transfer hook or non-transferable,
  a sell tax or transfer fee above 10 % or of unreadable size). A coin it blocks buys in none of the four lines.

**Entry (P10, `yellow`).** Exactly P0's decision (section 3): hour volume >= $20k, one decision point per coin every 15
minutes, the same fill (the snapshot price at the decision), the same guards (no buy of a coin with no price or whose
pool already reports under $1,000, none while that coin's shadow in this line is open, none inside the 60-minute
cooldown after that line's last exit on the coin), on coins whose screen is known, has **0 danger-level flags and 1 or
2 warn-level flags**, and is not blocked by `cant_sell`. Such a coin always passes the plain check.

**Exits and cost.** Section 3's primary exits (stop -15 %, target +30 %, 4 hours, from the buy price before costs; stop
first when one sample or candle touches both; replayed from 5-minute candles after a gap, as section 4) and section 2's
cost (3.5 % round trip, half each side; 6 % on Ethereum as section 6; a pool under $1,000 or without a price is -100 %).
Shadows are net of the round-trip cost only; the practice account also pays price impact on each side (size / half the
pool's liquidity).

**Controls (shadow-only lines, the same decision, guards, exits, cost and clock).**
- (a) `yellow_clean`: P0 on coins with a known screen and **0 flags of any kind**, not blocked (the clean pass).
- (b) `yellow_heavy`: P0 on coins with **3 or more warn-level flags and 0 danger-level flags**, not blocked.
- (c) `yellow_danger`: P0 on coins with **at least one danger-level flag**, not blocked.
The four lines split every known, unblocked P0 decision point into disjoint groups. The comparison period starts at the
first shadow of any of the four lines; the four lines and buy-everything (`all`, P0 without the screen) are each counted
on entries at or after that time. Older P0 history is not used for the comparison. Control (b) may stay small (13
coins in the copy above); it and (c) are reported, not required.

**Practice account.** Its own $100 account (`yellow`), desk sizing (20 % of equity a position, at most 4 open, one
position per coin), P10's entries only, the exits and cost above. A shadow is recorded for every entry whether or not the
account can take it. The account is a readable balance; the pass bar is read on the shadows.

**Pass bar (section 5 plus section 8's slices), on P10's closed shadows.** At least 100 trades on at least 50 distinct
coins; mean and median net return above 0; mean above 0 without its 3 best trades; positive mean in at least 3 of 4
equal time slices of its own entries, with **at least 10 trades in every slice**; and a mean above **both** control (a)
and buy-everything (entries since the start above). The 95 % range of the mean, by whole coins, is reported. A pass earns
only a fresh forward test and a separate pre-registration; it changes no other rule.

**Earlier P0 shadows.** Closed `all` shadows from before the start are reported by the same four flag groups as
**exploratory description only, labelled so**: counts, mean, median and win rate per group. The screen used is the coin's
latest screen in a copy of `screens.json`, which is often later than the entry (later information), a stated limit. They
never change a number here and never count toward the pass bar.

**Running.** P10 and its controls add shadow lines to the desk scan, and their gap replays share the GeckoTerminal candle
budget with every other shadow. A P10 error is kept on its own record (`yellow_v1`) and never stops the scan, like P9.
The code deploys only after the D1 read (section 17, after 2026-11-30 07:24 UTC), together with the shadow replay-budget
change, so nothing here touches the D1 window.

**Changes.** Changing any number or definition in this section after a result is seen restarts the count and is logged
in docs/CHANGES.md.

### 21.1 Amendment, 2026-11-25 (after review, before any P10 forward data)

No P10 code has run on the desk: PR #35 is not merged or deployed, so no P10, `yellow_clean`, `yellow_heavy` or
`yellow_danger` shadow exists. **What was seen before this amendment:** the section 21 counts of flags per coin on the
`screens.json` copy, and the exploratory table of earlier P0 shadows by flag group (count, mean, median and win rate per
group, PR #35). The two fixes below come from how the flags are built (two of them measured the same thing twice), not
from those returns.

1. **The RugCheck score is no longer its own danger flag.** RugCheck builds `score_normalised` from the same risks, so
   counting a score above 30 beside them counted those risks twice. It now counts as **one danger flag only when the
   report has no risk list** (`risks` absent, null or empty) and the score is above 30. One consequence, stated now: a
   Solana coin whose score is above 30 but whose risks are all `warn` fails the plain check (section 3) yet can be a
   P10 coin. Section 21's sentence "Such a coin always passes the plain check" is withdrawn. P10's practice account buys
   on P10's own decision; it does not also require the plain check.
2. **One warn flag per topic.** Warn-level findings are grouped into topics, and each topic present counts as **one**
   warn flag, however many findings or sources name it:
   - **Holder concentration:** the RugCheck warn risks `High holder concentration`, `Single holder ownership`,
     `Top 10 holders high ownership`, `High ownership` and `High holder correlation`, and the strict reasons
     "top 10 holders N%", "creator holds N%" (Solana) and "creator and owner hold N%" (EVM).
   - **LP lock:** the RugCheck warn risk `Large Amount of LP Unlocked`, and the strict reasons "pool N% locked"
     (Solana) and "LP N% locked" (EVM).
   - **Every other RugCheck warn risk:** one topic per risk name (for example `Low Liquidity`, `Copycat token`,
     `Mutable metadata`, `Low amount of LP Providers`, `High market cap per holder`, `Fee config enabled`).
   - **Every other strict reason:** one topic per reason text with its numbers removed (each EVM owner power on its
     own, and "creator made a honeypot before").
   The four groups are then 0 topics (clean, with 0 danger flags), 1 or 2 topics (P10), 3 or more topics (control b),
   and any danger flag (control c). Danger flags are unchanged otherwise: each RugCheck `danger` risk, and on BSC, Base
   and Ethereum each plain-check reason.
3. **The screen at the decision.** P10 and its three controls read the coin's screen as it is stored in `screens.json`
   at the decision time (the screen the desk's run holds when it decides), never a later one. Each P10-family shadow
   records its danger and warn-topic counts at entry, so the groups can be re-checked from the shadows alone. (The
   exploratory table above used each coin's latest screen; that was a limit of a description, not of the rule.)
4. **Coins that move, counts only** (the same 2,152-coin copy, SHA-1 `ee62cae5`, original section 21 against 21.1):
   - 14 move from danger to P10, and 2 from danger to control b. All 16 had a score above 30 as their only danger flag.
   - 5 move from control b to P10, because holder findings now count once.
   - No other coin moves. Clean stays 1,120, unknown 158 and blocked 1.
   - Groups under 21.1: P10 327 (was 308), control b 10 (was 13), control c 536 (was 552).
   - The LP-lock topic moves no coin on this copy, because `Large Amount of LP Unlocked` appears only at `danger` level there.

Nothing else in section 21 changes: entry, guards, exits, cost, controls, comparison period, pass bar and running are as
written. Changing a number or definition after a P10 result is seen restarts the count (docs/CHANGES.md).

### 21.2 Note, 2026-12-01: network outage (no rule change)

During the 2026-12-01 network outage (06:29 to 11:10 UTC; see 4.1), no P10 shadow opened, either for P10 or for its
controls. Two were replayed from candles (both stops: `yellow` and `yellow_clean`), and 11 closed on the time limit at
in-gap passes. Signals the desk did not see stay unseen. Nothing in sections 21 and 21.1 changes.

## 22. Rule P11: attention, P0's entries on boosted coins that many distinct wallets are buying (pre-registered 2026-11-25, before any P11 code and before any outcome was looked at)

*Record: this section's original pre-registration commit was `f7db2c0` (author time 2026-11-25 04:00:47 UTC, pushed before any P11 code); on 2026-11-30 it was rebased onto windows-desk as `030000b`, text unchanged.*

**Question.** Do P0's own entries do better on coins that are being **paid to be promoted** on DexScreener and are bought
by many distinct wallets at the same time than buying everything, or than the same rule with DexScreener's raw buy count
in place of distinct buyers? Paper only. No wallet, key-signing or order path. "No edge" is an allowed and the likely
answer (section 0). This section is written and pushed before any P11 code exists. Sections 2 to 21 are unchanged.

**What this tests, plainly.** The attention signal is DexScreener's `boosts.active` on the coin's pair. A boost is
**paid promotion**: someone bought it. This rule tests paid promotion together with distinct buyers. It does **not**
test organic attention or page views. DexScreener's documented API (docs.dexscreener.com, read 2026-11-25) has no page
views, no trending rank and no trending score; its docs say page visitors feed a "Trending Score" used only on the website
and app. No scraper is used, and none may be added under this section.

**What was seen before this section (counts only, no price change, return, exit or account figure).** Two one-hour
read-only probes on 2026-11-25 over the desk's 250 tracked Solana coins:
- DexScreener, 979 coin-time points (one per coin every 15 minutes): m5 buys median 0, p90 17, p95 82, p99 755; 9.2 %
  of points had m5 buys >= 20; `boosts.active` > 0 on 9.0 %; 22 % of the m5-buys->=20 points were boosted.
- Helius, 285 pool reads (68 on coins with m5 buys >= 20, and one sweep of every coin): distinct buyers per 15 minutes
  on the m5-buys->=20 coins p25 22, median 107, p75 228, p90 293; rank correlation with m5 buys 0.39.
- The 68 m5-buys->=20 reads again, with the same end times, cut to the last 300 transactions (the frozen read below),
  to set N and N_b: 53 of the 68 reads returned the full 300 (median covered time 209 seconds); bpm p25 3.0, median 11.0, p75 34.66, p90 72.5; DexScreener m5 buys at the same points p25 50, median 136, p75 370, p90 571; bot-like wallets 5.3 % of buying wallets. Pool kinds: PumpSwap 53, pump.fun 8, Meteora 4 (5.9 %), Raydium 2, Orca 1. The rerun file `rerun300.jsonl` has SHA-1 `c1406ab6`.
About 14,360 Helius credits were spent on these probes, all from the main key's 20,000-credit study cap.

### 22.A Definitions

- **Decision.** Exactly P0's decision (section 3): hour volume >= $20k, one decision point per coin every 15 minutes,
  the same fill (the snapshot price at the decision), the same guards (no buy of a coin with no price or whose pool
  already reports under $1,000, none while that coin's shadow in this line is open, none inside the 60-minute cooldown
  after that line's last exit on the coin). Solana only.
- **Busy.** The coin's DexScreener snapshot at the decision has `txns.m5.buys` >= **20**.
- **Pool kind.** The tracked pool's DexScreener `dexId` at the decision is `pumpfun` or `pumpswap`. Meteora was 5.9 % of the rerun reads, under section 22's 10 % line, so P11 and its controls (b) and (c) are restricted to these two kinds; Meteora, Raydium, Orca and every other kind buy in none of them. (a) is P0 as is.
- **Boosted.** The snapshot's `boosts.active` > 0. **Not boosted**: `boosts.active` is 0 or missing.
- **Decision round.** `floor(decision time / 900)`, the UTC quarter hour the decision falls in.
- **Control (c) sample.** A busy, not-boosted coin is sampled in a round when
  `random.Random("22:%d:%s" % (round, coin key)).random() < 0.15` (coin key = `solana:<mint>`). The seed is fixed by
  22, the round and the coin, so every draw can be re-made from the record. About 15 % of such coins are read each round.
- **The read (Helius).** One `getTransactionsForAddress` call on the coin's tracked pool: `transactionDetails: "full"`,
  `sortOrder: "desc"`, `limit: 300`, `encoding: "json"`, `maxSupportedTransactionVersion: 1`, filters
  `blockTime >= decision - 900` and `< decision`, `status: "succeeded"`. At most 300 transactions, no further page.
- **A buy.** In one successful transaction, a signer whose balance of the coin rises while the summed balance of the
  coin held by non-signers (the pool or its vault) falls. Any quote token counts, not only SOL. A sell is the reverse.
- **Excluded wallets.** The pool; the coin's **creator** (the fee payer of the mint's earliest transaction, one
  `getTransactionsForAddress` call on the mint, `sortOrder: "asc"`, `limit: 1`, cached per coin); and **bot-like**
  wallets in the read: more than 5 buys and sells of this coin, or a buy and a sell in the same slot.
- **Covered time.** 900 seconds when the read returns fewer than 300 transactions; otherwise
  `max(60, decision time - oldest block time in the read)`.
- **Buyers per covered minute (bpm).** Distinct buying wallets after the exclusions, times 60, divided by the covered time
  in seconds.
- **N = 34.66** buyers per covered minute: the 75th percentile of bpm over the 68 rerun reads above (all pool kinds;
  nearest rank: the value at 0-based index 51 = floor(0.75 x 68) of the sorted values, 34.6602), frozen here.
- **N_b = 370** m5 buys: the 75th percentile of DexScreener m5 buys at the same 68 decision points (the same
  nearest rank, index 51), frozen here (control b).

### 22.B Lines (shadow lines, the same decision, guards, exits, cost and clock)

- **P11 `attention`:** P0's decision on a busy, boosted coin on a pump.fun or PumpSwap pool with **bpm >= N**.
- **(a) `attention_all`, comparator:** P0 (`all`, no screen) entries at or after the start below. Must beat.
- **(b) `attention_count`:** P0's decision on a busy, boosted coin on a pump.fun or PumpSwap pool with DexScreener **m5 buys >= N_b**
  (no Helius read). Tests whether distinct buyers add anything over the raw buy count. Must beat.
- **(c) `attention_crowd`:** P0's decision on a busy, **not-boosted**, sampled coin on a pump.fun or PumpSwap pool with **bpm >= N**.
  Crowd without the paid signal. Reported, not required.

A coin can be in P11 and (b) at once. Each P11-family shadow records at entry: `boosts.active`, m5 buys, the read's
transaction count, covered seconds, buyers, bot-like wallets, bpm, the round, and whether the coin was sampled.

**Reads are made only when they can matter:** a busy boosted coin on a pump.fun or PumpSwap pool at a P0 decision (for P11) when P11 has no
open shadow and no cooldown on it, and a busy, not-boosted, sampled coin (for c) under the same test for (c). (b) never
reads.

**Exits and cost.** Section 3's primary exits (stop -15 %, target +30 %, 4 hours, from the buy price before costs; stop
first when one sample or candle touches both; replayed from 5-minute candles after a gap, as section 4) and section 2's
cost (3.5 % round trip, half each side; a pool under $1,000 or without a price is -100 %). Shadows are net of the
round-trip cost only; the practice account also pays price impact on each side.

**The start.** The comparison period starts at the first shadow of any of P11, (b) or (c). Every line, and (a), is
counted on entries at or after it. Older P0 history is not used.

### 22.C Practice account

Its own $100 account (`attention`), desk sizing (20 % of equity a position, at most 4 open, one position per coin),
P11's entries only, gated by the plain safety screen (section 3, `pass`) like the other practice books. A shadow is
recorded for every entry whether or not the account can take it. The pass bar is read on the shadows.

### 22.D Pass bar (section 5 plus section 8's slices), on P11's closed shadows

At least 100 trades on at least 50 distinct coins; mean and median net return above 0; mean above 0 without its 3 best
trades; positive mean in at least 3 of 4 equal time slices of its own entries, with at least 10 trades in every slice;
and a mean above **both** (a) and (b). The 95 % range of the mean, by whole coins, is reported. A pass earns only a fresh
forward test and a separate pre-registration; it changes no other rule.

### 22.E Helius budget and running

- **Own key, own cap.** P11 reads only with its own key file (`C:\Trading\secrets\helius-p11.key`), never the C1/C2
  key. Its cap is **30,000 credits a UTC day**, a hard stop: a read is not sent when the day's credits plus 40 would pass
  30,000. Credits are counted as Helius bills them (full mode: 10 per 100 transactions returned, rounded up, minimum 10;
  failed calls free). Every read is logged (`attention_reads.jsonl`: time, coin, round, reason, transactions, credits,
  the day's total, buyers, bot-like, covered seconds, bpm). Coins that needed a read but met the cap are counted per day
  and shown; they buy in neither P11 nor (c), a stated bias on capped days.
- **Off by default.** Setting `meme_attention` is off and no P11-family line can fire while it is off or the key file is
  missing. It starts only after the user's Helius plan decision (2026-12-01) and after the D1 read (section 17, after
  2026-11-30 07:24 UTC); the code deploys only after the D1 read.
- **Guarded.** A read uses a 15-second timeout, at most one request a second, and no retry inside the scan. A P11 error
  is kept on its own record (`attention_v1`) and never stops the scan, like P9 and P10. A failed read means no P11 or (c)
  decision for that coin at that point.

### 22.F Limits, stated now

- **Fresh-wallet bundlers can fake uniqueness.** One coin in the probe had 296 buyers in 15 minutes and none bot-like.
  Many new wallets funded by one source look like many buyers here; this section does not trace funding.
- **Meteora pools parse poorly.** Their swaps often move balances through accounts this buy definition does not see (in
  the probe one Meteora pool gave 3 buys from 299 transactions). They were 5.9 % of the rerun reads, so P11 is restricted to pump.fun and PumpSwap pools (22.A) and Meteora's parsing does not enter any line. The restriction also drops the few Raydium and Orca pools (3 of 68). On PumpSwap and pump.fun only, the same p75 would have been 36.92; N stays 34.66 as frozen from all 68.
- **Paid promotion is not views.** See above. A result here says nothing about organic attention.
- **The 300-transaction read** covers less than 15 minutes on busy pools; bpm corrects for the covered time but a short
  burst can dominate it.
- **The (c) sample is small** (about 15 % of busy not-boosted coins); it is reported, not required.

**Changes.** Changing any number or definition in this section after a result is seen restarts the count and is logged
in docs/CHANGES.md.

## 23. Retired lines (2026-12-01; no number in sections 2 to 22 changes)

The owner retired the lines below on 2026-12-01. A line is retired when the 95 % upper bound of its mean, resampling
whole coins (section 6), is below 0, or when it reached its trade floor (100 trades on 50 coins) and failed its pass
bar. From the deploy of this change, a retired line opens **no new shadow and no new practice buy**. Shadows and
positions already open close on their own exits. Nothing is deleted: `shadows.jsonl`, the books and their seasons stay
as they are. The Memecoins tab marks each card "Retired 2026-12-01". The code is `RETIRED` in `desk/meme.py`.

**Not retired.** P0 `all` is the control for P9, P10, P11, L1, R4 (as P0r) and D1. It never retires. The P0-built
comparators also stay: `quick_control`, `quick_all`, `yellow_all` and `attention_all`. So do P10 and P11 with their own
controls (`yellow_clean`, `yellow_heavy`, `yellow_danger`, `attention_count`, `attention_crowd`). No P1 to P9 line was
the control of another running study.

**Main practice account.** Before this change, `meme_policy` was `careful`, which buys only on P1 to P6 signals. With
those retired it would buy nothing, so the main account now trades **P10 `yellow`**. `yellow` is a new allowed value
and the default; the main account uses P10's own gate (section 21.1). The live setting is changed once, on the
dashboard, after the deploy, and the journal logs the old and new value. The main account is not refilled: its
careful-era trades stay in its season, and positions still open close on their exits.

**Final numbers.** The source is closed shadows in `data/accounts/meme/shadows.jsonl` up to **2026-12-01 16:51 UTC**,
net of cost, on the full line (any screen), read with `meme.stats()`. "Screen hi" is the upper bound of the `+screen`
line, which the rule's practice account traded. careful is read on its practice book, seasons 1 to 3. Every line had
0 of 4 slices positive.

| Line | First shadow (UTC) | n | Coins | Mean % | Median % | 95 % range of mean | Screen hi | Floor | Reason |
|---|---|---|---|---|---|---|---|---|---|
| P1 `hype` | 11-20 21:40 | 307 | 168 | -4.30 | -7.18 | -6.49 to -2.08 | -2.24 | met | bound below 0; met floor, failed |
| P2 `breakout` | 11-20 20:30 | 312 | 128 | -4.21 | -4.95 | -5.99 to -2.44 | -3.47 | met | bound below 0; met floor, failed |
| P3 `calm_aged` | 11-20 22:25 | 105 | 34 | -9.15 | -18.14 | -16.25 to -4.40 | -3.91 | not met | bound below 0 |
| P4 `dip_aged` | 11-20 20:24 | 163 | 62 | -6.73 | -18.24 | -11.46 to -3.55 | -3.76 | met | bound below 0; met floor, failed |
| P5 `aged_liquid` | 11-21 17:35 | 16 | 8 | -5.57 | -4.55 | -8.87 to -3.05 | -2.56 | not met | bound below 0 (8 coins: a thin bound) |
| P6 `news` | 11-20 20:24 | 567 | 70 | -3.97 | -4.18 | -4.58 to -3.22 | -3.02 | met | bound below 0; met floor, failed |
| careful (book) | 11-20 | 162 | 48 | -6.30 | -6.78 | -8.82 to -4.44 | n/a | not met | bound below 0; its rules P1 to P6 are retired |
| P7 `migration` | none | 0 | 0 | n/a | n/a | n/a | n/a | not met | never fired (owner: "never fired; see the G1 draft") |
| P7b `migration_base` | 11-22 00:43 | 9 | 9 | +1.76 | +24.90 | -15.22 to +19.87 | +24.90 | not met | P7's control only; retired with P7 |
| P8 `moonshot` | 11-21 07:30 | 78 | 61 | -12.51 | -28.60 | -21.96 to -0.99 | -0.99 | not met | bound below 0 |
| P8b `moonshot_base` | 11-21 06:00 | 503 | 240 | -14.03 | -28.80 | -17.57 to -10.12 | -10.12 | met | P8's control only; retired with P8 |
| P9 `quick` | 11-22 22:36 | 3,751 | 1,442 | -7.00 | -6.15 | -7.56 to -6.52 | -6.52 | met | bound below 0; met floor, failed |
| P0 `all` (stays) | 11-20 20:24 | 4,656 | 2,215 | -9.70 | -18.29 | -10.49 to -8.88 | -8.88 | met | control, never retired |

P7's log up to the same time held 655 graduate decisions, 276 missed graduates and 13 retries. P7 said buy 0 times,
P7b 9 times (9 fills). Graduate decisions are still written to `migrations.jsonl` with an empty `yes`, and P8's to
`moonshots.jsonl`, so attrition and the rug memory keep their inputs. Only shadows and buys stop.

A retired line comes back only with a new pre-registered section and a fresh count.

## 24. CF1: filtered consensus, a paper rule on C1's [COPY NOW] signals (pre-registered 2026-12-01, before any CF1 code and before any replay)

**Question.** When five C1 wallets first-buy one coin within 10 minutes (the `[COPY NOW]` consensus of 19.9), does a
paper entry that skips young pools, coins a calling wallet is already selling, coins whose creator has a rug record,
coins the can't-sell check blocks and thin pools do better than entering every such signal? Paper only. No wallet, key,
signing or order path. "No edge" is an allowed and the likely answer (section 0). This section is written and pushed
before any CF1 code exists and before any replay. Sections 2 to 22 are unchanged. Nothing in 19 (C1's frozen lists,
copy rules, controls or pass bar) and nothing in the paper follower (`follow.py`, its fast path and its files) changes;
CF1 only reads what they write.

**How the filter values were chosen (stated plainly).** The five filters and their values were chosen by the owner
**after seeing two bad [COPY NOW] calls, TOR and NAME**. They were not fitted on any other data and have not been
tested on any record. They are **frozen now, untested**. Before this section the author saw only line counts
(`calls.jsonl` 1,680 lines, `now-pushes.jsonl` 7 lines on 2026-12-01), no price, liquidity, return or outcome.

### 24.A Definitions

- **Signal.** A coin reaches C1 consensus: 5 distinct C1 wallets first-buy it within 10 minutes of each other (chain
  time), the `[COPY NOW]` rule of 19.9 exactly (`fastpath.Consensus`, N = 5, window 600 s, then quiet on that coin for
  24 h). CF1 recomputes it from `C:\Trading\research\copy\calls.jsonl` alone: the rows with arm C1 and `first_buy` true,
  fed to the same `Consensus` class in the file's line order, with t = `t_chain` (else `t_push`). The signal's members
  are the wallets of the group; the **signal time** is `t_push` of the call row that completes the group (when the
  `[COPY NOW]` goes out).
- **The start.** The count starts at the first signal whose time is at or after CF1's first start. Calls before it only
  rebuild the consensus memory; they are never traded. CF1 makes no replay of past signals.
- **Missed signal.** A signal CF1 first reads more than 120 s after its signal time (CF1 down, a restart) is logged as
  missed in every line and never entered later (as 19.1 item 8).
- **The entry read.** The first DexScreener read (`/tokens/v1/solana/{mint}`, the pair with the most liquidity) made at
  least **3 s** after the signal time. It gives the price, liquidity (USD) and the pair's `pairCreatedAt`. The filters
  are judged at this read: it is the first data available after the signal. No price or no liquidity figure on any read
  in the 60 s after the signal: **no entry in any line** (logged `no_price`, counted).

### 24.B The filters (CF1 enters only if all pass; each is recorded for every signal)

1. **age:** the pool is at least **30 minutes** old: signal time - `pairCreatedAt` >= 1,800 s. No `pairCreatedAt`: fails.
2. **no_seller:** no member wallet has a SELL call on this coin in `calls.jsonl` written before the signal's completing
   row (file order).
3. **no_rug:** the coin's creator has no record in the desk's rug ledger (`ruggers.jsonl`, types pulled, crash or
   rugcheck; `creators.mark`, this coin left out), read at the signal. The creator comes from the local creator cache
   (`creators.Creators(None).cached`, no network); if it is not cached, from the `creator_rugs` counts the fast path
   wrote on the members' call rows (any member with a rug count fails). A creator unknown both ways has no record and
   passes (as the 🔴 tier treats it); the count of such signals is reported.
4. **can_sell:** the can't-sell check (19.B) is not blocked. CF1 reads the paper follower's cached answer
   (`state.json` `mint_checks`, read only, never written); when it has none, CF1 makes one RugCheck summary read
   (`common.rugcheck_blocks`; no Helius). Any reason = blocked = fails. **Unknown** (neither answers) also fails, as the
   paper copy and the 🔴 tier treat it, and is counted apart from blocked.
5. **liquidity:** at least **$5,000** at the entry read.

### 24.C Lines (the same signals, the same entry read, the same clock)

- **CF1 `cf1`:** signals that pass all five filters.
- **(a) `unfiltered`:** every signal. Must beat.
- **(b) `age_only`:** signals that pass filter 1 alone. Reported, not required.

For every signal the log records each filter's pass or fail and its value, so the report gives how many signals each
filter removed (alone, and as the first failing filter in the order above), why (the reason per signal), and how many
each line kept.

### 24.D Entry, cost, exits

- **Entry:** the entry read's `priceUsd`, size **$20** paper. Fill = price x (1 + 0.0175 + 20 / (liquidity / 2)): the
  desk cost (3.5 % round trip, half each side, section 2) plus price impact (size / half the liquidity).
- **Sampling:** every open position is read on DexScreener every **20 s** (all open coins in one batched read), at most
  **10 DexScreener calls a minute** in all. CF1 never makes a Helius call.
- **Exits**, judged on each sample's `priceUsd` against the entry price before costs, the first that holds:
  - **dead pool, -100 %:** a sample with liquidity under $1,000 (section 2), or no price for 10 minutes in a row, or
    no price at the time limit and for 2 minutes after it;
  - **liquidity drop:** liquidity under **half** the entry read's liquidity: sold at that sample;
  - **stop -15 %** and **target +30 %**: sold at the sample that crosses (at that sample's price, not the level, so a
    gap fills at the gap);
  - **time:** 60 minutes after the entry: sold at the first sample at or after it.
- **Sell fill** = price x (1 - 0.0175 - value / (liquidity / 2)), floored at 0; value = $20 x price / entry price.
  Net = sell value / 20 - 1. One signal gives one outcome, shared by every line that keeps it.

### 24.E Pass bar (section 5 style), on CF1's closed trades

Formal looks at **100, 200, 300 and 400** closed CF1 trades (the first N by entry time), **at most 4 looks**; each
writes `look-N.json` and refuses a second run. A live readout is descriptive only. CF1 passes at a look if all hold:
1. at least **100** trades on at least **50** distinct coins;
2. mean and median net above 0;
3. mean above 0 without its **best 3** trades;
4. mean positive in at least **3 of 4** equal time slices of the look's entry-time range (a slice with no trade is not
   positive);
5. it beats (a): gain = CF1 mean - (a) mean, over the signals entered up to the look's last CF1 entry; a bootstrap that
   resamples **whole coins** (every trade of a coin in both lines together), **10,000** resamples, seed 24; the **2.5th
   percentile** (the lower end of the 95 % range) is above 0. Four looks at this bound are not corrected for
   multiplicity; that is stated, not fixed.
No pass by the 400 look is a fail. A pass is a lead only: it earns a fresh pre-registration and changes no other rule.

### 24.F Running

- `research/copy/cf1.py`, its own task **CF1** from a pinned clone `C:\Trading\cf1\repo`, logs in
  `C:\Trading\research\cf1\` (append-only, atomic). It reads `calls.jsonl`, the follower's `state.json`, the creator
  cache and the rug ledger, and writes nothing outside its own folder.
- A card on the Memecoins tab (read-only endpoint). Telegram `[CF1]` lines on entries only, **off by default**, on only
  when the owner turns it on; display only, never scoring.
- It starts only after the owner approves the PR.

### 24.G Limits, stated now

- **Values picked from two calls.** The filters come from two bad outcomes; the forward record is their only test.
- **Few signals.** About 7 `[COPY NOW]` pushes in the first day at N = 5, and 19.9 found most 1-SOL coins had under
  $5k of DexScreener liquidity, so CF1 may take months to reach 100 trades, or never.
- **20-second samples** miss moves between them; a stop or target can fill well past its level.
- **The consensus is recomputed** from `calls.jsonl`; across a follower restart the live push can differ from it (the
  live class forgets its in-memory buys). CF1's own recomputation is the rule.
- **The pool can change** (the pair with the most liquidity, as 19.B); a migration mid-trade switches pools.

**Changes.** Changing any number or definition in this section after a result is seen restarts the count and is logged
in docs/CHANGES.md.

### 24.1 Amendment, 2026-12-01 (in review of PR #64, before CF1 has started and before any CF1 data exists)

1. **Bootstrap bound at alpha / 4.** 24.E item 5 now uses the **0.625th percentile** (alpha 0.025 split over the 4 looks,
   0.025 / 4 = 0.00625), not the 2.5th, at each of the 4 looks, as C1 splits its alpha (19.D). Everything else in item 5
   (whole coins, 10,000 resamples, seed 24) is unchanged. The line in 24.E that the four looks are not corrected for
   multiplicity no longer holds.
2. **A price with no liquidity is a missing price.** A DexScreener read that has a price but no liquidity figure counts
   as **no price**, everywhere in 24.A and 24.D: it is not an entry read, and for an open position it is a missing sample
   (it counts toward the 10-minute and the time-limit dead-pool rules). Without a liquidity figure neither the fill nor
   the price impact can be priced.
3. **Section 23 is reserved for C1b** (on hold). It is not written; the number is kept free for it.

Nothing else in section 24 changes.

### 24.2 Note, 2026-12-01 (before CF1 has started and before any CF1 data exists; numbering only)

Item 3 of 24.1 is void. Section 23 was already used on windows-desk by the retired-lines record (PR #62, "23. Retired
lines"), merged before this section. **Section 25 is reserved for C1b** (on hold) instead. Nothing else in 24 or 24.1
changes.

## 26. S1: a daily wallet-candidate scan on a second provider, Chainstack (pre-registered 2026-12-02, before any code, any Chainstack call and any scan data)

**Why.** Section 19.A found its wallets once, on Helius, over a fixed dev window. This section runs the **same discovery rules every
day** on a **second provider** (Chainstack, free Developer plan) so that a stream of wallet candidates builds up without touching
the Helius allowance that the live C1 follower needs. **Candidates only.** Nothing follows, copies, alerts on or trades a candidate,
the scan has no order path, and **no Helius call is made at all** (not the follower's key, not the research key). The candidate list is
**input for a later, separately pre-registered C2 or C1r study. It is never a result**, and no claim of edge is made from it. Section 0
applies. This section changes no running rule: P0, the safety screen and the section 2 cost and section 3 exits are untouched.

**Isolation.** Code in `research/scan/`, run from its own pinned clone `C:\Trading\scan\repo` (never the live desk folder), by its own
scheduled task, in its own folder `C:\Trading\research\scan\` with its own lock (`scan.lock`: one run at a time; a second start exits
at once). Desk files are read only through `desk.memeseasons.read_shared` (a handle that shares read, write and delete, closed at once):
`data\accounts\meme\discoveries.jsonl` in the live folder, read only.

**Secrets.** The endpoint is read at run time from `C:\Trading\secrets\chainstack.url`. The URL, its host and its path token are never
committed, printed or logged; every error, log line and output passes through a mask that replaces them with `***`.

**What was seen before this section.** Chainstack's public docs (request units, limits, Solana method scope), our own provider notes
(`RPC-PROVIDERS.md`), and the code and field names of `research/copy/discover.py`. **No Chainstack call has been made. No price path,
wallet, swap or transaction of any coin was looked at for this section.**

**T26.** The author time of the commit that adds this section's heading to docs/MEME.md (read from git). The code, the tests and every
scan output come after T26.

### 26.A Rules (section 19.A exactly, applied one day at a time)

Everything in 19.A and its amendments 19.1 and 19.2 holds unchanged: the **runner** (a 5-minute GeckoTerminal close of at least 2.0 x the
first-sighting `px` within 24 h of first sighting, closes not highs; `t_run` = open of the first close of at least 1.25 x `p0`), the
**swap, buy and sell** definition, the **early buyers** (a buy of the mint in `[t_c, t_c + 30 min)` or in `[max(t_c, t_run - 6 h), t_run)`,
with `t_c = ts0 - 3600 x age_h`), the **five exclusions in the same order** (1 creator and dev: RugCheck `creator` plus the fee payer of the
mint's earliest transaction; 2 bots and MEV: more than 20 swaps in 60 s, or a same-slot sandwich on 2 or more slots; 3 heavy: more than 50
swaps of one mint in one UTC day; 4 exchange: 10,000 or more signatures in the history window; 5 not niche: the top 100 early buyers by SOL
spent on early buys), the **score** (early on **at least 5 distinct runners** and **positive realized P&L** over the wallet's own swaps,
average-cost basis in SOL, fees inside the SOL amounts, unsold tokens count nothing) and the too-active rule of 19.1 (more than 3,000
successful transactions in the history window: not scored). The functions of `research/copy/discover.py` and `research/copy/common.py` are
reused, not rewritten.

**What differs from 19.A, and only this** (each forced by the daily form or the budget, none by a result):

1. **One day at a time.** On scan day `D` (a UTC date) the coins processed are those whose 24 h window **ended on `D`**: first sighting
   `ts0` with `D 00:00 <= ts0 + 24 h < D+1 00:00` UTC, `chain == "solana"`, with a pool and a price. A day is scanned after `D+1` has
   begun, so every window is complete. There is **no backfill**: the first real day is the first day after the review of this section,
   and days not scanned are not filled in later.
2. **Cumulative ledger.** Early buys, runner counts and SOL spent accumulate in a local database over all real scan days (a runner counts
   once, on the day it is processed). "At least 5 distinct runners", exclusion 5 (top 100 by early SOL) and the score are read from the
   whole ledger each day. A wallet is listed on every day its ledger meets all of the above.
3. **History window.** A candidate's swaps are read from `D0` (the `ts` of the earliest line of `discoveries.jsonl`, 19.A's dev-window
   start) to the time of the scan. Histories are cached and extended, never re-read from the start.
4. **Per-window cap.** At most the earliest **2,000** successful transactions per runner, per address (mint, pool) and early window (19.1
   had 10,000). A truncated window is counted. A runner whose address history cannot be paged back to its earliest early window within 300
   pages (1,000 signatures a page) per address is dropped and counted.
5. **No controls, no frozen top 30.** There is no random control list and no `WALLETS-` file. Output is 26.D.

### 26.B Methods and data

Chainstack JSON-RPC, **`getSignaturesForAddress` and `getTransaction` only** (jsonParsed, `maxSupportedTransactionVersion` as in
`common.TX_VERSION`), plus one `getFirstAvailableBlock` a run to classify billing. Signatures are paged backwards from the newest (1,000 a
page, `before`), filtered by `blockTime` and by `err == null`; only those inside a window are fetched with `getTransaction`. Candles:
GeckoTerminal, **at most 6 calls a minute** from this process (the IP is shared with other studies), one process, results cached. Coin
creator: RugCheck `tokens/{mint}/report`, about 1 a second. DexScreener is not called.

### 26.C Budget (the numbers are the rule)

- **At most 60,000 Chainstack request units (RU) a day** (3,000,000 a month are free; 30 x 60,000 = 1.8M, a 40 % margin) and **at most 4
  requests a second** (the Developer plan allows 5 on Solana mainnet).
- **Units by Chainstack's docs** (docs.chainstack.com/docs/request-units, read 2026-12-02): `getSignaturesForAddress` 2 RU always;
  `getFirstAvailableBlock` 2 RU; `getTransaction` 1 RU when its slot is at or above `firstAvailable + 5,000`, else 2 RU. Every request
  sent is counted, failed ones too. A `getTransaction` is booked at 2 RU (the upper bound) before it is sent and at the docs figure after
  the answer. **A call that could take the day past 60,000 is not sent**; the run ends for the day there.
- **Order is outcome-blind:** coins are processed in the order of SHA-256 of the mint address (hex, ascending), as in 19.1. Phase 1 (candles,
  no RU) covers all coins of the day. Phase 2 (early buyers of runners) may use at most **45,000** RU. Phase 3 (candidate histories; wallets in
  the order of SHA-256 of the address) gets the rest of the 60,000. A coin that would use more than **6,000** RU in phase 2 is dropped and
  counted. A coin cut off by the cap is **skipped and counted**; its partial reads are discarded and nothing partial enters the ledger.
- **Provider trouble:** a 429 or a server error is retried after 1, 2, 4 and 8 s; a call that still fails after that counts as one failure,
  and three failed calls in a row end the run for the day, counted as `provider_stop` (not as the cap).
- **Logged:** calls and units per call type (for `getTransaction`, at 1 RU and at 2 RU), units per phase, and for the day: coins, with and
  without candles, runners, drops (per-coin cap, history too long), skips by the day's cap, early buyers added, exclusions by kind,
  wallet histories read, truncated windows.

### 26.D Output (`C:\Trading\research\scan\`)

- `candidates-YYYY-MM-DD.jsonl`: one line per wallet that qualifies on that scan day: address, distinct runners, early buys, early SOL,
  realized SOL, swaps, swaps a day, share of closed mints in profit, first day it qualified, and its runner mints (all from the ledger).
  Written once, after the run ends, from the ledger; a run that stops at the cap still writes it.
- `summary-YYYY-MM-DD.json`: the 26.C log plus the day's ledger size.
- `scan.db` (the ledger), `cache/`, `scan.log` (masked), `dryrun/` (below). The scan deletes nothing.

### 26.E Running

1. **Code after this section.** Code in `research/scan/`, tests that make **no network call**, and `register_scan.ps1`. The first
   Chainstack call is made after the code is committed.
2. **One day by hand (dry run).** Scan day **2026-12-01** is run once by hand into `C:\Trading\research\scan\dryrun\` (its own ledger and
   files, **never part of the real series**). It is reported: units used by call type, coins in the day, runners, candidates, and whether a
   `getTransaction` and a `getSignaturesForAddress` call cost what the docs say (checked against the units Chainstack shows for the
   account if they can be read; if not, stated as unverified). With one day the 5-runner bar will usually not be reached; the report also
   gives the spread of runners per wallet, as description only.
3. **The task is not registered by the PR.** `register_scan.ps1` is written for a daily S4U task at **06:15 UTC** (01:15 or 02:15 New York,
   outside 09:00 to 12:00 ET all year) that scans the previous UTC day. It is registered only after review, by the user.

### 26.F Limits, stated now

The score of 19.A is a filter, not a test: with a few runners a day, some wallets will pass by luck, and exclusion 5 removes the biggest
early buyers by rule, not by merit. Candidates are picked by hindsight on coins that already ran. A later study must freeze a list and
judge it on **forward** data only, with its own pre-registration, and must treat every day scanned before that freeze as development data.
Chainstack's history depth is not known in advance (its docs give a retention floor near `firstAvailable`); a transaction it cannot
return is counted and the coin is dropped. The units are by the docs; 26.E item 2 checks them once. Any change to this section after a
result is seen is logged in docs/CHANGES.md and restarts the ledger.

### 26.1 Amendment, 2026-12-02 (before any scan candidate data exists): provider Alchemy, and a deliberate narrowing to fit its free plan

**Why.** The hand dry run of 26.E item 2 (scan day 2026-12-01, a tool test, 0 candidates, never part of the series) showed that the
Chainstack free plan answers HTTP 403 to `getSignaturesForAddress` and returns nothing for an old `getTransaction`, so 26.B cannot run
there. No candidate, no wallet and no scan result exists. A read-only probe of Alchemy's free endpoint showed that both methods answer
for data two days old. **What was seen before this amendment:** page counts, signature counts and block times of the pool address
of three runners of the dry-run day, and three `getTransaction` replies whose contents were not read. No wallet, swap or P&L was
looked at. Costed at the figures the user stated and the docs give, the full 26.A/26.B scheme needs about 2.5M to 7.5M
`getTransaction` calls a month, which is 100M to 300M CU against a free plan of about 30M CU, and above its throughput limit. So the
scan is narrowed **by cost, not by any result**. This section replaces what it names and nothing else. The section 0 rules, the
no-Helius rule, the secrets rule, the isolation of 26 and "candidates only, never a result" all stay.

**T26.1.** The author time of the commit that adds this heading (read from git). The code changes, the tests and every scan output
come after it.

**26.1.A Provider.** Alchemy (Solana mainnet, free plan). The endpoint is read at run time from `C:\Trading\secrets\alchemy.url`,
with the same mask as 26: never committed, printed or logged. **Chainstack is dropped:** no Chainstack call is made from this
amendment on, and `chainstack.url` is no longer read. Methods stay `getSignaturesForAddress` and `getTransaction` (jsonParsed,
`maxSupportedTransactionVersion` as in `common.TX_VERSION`), and nothing else (no `getFirstAvailableBlock`; no billing probe).

**26.1.B Budget (formulas of the dashboard's figures; no number is invented).** The figures are kept in
`C:\Trading\research\scan\cu.json`: `cu_sig` (CU of one `getSignaturesForAddress`), `cu_tx` (CU of one `getTransaction`), `monthly_free_cu`
`M`, and `cups` (the plan's CU per second), each with `verified` true or false. **A real (non-dry) run refuses to start unless all
four are `verified` true.** The dry run may use provisional figures and says so in its summary. Provisional values at the date of
this amendment (the user's figures and Alchemy's current docs table, which conflict with older copies of the same table, so they
are **unverified**): `cu_sig` 40, `cu_tx` 40, `M` 30,000,000, `cups` 300.
- **Day cap = 0.4 x M / 30** CU (400,000 CU at the provisional `M`). A call that could take the day past the cap is not sent; the
  run ends for the day there and counts what it skipped.
- **Pace: at most 0.5 x cups / max(`cu_sig`, `cu_tx`)** requests a second (3.75 at the provisional figures), one process.
- Phase 2 (early buyers of runners) may use at most **75 %** of the day cap; phase 3 (wallet histories) gets the rest of it.
  A coin that would use more than `30 x cu_sig + 500 x cu_tx` CU is dropped and counted (its 500 is the early window of 26.1.C,
  its 30 the page cap there).
- Provider trouble as in 26.C: 429 or server error retried after 1, 2, 4, 8 s; three failed calls in a row end the run
  (`provider_stop`). A 429 is **not** a reason to raise the pace.
- Logged: calls and CU per call type and phase (booked at the cu.json figures), plus, for the dry run, the CU the dashboard shows
  (read by the user), so the booked and the charged figures can be compared once.

**26.1.C Narrowing of 26.A (the only changes to 26.A, each forced by the budget).**
1. **Pool address only.** The mint's own history is never paged. The pool is the `pool` of the coin's first sighting line.
2. **Early window replaced.** The 26.A windows (first 30 min of the pool; 6 h before the run) are replaced by: the **first 400
   successful transactions** of the pool address counted from its earliest signature (pool creation), **plus up to 100**
   successful transactions of the pool in `[max(t_c, t_run - 6 h), t_run)`, the earliest 100 of that window; a transaction in both
   counts once. Nothing else is fetched for a coin. The pool's signatures are paged from the newest backwards (1,000 a page,
   `before`) to its earliest; a pool that is not reached in **30** pages is dropped and counted. Failed transactions (`err` set) are
   filtered before any fetch.
3. **At most 20 runners a day**, in SHA-256(mint) order as in 26.C. Phase 1 (candles, no CU) still covers every coin of the day, so
   the runners above 20 are **counted as `skipped_runner_limit`**, not hidden. A runner cut off by the day cap is `skipped_cap`.
4. **Exclusions** keep their order and meaning, on what is fetched: 1 creator and dev (RugCheck `creator`, plus the fee payer of
   the **pool's** earliest transaction in place of the mint's); 2 bots and MEV (more than 20 swaps in 60 s, or a same-slot sandwich on
   2 or more slots) and 3 heavy (more than 50 swaps of one mint in one UTC day), both read, as in 19.A, from a wallet's own history in
   phase 3 (the only place its swaps are fetched); 4 exchange (10,000 or more signatures in the history window, checked only when a history is read);
   5 not niche (the top 100 early buyers by SOL spent, from the ledger).
5. **Score.** A wallet is looked at for P&L only when, after exclusions, it has been an early buyer of **at least 5 distinct
   runners accumulated across scan days** (the ledger of 26.A item 2). For those wallets, in SHA-256(address) order, **at most 20 a
   day** and inside the phase 3 budget, the wallet's swaps are read from `D0` to the scan time (signatures paged, at most 11 pages;
   `getTransaction` only for its successful signatures) and the score is 19.A's: **positive realized P&L**, average-cost basis in
   SOL. A wallet with **more than 300** successful transactions in that window is **not scored** and counted `too_active` (this
   replaces the 3,000 of 19.1, which does not fit the budget). A wallet that reached 5 runners but was not read that day (day cap or
   the 20) is counted and read on a later day; it is never listed as a candidate unread.
6. Items 1 to 3 and 5 of 26.A (runner, `t_run`, buy and sell definition, one-day-at-a-time selection, no backfill, cumulative
   ledger, the output files of 26.D) are unchanged. The first real day is still the first day after the user's review.

**26.1.D Dry run.** Scan day **2026-12-01** is run once by hand into `C:\Trading\research\scan\dryrun\` with the new code, its own
ledger (the Chainstack dry-run files stay as they are and are not reused), as **a tool test only**. It is reported: calls and booked
CU by type and phase, coins, runners, skipped counts, wallets read, and the CU the user reads on Alchemy's dashboard for the same
calls. **It is never used as candidates or results.** With one day the 5-runner bar will not be reached, so phase 3 is exercised
by the unit tests only.

**26.1.E Limits.** This narrowing is large: 20 runners a day instead of about 41, 500 transactions a runner instead of up to
8,000, no mint history, and a 300-transaction bound on histories. Early buyers seen only in the first 400 transactions are a biased
sample (the very first buyers of the busiest pools, snipers and bots, dominate it), and the 5-runner bar over a ledger of at most
20 runners a day will be met rarely. That is accepted as the price of the free plan; the list stays an input for a later
pre-registered study and never a result. Any change to this section after a result is seen is logged in docs/CHANGES.md and
restarts the ledger.

### 26.1b Amendment, 2026-12-02 (after the first Alchemy dry run, before any scan candidate data exists): pace, page cap, one retry

**Why.** The one-day dry run of 26.1.D (scan day 2026-12-01, a tool test, 0 candidates, never part of the series) showed, as tool
numbers: about 11 % of calls answered HTTP 429 at the pace of 26.1.B (590 of 5,472), 5 of 20 processed runners were dropped
for persistent 429s, 4 of 20 were dropped because the pool was not reached in 30 pages, and the day used 218,880 of 400,000 CU. So
the pace and the page cap, not the CU cap, limited the day. No wallet, candidate or P&L from that run is used, and the run stays a
tool test. This amendment changes only what it names; 26 and 26.1 hold otherwise. The CU figures in `cu.json` stay **unverified**
until the user's dashboard readings are entered, and a real run still refuses to start before that.

**T26.1b.** The author time of the commit that adds this heading (read from git). The code changes, the tests, the second dry run
and every scan output come after it.

**26.1b.A Pace (replaces the pace rule of 26.1.B).** At most **min(1.5, 0.4 x cups / max(`cu_sig`, `cu_tx`))** requests a second,
one process. 1.5 is the cap until the dashboard's CU/s limit is known; once `cups` is verified, 40 % of it applies if that is lower. At
the provisional figures (cups 300, 40 CU) the second term is 3.0, so the pace is 1.5. A 429 is still never a reason to raise the pace.

**26.1b.B Page cap (replaces the 30 of 26.1.C item 2 and of the per-coin cap in 26.1.B).** A pool is paged back at most **60** pages
(1,000 signatures a page). The per-coin cap is `60 x cu_sig + 500 x cu_tx` CU. A runner whose pool is **not reached in 60 pages is
excluded and counted** (`dropped_history`), is **not retried**, and the day's summary lists each one (mint and pool), so the reader
sees which runners the rule removes. Heavy pools are removed by this rule, by cost, and that is a bias stated in 26.F and 26.1.E.

**26.1b.C One retry for persistent failures.** A runner dropped because a call still failed after the retries of 26.C (not a
`provider_stop`, which ends the run) is marked `failed_once` and is **retried once, on the next scan day**, after that day's own
runners and in addition to that day's 20, inside the same CU caps and pace. If it fails again it is `dropped_fail` for good and counted.
A retry that the day's cap cuts off is not a retry made: it stays `failed_once` and is carried to the following day. The summary
counts runners failed once, retried, recovered, and dropped for good.

**26.1b.D Unchanged.** At most **20 runners a day** in SHA-256(mint) order; the day cap (0.4 x M / 30), the phase 2 share (75 %), the
CU caps, the early window (400 + 100), 20 wallet histories a day, all rules of 26.A and the outputs of 26.D.

**26.1b.E Second dry run.** One more hand dry run, **scan day 2026-11-30**, into its own folder
(`C:\Trading\research\scan\alchemy-dry2\dryrun\`), with the final code, as a **tool test only**, never candidates or results. It is
reported with: calls and the 429 share (the user's aim is under 2 %; if it is higher, it is reported as higher), CU booked by type
and phase, runners processed, done, dropped by kind (listed), failed once, and the CU the user reads on the dashboard for its window.

### 26.1c Amendment, 2026-12-02 (after the second Alchemy dry run, before any scan candidate data exists): 429 handling, error log, page cap 150, readiness bar, exclusive key use

**Why.** The second dry run (scan day 2026-11-30, a tool test, 0 candidates, never part of the series) kept the pace of 26.1b.A at
1.5 requests/s and still saw 604 HTTP 429 in 5,820 attempts (10.4 %; the 5,820 are every request sent, 5,210 of them successful), against about 11 % in the first dry run. 4 of its 20 processed
runners were `failed_once`, 5 were `dropped_history` (pool not reached in 60 pages), and the day booked 232,800 of 400,000 CU (every attempt was booked; the successful 5,210 x 40 = 208,400 CU is what Alchemy charges). The
code could not say what the 429s looked like (no timestamps, no headers), and it cannot say whether another process was using the
same endpoint at the same time (the pumpgroups research runner uses `alchemy.url`; its usage file has no timestamps). So this
amendment adds a logged, header-aware retry, a bigger page cap, a readiness bar that does not depend on the raw 429 share, and an
exclusive-use check. No wallet, candidate or P&L from either dry run is used. This amendment changes only what it names; 26, 26.1 and
26.1b hold otherwise, and the pace stays at 26.1b.A.

**T26.1c.** The author time of the commit that adds this heading (read from git). The code changes, the tests, the third dry run and
every scan output come after it.

**26.1c.A 429 handling (replaces the retry waits of 26.1.B and 26.C).** A call answered with HTTP 429, or failing with a transport
error or a server error (5xx), is retried **up to 3 times**. The wait before a retry is the server's `Retry-After` header if it is
present and is a whole number of seconds (an HTTP-date form is ignored); otherwise **2 s, 4 s, then 8 s**. A `Retry-After` above 60 s is
not waited for: the call counts as failed after that attempt. A failed attempt is not charged by Alchemy and is not booked in CU; only
a successful call is. The pace of 26.1b.A (at most 1.5 requests/s, one process) is **unchanged**, and a 429 is still never a reason to
raise it. A call still failing after its 3 retries is "persistently failed" as in 26.1b.C (`failed_once`, retried once on the next scan
day, then `dropped_fail`); 3 persistently failed calls in a row still end the run (`provider_stop`).

**26.1c.B Error log.** Every 429, server error and transport error, retried or not, is appended as one JSON line to
**`errors.jsonl` in the scan's own folder** (`SCAN_HOME`, next to `scan.log`). Fields: UTC time to the millisecond, method name, attempt
number (1 for the first try), kind (`http` or `transport`), HTTP status if any, the wait chosen, the phase (1, 2 or 3), and the
response headers whose names are `Retry-After` or start with `X-RateLimit`, `RateLimit` or `X-Rate` (case ignored), as sent. It never
holds the URL, the key, a request body or a response body; an error text goes through the same mask as the log. The file is written
for dry runs and real runs, and the day's summary adds its line count by kind and status. It is a diagnostic, and no rule reads it.

**26.1c.C Page cap 150 (replaces the 60 of 26.1b.B).** A pool is paged back at most **150** pages (1,000 signatures a page). The
per-coin cap becomes `150 x cu_sig + 500 x cu_tx` = **26,000 CU** at the provisional figures (22,400 before). A pool not reached in
150 pages is still excluded, counted `dropped_history` and listed, not retried. **Extra CU, worst case:** one pool that is paged all
150 pages instead of 60 costs 90 more pages x 40 = **3,600 CU**; for the 20 runners of a day, **72,000 CU**, which is 18 % of the 400,000
CU day cap. If all of that were spent, the day cap and the phase 2 cap (75 %, 300,000 CU) still bind, so the cost of a long pool can
push later runners of the day into `skipped_cap`; they are counted, not hidden. For orientation only (a tool test, not a forecast): the
second dry run booked 232,160 CU in phase 2 (failed attempts included), and its 5 pools that were not reached in 60 pages would have cost at most 5 x 3,600 =
18,000 CU more, to about 250,000 on that booking, under the phase 2 cap. Heavy pools beyond 150 pages are removed by this rule, by cost, a bias already
stated in 26.F and 26.1.E.

**26.1c.D Readiness bar for registering the daily task (replaces the informal "429 share under 2 %").** The scheduled task is registered
only after a dry run with the code of this amendment, on a day the user names, in which (1) **`failed_once` is at most 1 of the 20
processed coins** and (2) **there is no `provider_stop`**. The raw 429 share (429s over all attempts) is **reported, not gated**,
with the error-log line counts of 26.1c.B. Meeting the bar says only that the tool ran within its limits on one day. It is not a
result and says nothing about candidates. The registration still waits for the user's review; a dry run that misses the bar is
reported as missed.

**26.1c.E Exclusive use of the key.** The scan makes no call unless it holds **`C:\Trading\research\alchemy.lock`**, a small file
created atomically (create-new) that holds the process id, the process start time (UTC) and the name of the user of the key. At start
(real runs and dry runs alike) the scan: (1) tries to create the file; (2) if it exists, reads it and checks whether that process id
is alive **with the same start time**: if so, the scan **makes no call, writes `alchemy_busy` to its log and summary, and exits**;
if not (the process is gone or the id was reused), the lock is stale, is replaced, and the replacement is logged; (3) removes the file
when it ends, also on an error exit. The scan's own `scan.lock` (one scan at a time) stays. **Limit, stated now:** the lock works only
if every other user of `alchemy.url` takes and checks the same file; the scan cannot see a process that does not. Making the pumpgroups
runner (or any other user) honour it is the user's to arrange and is outside this code. The lock lives in `C:\Trading\research\`, not
in `C:\Trading\secrets\`. The CU the user reads on the dashboard for the window of a dry run stays the cross-check against calls made
by anything else.

*As implemented (2026-12-03, after dry run 3, before any registration; shared by every user of the key).* The lock file is one JSON
object with exactly these keys: `pid` (integer), `start` (integer: the creation FILETIME of that process from Windows
`GetProcessTimes`, read with stdlib `ctypes` `OpenProcess`), `user` (string naming the holder, e.g. `S1 scan`), and `taken_utc`
(when the lock was taken, `YYYY-MM-DDTHH:MM:SSZ`; this replaces the scan's earlier `start_utc`). It is created with create-new and
removed only by its holder. A file whose `pid` and `start` are integers and whose `pid` is alive with that same `start` is **busy**.
A file that cannot be read in this format (not JSON, empty, half-written, a key missing or not an integer) is **busy if it is younger
than 30 s by its modification time** (its writer may be mid-write) and **stale** if older. Any other file is stale. A stale file is
logged and replaced. Busy means no call, `alchemy_busy` in the log and summary, and exit code 3.

**26.1c.F Unchanged.** At most 20 runners a day in SHA-256(mint) order; the day cap (0.4 x M / 30), the phase 2 share (75 %), the early
window (400 + 100), 20 wallet histories a day, the pace of 26.1b.A, the retry-once-next-day rule of 26.1b.C, all rules of 26.A and the
outputs of 26.D. `cu.json` stays as verified; a real run still refuses to start unless all four figures are verified.

**26.1c.G Third dry run.** After the user's review of this section and the code, one hand dry run at a time **the user gives**, into
its own folder, as a **tool test only**, never candidates or results. It is reported with: calls and the 429 share, the `errors.jsonl`
counts, CU booked by type and phase against the day cap, runners processed, done, dropped by kind (listed), `failed_once`, wall time,
whether the readiness bar of 26.1c.D is met, whether `alchemy_busy` or a stale lock was seen, and the CU the user reads on the dashboard
for its window.

### 26.1d Amendment, 2026-12-03 (after the third Alchemy dry run, before any scan candidate data exists): a separate pace and slower retries for signature pages

**Why.** The third dry run (scan day 2026-12-02, a tool test, 0 candidates, never part of the series) ran with the code of 26.1c and
exclusive use of the key (no other user of `alchemy.url` in its window). It missed the readiness bar of 26.1c.D: 6 of 20 processed
runners were `failed_once` (bar: at most 1), with no `provider_stop`. Its `errors.jsonl` shows the 429s are **method-specific**:
`getSignaturesForAddress` drew 546 HTTP 429 in 1,322 attempts (41 %), `getTransaction` 39 in 5,014 (0.8 %). All 6 calls that still
failed after 3 retries were signature pages. No 429 carried `Retry-After` or any rate-limit header, so every wait was the 2/4/8 s
backoff. Booked and charged CU were 229,960 (5,749 successful calls x 40). No wallet, candidate or P&L from any dry run is used. This
amendment changes only what it names; 26, 26.1, 26.1b and 26.1c (with its as-implemented lock note) hold otherwise.

**T26.1d.** The author time of the commit that adds this heading (read from git). The code changes, the tests, the fourth dry run and
every scan output come after it.

**26.1d.A A pace of its own for signature pages.** Every `getSignaturesForAddress` call (in every phase: pool pages and wallet
histories), first tries and retries alike, waits until **at least 3 s** have passed since the previous `getSignaturesForAddress`
attempt, **in addition to** the shared pace of 26.1b.A (at most 1.5 requests a second, one process). Both waits apply; neither
replaces the other. `getTransaction` keeps only the shared pace. A 429 is still never a reason to raise either pace.

**26.1d.B Slower retries for signature pages (replaces the 2/4/8 s of 26.1c.A for this method only).** A failed
`getSignaturesForAddress` attempt (429, 5xx or transport error) is retried after **5 s, 15 s, then 45 s**, still **up to 3 retries**.
The `Retry-After` rule of 26.1c.A is unchanged (whole seconds, at most 60 s, otherwise the call fails), and the 3 s signature pace of
26.1d.A still applies after any wait. `getTransaction` keeps 2/4/8 s. Failed attempts are still not charged and not booked. A call that
still fails is persistently failed as before (`failed_once`, retried once on the next scan day, then `dropped_fail`; 3 in a row is
`provider_stop`).

**26.1d.C Reporting (summary only; no rule reads it).** The day's summary adds: (1) per method: attempts, HTTP 429s and the 429
share; (2) per phase: the same; (3) the **first-try 429 share per 10-minute UTC window** (window start, first tries, first-try 429s,
share), to show bursts. `errors.jsonl` stays as in 26.1c.B.

**26.1d.D Expected wall-time cost.** At the third dry run's counts, the 1,322 signature attempts at one per 3 s need **about 66 min
at least** (3,966 s), against about 71 min for the whole of phase 2 in that run. Its 5,014 `getTransaction` attempts at 1.5 a second
need about 56 min more, since one process makes the calls one after another. If the 429 counts stayed as they were, the waits beyond
3 s would add about 39 min: 467 first retries x 2 s, 55 second x 12 s, and 18 third x 42 s. Phase 2 would then take **about 2 h 40 min**. With no
signature 429s at all, it would take about 1 h 35 min (776 pages x 3 s plus 4,973 transactions at 1.5 a second). Phase 1 (candles,
no CU) took about 1.5 to 2 h in the dry runs. A run starting at 06:15 UTC (26.E) would so end at about 10:00 to 11:00 UTC, before the
trading window (09:00 ET, 14:00 UTC), with about 3 h to spare. The day cap, not the clock, still ends a long day; a run still going at
13:45 UTC is reported as such. These are estimates from one tool test, not results.

**26.1d.E Unchanged.** The readiness bar of 26.1c.D (`failed_once` at most 1 of the 20 processed coins, no `provider_stop`; the raw
429 share reported, not gated), the 20 runners a day, the day cap, the phase 2 share, the page cap of 150, the early window, 20 wallet
histories a day, `errors.jsonl`, the shared `alchemy.lock` and all rules of 26.A and outputs of 26.D.

**26.1d.F Fourth dry run.** After the user's review of this section and the code, and offline tests, one hand dry run at a time
**the user gives**, into its own folder, as a **tool test only**, never candidates or results. It is reported as in 26.1c.G, plus the
reports of 26.1d.C and the phase 2 wall time against 26.1d.D.
