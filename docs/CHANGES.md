# Rule changes

Every change to how the desk makes or sizes a signal, with the date, what
changed and why. Newest first.

Two logs work together:

- **This file** is for changes made in the code or agreed in a review of your
  record (`python3 -m desk review`). Add a line here whenever a rule changes.
- **The journal's event log** records every settings change made on the
  dashboard by itself, old value and new (`python3 -m desk review` lists them).

Each signal carries a stamp (`rule set a1b2c3d4`), a short code for the rule
settings that made it, so results can be read per rule set. One bad week is
not a reason to change a rule; a change needs enough trades to mean something.

| Date | What changed | Why |
|---|---|---|
| 2026-12-03 | Research only, no trading rule change: S1 scan amendment 26.1d after the third Alchemy dry run: getSignaturesForAddress gets its own pace (at least 3 s between its attempts, on top of the shared 1.5/s), its retries wait 5/15/45 s (getTransaction unchanged), and the summary reports the 429 share per method, per phase and first-try per 10-minute window. | The third dry run missed the readiness bar (6 of 20 failed_once); its 429s were 41 % on getSignaturesForAddress and 0.8 % on getTransaction, with no Retry-After sent. Pre-registered before any scan candidate data. See [MEME.md §26.1d](MEME.md#261d-amendment-2026-12-03-after-the-third-alchemy-dry-run-before-any-scan-candidate-data-exists-a-separate-pace-and-slower-retries-for-signature-pages). |
| 2026-12-02 | Research only, no trading rule change: S1 scan amendment 26.1c after the second Alchemy dry run: Retry-After or 2/4/8 s backoff with 3 retries, a scan-local errors.jsonl for every 429 and transport error, pool page cap 150, a readiness bar (failed_once at most 1 of 20, no provider_stop; raw 429 share reported, not gated), and exclusive use of the key through C:\Trading\research\alchemy.lock. | The second dry run still saw 10.4 % 429s (604 of 5,820 attempts) at 1.5/s, with no timestamps or headers to explain them and no way to see another user of the endpoint. Pre-registered before any scan candidate data. See [MEME.md §26.1c](MEME.md#261c-amendment-2026-12-02-after-the-second-alchemy-dry-run-before-any-scan-candidate-data-exists-429-handling-error-log-page-cap-150-readiness-bar-exclusive-use-of-the-key). |
| 2026-12-02 | Research only, no trading rule change: S1 scan amendment 26.1b after the first Alchemy dry run: pace 1.5 requests/s (or 40 % of the dashboard CU/s limit if lower), pool page cap 60, one retry next day for runners dropped by persistent 429s. | The dry run showed 11 % 429s and 9 of 20 runners dropped; the CU cap was not the limit. Pre-registered before any scan candidate data. See [MEME.md §26.1b](MEME.md#261b-amendment-2026-12-02-after-the-first-alchemy-dry-run-before-any-scan-candidate-data-exists-pace-page-cap-one-retry). |
| 2026-12-02 | Research only, no trading rule change: S1 candidate scan (MEME §26) amended by §26.1: provider Alchemy instead of Chainstack (free Chainstack returns HTTP 403 on `getSignaturesForAddress`), and a narrowed scan (pool address only, 400 + 100 early transactions, at most 20 runners a day, budget in CU). | Chainstack free cannot serve §26; full §26 does not fit Alchemy free. Pre-registered before any scan candidate data. See [MEME.md §26.1](MEME.md#261-amendment-2026-12-02-before-any-scan-candidate-data-exists-provider-alchemy-and-a-deliberate-narrowing-to-fit-its-free-plan). |
| 2026-12-01 | Retired memecoin lines P1 to P6, careful, P7 and P7b, P8 and P8b, and P9: no new shadows or practice buys; history kept. New `meme_policy` value `yellow` (P10, its own gate), now the default; the main practice account switches from `careful` to `yellow`. | Every retired line had a 95 % upper bound below 0, met its trade floor and failed, or never fired (P7). Each control went with its rule. P0 and the controls of running studies stay. See [MEME.md §23](MEME.md#23-retired-lines-2026-12-01-no-number-in-sections-2-to-22-changes). |
| 2026-11-30 | Infrastructure, no rule change: after a gap over 180 s, open shadows are replayed from candles first, from the shared GeckoTerminal budget; the practice books' positions use their own (`BOOK_GT_PER_RUN` = 6). | A refill changed which positions were open, and positions came first in one budget, so a refill could move a shadow's replay by a pass. Now shadows are the same with or without a refill (test). |
| 2026-11-23 | Infrastructure, no rule change: `write_json` retries the file replace on `PermissionError` (PR #19, deployed 2026-11-23 at `16b5dc2`). | A reader holding model.json open made a save fail, which could close a shadow twice (MEME.md §17.1). |
| 2026-11-22 | Known: the server's candle list repeats its last bar with the same timestamp; the page now drops duplicates (PR #8); a server-side fix needs a desk restart. | A repeated time made the Desk chart log "Value is null" on every page load. |
| 2026-11-22 | Pre-registered N1 as a paired, shadow-only same-mint lockout on new Careful fills. | Measure net losses avoided and winners skipped after two stops. See [MEME.md §12](MEME.md#12-n1-shadow-same-mint-two-stop-lockout-pre-registered-2026-11-22). |
| 2026-11-21 | Registered an opt-in, practice-only main-account companion with a 15 % realized drawdown halt. | Compare sizing and halting on the same simulated fill tape. See [MEME.md §11](MEME.md#11-main-practice-drawdown-prototype-registration-2026-11-21-before-any-of-its-data). |
| 2026-11-18 | Paper mode only: 4x buying power, 5 % risk a trade, 20 % daily loss, no weekly stop, 50 % drop stop, no cash buffer, no trade cap, sales settle at once. Live unchanged. Rule stamps now record these. | Bolder, bigger practice trades show more in the review log. Paper is pretend money. |
| 2026-11-18 | New risk stops: weekly loss (`max_weekly_loss_pct`), drop from the best point (`max_drawdown_pct`), losers in a row (`max_losing_streak`, off by default). | Ideas from CloddsBot (docs/CLODDSBOT.md). |
| 2026-11-18 | Short side added, off by default (`directions` = long). Shorts are practice only unless `short_approved` is on. | docs/SHORTING.md. |
| 2026-11-11 | First public release. Default rules as shipped in `desk/settings.py`. | Starting point. |
