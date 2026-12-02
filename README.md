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

- **Entry**: a symbol qualifies when its close is above its 90-bar
  moving average, its 240-bar momentum is at least +0.40% and its
  60-bar momentum is at least +0.10%. Qualifying symbols are ranked by
  240-bar momentum and the strongest fill the free slots — at most two
  positions, each sized at 45% of equity (the race caps one position
  at 50% of equity).
- **Exit**: -1.2% stop from the fill price, -1.0% trailing stop from
  the position's peak close, or a trend break (close back under the
  90-bar average with negative 60-bar momentum). An 8-bar cooldown
  per symbol follows every exit.

All decisions are integer arithmetic on raw price units: no randomness,
no wall clock, no network — the same bars always produce the same orders.

## Layout

- `main.py` — the bot (Python 3.13, standard library only)
- `vendor/makefun_bars.py` — the make.fun bars SDK, vendored
- `.makefun/owner.json` — entry claim file
