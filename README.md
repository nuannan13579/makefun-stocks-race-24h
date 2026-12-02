[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/nuannan13579/makefun-stocks-race-24h/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/nuannan13579/makefun-stocks-race-24h/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

# stocks-race-24h — leader-rotation trend bot (xStocks)

Entry for the make.fun bounty
[stocks-race-24h-20261202-0400](https://make.fun/bounty/stocks-race-24h-20261202-0400):
a 24-hour race trading four tokenized US stocks/ETFs (NVDAX, QQQX, SPYX,
TSLAX) on 1-minute bars, $1,000 paper USDC, long only.

## Strategy

A round trip costs roughly 30 bps (10 bps fee + 5 bps slippage + pool
impact, twice), so the bot only takes confirmed swings and otherwise
sits in cash:

- **Entry**: a symbol qualifies when its close is above its 120-bar
  moving average, its 240-bar momentum is at least +0.50% and its
  60-bar momentum is at least +0.15%. Qualifying symbols are ranked by
  240-bar momentum and the strongest fill the free slots — at most two
  positions, each sized at 45% of equity (the race caps one position
  at 50% of equity). Positions are built in two tranches (55% of
  target, then the rest one bar later if the symbol is still above
  its average).
- **Exit**: -2.5% stop from the average fill price, a -2.2% trailing
  stop armed after +1.0% profit, or a confirmed trend break (close
  0.2% under the 120-bar average with 60-bar momentum below -0.15%,
  after at least 30 bars held). Exits are tranched too: half on the
  trigger, the rest one bar later. An 8-bar cooldown per symbol
  follows a full exit.

v1 (90-bar average, tight -1.2%/-1.0% exits) lost -13.65 USDC on the
official dev grade — noise fired its exits and fees ate the drift.
v2's slower trend reference, wider exits and tranched orders were
tuned against an offline replay of the dev window that replicates
the harness fill model.

All decisions are integer arithmetic on raw price units: no randomness,
no wall clock, no network — the same bars always produce the same orders.

## Layout

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bars.py` — the make.fun bars SDK, vendored
- `.makefun/owner.json` — entry claim file
