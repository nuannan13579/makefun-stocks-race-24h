"""Leader-rotation trend bot for the xStocks race (NVDAX/QQQX/SPYX/TSLAX).

Written for stocks-race-24h-20261202-0400: four tokenized US stocks/ETFs
on 1-minute bars, $1,000 paper USDC, long only, fills at the next bar's
open with 10 bps fee + 5 bps slippage + pool impact, so a round trip
costs roughly 30 bps and only real swings are worth taking.

Design (multi-asset, unlike a single-symbol swing bot):

  * Every symbol keeps its own rolling closes, a 90-bar simple moving
    average, and two momentum readings: 60-bar (1h) and 240-bar (4h),
    all in integer bps on the raw price units.
  * ENTRY: a flat symbol qualifies when its close sits above its
    90-bar average (uptrend), its 240-bar momentum is at least
    +40 bps, and its 60-bar momentum is at least +10 bps.  When more
    symbols qualify than there are free slots, the strongest 240-bar
    momentum wins; ties break by the fixed symbol order below, so the
    choice is deterministic.  At most two positions are held, each
    sized at 45% of equity (the race caps one position at 50%).
  * EXIT (per position): a -1.2% stop from the fill price, a -1.0%
    trailing stop from the position's peak close, or a trend break
    (close back under the 90-bar average while 60-bar momentum is
    negative).  An 8-bar per-symbol cooldown follows every exit.
  * Cash is a position: symbols that never qualify are never bought,
    so a flat or falling tape leaves the bot in cash instead of
    bleeding fees.

  All arithmetic is on raw integer price units; no randomness, no
  wall clock, no network, no files -- the same bars always produce
  the same orders.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOLS = ["NVDAX", "QQQX", "SPYX", "TSLAX"]  # fixed order = tie-break order

SMA_BARS = 90              # trend reference: 90-bar simple moving average
MOM_FAST_BARS = 60         # 1h momentum lookback
MOM_SLOW_BARS = 240        # 4h momentum lookback (entry score)
ENTRY_SLOW_MIN_BPS = 40    # 240-bar momentum must be >= +0.40%
ENTRY_FAST_MIN_BPS = 10    # 60-bar momentum must be >= +0.10%
MAX_POSITIONS = 2          # hold at most two names at once
TARGET_EQUITY_BPS = 4500   # size each position at 45% of equity (cap is 50%)
MIN_NOTIONAL = 20000000    # do not bother below $20 (quote units, 1e6 = $1)
STOP_NUM = 988             # stop loss: close * 1000 <= entry * 988  (-1.2%)
TRAIL_NUM = 990            # trailing stop: close * 1000 <= peak * 990 (-1.0%)
COOLDOWN_BARS = 8          # bars to sit out per symbol after an exit
PENDING_TIMEOUT_BARS = 3   # forget an unfilled buy after this many bars
MAX_SLIPPAGE_BPS = 200


class SymbolState:
    """Rolling history and trade state for one symbol."""

    def __init__(self):
        self.closes = []          # raw closes in arrival order
        self.window_sum = 0       # sum of the last SMA_BARS closes
        self.entry_price = None   # raw fill price of the open position
        self.peak_price = None    # highest raw close since entry
        self.last_exit_bar = -10 ** 9
        self.pending_buy = None   # client_id of a buy awaiting its fill
        self.pending_bar = -10 ** 9

    def push_close(self, close):
        self.closes.append(close)
        self.window_sum += close
        if len(self.closes) > SMA_BARS:
            self.window_sum -= self.closes[-SMA_BARS - 1]

    def sma(self):
        if len(self.closes) < SMA_BARS:
            return None
        return self.window_sum // SMA_BARS

    def momentum_bps(self, lookback):
        """Close vs the close `lookback` bars ago, in bps (integer)."""
        if len(self.closes) <= lookback:
            return None
        prev = self.closes[-lookback - 1]
        if prev <= 0:
            return None
        return (self.closes[-1] * 10000) // prev - 10000


class RotationBot:
    """State for one run across all four symbols."""

    def __init__(self):
        self.sym = {name: SymbolState() for name in SYMBOLS}
        self.bar_no = 0           # batches with bars processed so far

    # -- fills ------------------------------------------------------------
    def _apply_fills(self, batch):
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            for name in SYMBOLS:
                st = self.sym[name]
                if fill.get("client_id") == st.pending_buy and fill.get("side") == "buy":
                    st.entry_price = int(fill["price"])
                    st.peak_price = st.entry_price
                    st.pending_buy = None

    # -- helpers ------------------------------------------------------------
    def _equity_units(self, state):
        """Cash + open positions valued at their latest closes (quote units)."""
        total = state.cash
        for name in SYMBOLS:
            holding = state.positions.get(name)
            if holding is not None and holding.qty > 0 and self.sym[name].closes:
                total += holding.qty * self.sym[name].closes[-1] // 10 ** 9
        return total

    def _exit_order(self, name, qty):
        return {
            "side": "sell",
            "symbol": name,
            "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    # -- per-batch decision -------------------------------------------------
    def on_batch(self, state, batch):
        self._apply_fills(batch)
        bars = {}
        for b in batch.get("bars", []):
            if b.get("symbol") in self.sym:
                bars[b["symbol"]] = b
        if not bars or state.warming_up:
            return []
        self.bar_no += 1
        n = self.bar_no
        for name, b in bars.items():
            self.sym[name].push_close(int(b["c"]))

        orders = []

        # 1) Exits first: they free cash and slots for this bar's entries.
        held = []
        for name in SYMBOLS:
            holding = state.positions.get(name)
            qty = holding.qty if holding is not None else 0
            if qty <= 0:
                continue
            held.append(name)
            st = self.sym[name]
            if st.entry_price is None and holding.cost > 0:
                st.entry_price = holding.cost // qty
                st.peak_price = st.entry_price
            if st.entry_price is None or not st.closes:
                continue
            close = st.closes[-1]
            if close > st.peak_price:
                st.peak_price = close
            sma = st.sma()
            fast = st.momentum_bps(MOM_FAST_BARS)
            stop_hit = close * 1000 <= st.entry_price * STOP_NUM
            trail_hit = close * 1000 <= st.peak_price * TRAIL_NUM
            trend_hit = (
                sma is not None and fast is not None
                and close < sma and fast < 0
            )
            if stop_hit or trail_hit or trend_hit:
                st.entry_price = None
                st.peak_price = None
                st.last_exit_bar = n
                held.remove(name)
                orders.append(self._exit_order(name, qty))

        # 2) Entries: rank qualifying flat symbols by 240-bar momentum.
        open_slots = MAX_POSITIONS - len(held)
        if open_slots > 0:
            equity = self._equity_units(state)
            target = equity * TARGET_EQUITY_BPS // 10000
            candidates = []
            for idx, name in enumerate(SYMBOLS):
                if name in held:
                    continue
                st = self.sym[name]
                if st.pending_buy is not None:
                    if n - st.pending_bar <= PENDING_TIMEOUT_BARS:
                        continue
                    st.pending_buy = None
                if n - st.last_exit_bar < COOLDOWN_BARS:
                    continue
                sma = st.sma()
                slow = st.momentum_bps(MOM_SLOW_BARS)
                fast = st.momentum_bps(MOM_FAST_BARS)
                if sma is None or slow is None or fast is None:
                    continue
                close = st.closes[-1]
                if close <= sma:
                    continue
                if slow < ENTRY_SLOW_MIN_BPS or fast < ENTRY_FAST_MIN_BPS:
                    continue
                candidates.append((slow, -idx, name))
            candidates.sort(reverse=True)
            cash_left = state.cash
            for _slow, _neg_idx, name in candidates:
                if open_slots <= 0:
                    break
                notional = min(target, cash_left)
                if notional < MIN_NOTIONAL:
                    break
                st = self.sym[name]
                st.pending_buy = state.client_id()
                st.pending_bar = n
                orders.append({
                    "side": "buy",
                    "client_id": st.pending_buy,
                    "symbol": name,
                    "notional_quote_units": notional,
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                cash_left -= notional
                open_slots -= 1

        return orders


def main():
    bot = RotationBot()
    makefun_bars.run(bot.on_batch)


if __name__ == "__main__":
    main()
