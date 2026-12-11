# Pump.fun Paper Sprint — Momentum Breakout Bot

[![make.fun](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c) [![rank](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/benzplay/makefun-pump-sprint-azazex/rank.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c) [![reward](https://make.fun/badge/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c/benzplay/makefun-pump-sprint-azazex/reward.svg)](https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c)

- Bounty: https://make.fun/bounty/u-azazex-pump-fun-paper-sprint-free-entry-six-5e97103c
- Prize: $2, top 10 paid. Entry fee: $0, verified free
  (`entry_fee: null` in the requirements API, 12 Dec 2026).
- Deadline: 14 Dec 2026 01:10 WIB (2026-12-13T18:10:00Z).
- Harness: `pumpfun-replay/v2`, 10 SOL paper capital, max 5 open positions,
  orders capped at 1% of a coin's real SOL reserve, 2-slot latency.

## Strategy

Momentum breakout with rug filters. A coin is bought only when real SOL has
already flowed in (reserve at least ~1 SOL, at most 22 SOL), at least five
distinct wallets are buying, buy flow dominates recent volume, and price is
trending up over both a ~36-second and a ~3-minute horizon without going
parabolic or falling far off its peak. Coins whose creator has sold, whose
reserve is draining from its peak, or that are brand-new and illiquid are
never touched. Position size scales with signal strength (weak signals are
minimum-size quota ticks so the 20-coin round-trip guardrail is met cheaply).
Exits: -10% hard stop, half sold at +35%, a trailing stop armed at +20%, and
time/stale exits that free slots for fresh coins. If round-trip pace falls
behind the guardrail, filters relax in steps and filler trades shrink to
0.015 SOL with a fast exit.

Local approximate replay on the kit's dev dataset (four 6-hour windows):
24-25 distinct round-trip coins per window, max drawdown under 2.5%.

## Run

`PYTHONHASHSEED=0 python3 -P -s main.py` speaks `agent-fun/replay/v2` on
stdin/stdout. Python standard library only; `vendor/makefun_bot.py` is the
kit's Python SDK shim. Paper money only — no real funds move. MIT license.
