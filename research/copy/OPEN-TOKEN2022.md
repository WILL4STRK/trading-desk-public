# Open finding: wrong Token-2022 program ID in the can't-sell check

**Found 2026-12-01. Status: open, deliberately not fixed.**

**Do not fix until the 2026-12-08 C1 look. A fix needs a dated §19 note in docs/MEME.md first.** A fix changes which coins
C1's paper follower skips as can't-sell (19.B) in the middle of the study, so it is decided at C1's first look, not before.

## The finding

- `research/copy/common.py:40` sets `TOKEN_2022 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1tGtX9Rk5bW7zm7v"`.
- The Token-2022 program ID is `TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb`. That is the ID in `TOKEN_PROGRAMS` in
  the same file and the one seen on chain: 664 invokes in the transactions of C1's followed wallets in one hour
  (2026-12-01 15:39–16:39 UTC).
- `mint_blocks()` (`common.py:593`) checks a mint's extensions only when `acct["owner"] == TOKEN_2022`. With the wrong
  ID that test is never true, so these reasons are never returned for any mint:
  - permanent delegate (with a delegate set);
  - transfer hook;
  - non-transferable;
  - default account state frozen;
  - transfer fee over 10 %.
- The freeze-authority reason does not depend on the ID and works.

## Effect

`follow.py:486` (the paper follower's can't-sell check, 19.B) calls `mint_blocks`. Since this code went in, every
Token-2022 mint has been treated as having no extension risk. Correcting the ID would start skipping some coins C1 has
been copying until now.

## When it is decided

At the 2026-12-08 C1 look:
1. Write a dated note in docs/MEME.md §19 first.
2. Then fix the ID (one line), or keep it.

Found while working on the follower's Helius bursts (PR #65, closed as superseded by #67).
