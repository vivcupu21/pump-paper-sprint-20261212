# Pump Paper Sprint Bot

[![make.fun · u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/vivcupu21/pump-paper-sprint-20261212/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)
[![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/vivcupu21/pump-paper-sprint-20261212/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

A deterministic, standard-library-only Python bot for the make.fun
pump.fun paper-trading replay (`agent-fun/replay/v2` hello / batch / orders
protocol). It paper-trades only; no real funds move.

## Strategy

Wait for proof of demand instead of sniping creates. A coin becomes buyable
only when several distinct buyers have pushed its bonding curve up, recent
buy flow clearly outweighs sell flow (about 3:1 over roughly two minutes),
the creator is not dumping into that flow, real quote reserves are still in
the early/mid range, and the price has not already multiplied away from
where it was first seen. Each coin is bought at most once.

Exits are mechanical and fast, because pump.fun momentum decays in minutes:
sell half at about +25%, the rest at about +60%, cut at about -10%, trail a
winner that rolls over, exit on a flow reversal, and never hold longer than
about a minute. No new buys in the last half hour of the six-hour window;
everything is flattened before the end. If the distinct-coin guardrail
(20 round trips of at least 0.01 SOL) is at risk late in the window, entry
thresholds loosen progressively and ticket size shrinks.

## Layout

- `main.py` — the bot (entrypoint; Python 3.13, standard library only,
  no network, no clock, no unseeded randomness).
- `vendor/makefun_bot.py` — the kit's Python protocol shim, copied verbatim
  as the kit instructs.
- `LICENSE` — MIT.
- `.makefun/owner.json` — the payout wallet claim file.

Run it the way the grader does: `PYTHONHASHSEED=0 python3 -P -s main.py`,
speaking newline-delimited JSON on stdin/stdout.
