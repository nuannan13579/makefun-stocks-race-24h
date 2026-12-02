"""Leader-rotation trend bot for the xStocks race (NVDAX/QQQX/SPYX/TSLAX).

Written for stocks-race-24h-20261202-0400: four tokenized US stocks/ETFs
on 1-minute bars, $1,000 paper USDC, long only, fills at the next bar's
open with 10 bps fee + 5 bps slippage + pool impact, so a round trip
costs roughly 30 bps and only real swings are worth taking.

v2 design, tuned on the dev window against an offline replay that
replicates the harness fill model (v1, a 90-bar-average momentum
chaser with tight stops, lost -13.65 USDC officially: its exits fired
on noise and fees ate the drift):

  * TREND REFERENCE is a slow 120-bar moving average.  A symbol
    qualifies when its close is above that average, its 240-bar
    momentum is at least +0.50% and its 60-bar momentum is at least
    +0.15%.  Qualifiers are ranked by 240-bar momentum (ties break by
    the fixed symbol order), at most two positions, each targeted at
    45% of equity (the race caps one position at 50%).
  * ENTRIES AND EXITS ARE TRANCHED.  A position is built in two buys
    (55% of target, then the rest one bar later if the symbol is
    still above its average) and unwound in two sells (half on the
    exit trigger, the rest one bar later).  Averaging in over two
    bars beat the one-shot entry on the dev window, and the extra
    fills keep the trade count near the race's activity bar without
    paying for churn.
  * EXITS ARE WIDE, because this tape's 1-minute noise is large next
    to its drift: a -2.5% stop from the average fill price, a -2.2%
    trailing stop armed only after the position has been +1.0% in
    profit, and a confirmed trend break -- close under the 120-bar
    average by 0.2% with 60-bar momentum below -0.15%, and only after
    the position has been held at least 30 bars.  An 8-bar per-symbol
    cooldown follows a full exit.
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

SMA_BARS = 120             # trend reference: 120-bar simple moving average
MOM_FAST_BARS = 60         # 1h momentum lookback
MOM_SLOW_BARS = 240        # 4h momentum lookback (entry score)
ENTRY_SLOW_MIN_BPS = 50    # 240-bar momentum must be >= +0.50%
ENTRY_FAST_MIN_BPS = 15    # 60-bar momentum must be >= +0.15%
MAX_POSITIONS = 2          # hold at most two names at once
TARGET_EQUITY_BPS = 4500   # size each position at 45% of equity (cap is 50%)
TRANCHE_FIRST_BPS = 5500   # first buy is 55% of the target notional
MIN_NOTIONAL = 20000000    # do not bother below $20 (quote units, 1e6 = $1)
STOP_NUM = 975             # stop loss: close * 1000 <= entry * 975  (-2.5%)
TRAIL_NUM = 978            # trailing stop: close * 1000 <= peak * 978 (-2.2%)
TRAIL_ARM_NUM = 1010       # trail arms once peak * 1000 >= entry * 1010 (+1.0%)
TREND_MARGIN_NUM = 998     # trend break: close * 1000 < sma * 998 (-0.2%)
TREND_FAST_MAX_BPS = -15   # ... with 60-bar momentum below -0.15%
TREND_MIN_HOLD_BARS = 30   # ... and only after 30 bars in the position
COOLDOWN_BARS = 8          # bars to sit out per symbol after a full exit
PENDING_TIMEOUT_BARS = 3   # forget an unfilled buy after this many bars
MAX_SLIPPAGE_BPS = 200


class SymbolState:
    """Rolling history and trade state for one symbol."""

    def __init__(self):
        self.closes = []          # raw closes in arrival order
        self.window_sum = 0       # sum of the last SMA_BARS closes
        self.peak_price = None    # highest raw close since entry
        self.entry_bar = None     # bot bar count when the position opened
        self.last_exit_bar = -10 ** 9
        self.pending_buy = None   # client_id of a buy awaiting its fill
        self.pending_bar = -10 ** 9
        self.second_due = None    # (bar_no, notional) of the second tranche
        self.rest_due_bar = None  # bar_no when the exit remainder is sold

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

    def _qty(self, state, name):
        holding = state.positions.get(name)
        return holding.qty if holding is not None else 0

    def _avg_entry(self, state, name):
        """Average fill price from the harness's own books, or None."""
        holding = state.positions.get(name)
        if holding is not None and holding.qty > 0 and holding.cost > 0:
            return holding.cost // holding.qty
        return None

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

        # 1) Position bookkeeping, exit remainders, then fresh exits.
        held = []
        for name in SYMBOLS:
            qty = self._qty(state, name)
            st = self.sym[name]
            if qty <= 0:
                st.peak_price = None
                st.entry_bar = None
                st.rest_due_bar = None
                continue
            held.append(name)
            if st.entry_bar is None:
                st.entry_bar = n
            close = st.closes[-1]
            if st.peak_price is None or close > st.peak_price:
                st.peak_price = close
            if st.rest_due_bar is not None:
                # Second half of a tranched exit goes out unconditionally.
                if n >= st.rest_due_bar:
                    st.rest_due_bar = None
                    st.last_exit_bar = n
                    held.remove(name)
                    orders.append({
                        "side": "sell", "symbol": name, "qty": qty,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
                continue
            entry = self._avg_entry(state, name)
            if entry is None:
                continue
            sma = st.sma()
            fast = st.momentum_bps(MOM_FAST_BARS)
            stop_hit = close * 1000 <= entry * STOP_NUM
            trail_hit = (
                st.peak_price * 1000 >= entry * TRAIL_ARM_NUM
                and close * 1000 <= st.peak_price * TRAIL_NUM
            )
            trend_hit = (
                sma is not None and fast is not None
                and n - st.entry_bar >= TREND_MIN_HOLD_BARS
                and close * 1000 < sma * TREND_MARGIN_NUM
                and fast < TREND_FAST_MAX_BPS
            )
            if stop_hit or trail_hit or trend_hit:
                half = qty // 2
                if half <= 0:
                    st.last_exit_bar = n
                    held.remove(name)
                    orders.append({
                        "side": "sell", "symbol": name, "qty": qty,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })
                else:
                    st.rest_due_bar = n + 1
                    orders.append({
                        "side": "sell", "symbol": name, "qty": half,
                        "max_slippage_bps": MAX_SLIPPAGE_BPS,
                    })

        # 2) Second entry tranches due this bar (symbol must still qualify
        #    by sitting above its average; otherwise the tranche lapses).
        for name in SYMBOLS:
            st = self.sym[name]
            if st.second_due is None:
                continue
            due_bar, notional = st.second_due
            if n < due_bar:
                continue
            st.second_due = None
            sma = st.sma()
            if sma is None or st.closes[-1] <= sma:
                continue
            if self._qty(state, name) <= 0 or st.pending_buy is not None:
                continue
            notional = min(notional, state.cash)
            if notional < MIN_NOTIONAL:
                continue
            st.pending_buy = state.client_id()
            st.pending_bar = n
            orders.append({
                "side": "buy",
                "client_id": st.pending_buy,
                "symbol": name,
                "notional_quote_units": notional,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })

        # 3) Fresh entries: rank qualifying flat symbols by 240-bar momentum.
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
                if st.second_due is not None or st.rest_due_bar is not None:
                    continue
                if n - st.last_exit_bar < COOLDOWN_BARS:
                    continue
                sma = st.sma()
                slow = st.momentum_bps(MOM_SLOW_BARS)
                fast = st.momentum_bps(MOM_FAST_BARS)
                if sma is None or slow is None or fast is None:
                    continue
                if st.closes[-1] <= sma:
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
                first = notional * TRANCHE_FIRST_BPS // 10000
                st.pending_buy = state.client_id()
                st.pending_bar = n
                st.second_due = (n + 1, notional - first)
                orders.append({
                    "side": "buy",
                    "client_id": st.pending_buy,
                    "symbol": name,
                    "notional_quote_units": first,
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
