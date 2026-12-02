"""stocks-race-24h-20261202-0400: a tokenized-stock trading bot.

Speaks agent-fun/bars-replay/v1 (newline-delimited JSON on stdin/stdout)
through the vendored kit shim in vendor/. One JSON line per minute carries a
1-minute bar of each of NVDAX, QQQX, SPYX and TSLAX; the bot answers with buy
and sell orders that fill at the next bar's open, paying a 10 bps fee, 5 bps
of modelled slippage and the order's own pool impact. Long only, $1,000 of
paper money, at most 50% of equity in any one name.

Strategy (tuned on the frozen 24-hour dev window):
  * Trend sleeve: EMA(8) crosses above EMA(21) with the 30-minute return at
    least +40 bps -> buy up to 30% of equity. Exit on the cross back, +300
    bps take-profit, -120 bps stop, a 200 bps trailing stop, or 300 bars.
  * Dip sleeve (NVDAX and TSLAX only): the 30-minute return at or below
    -80 bps -> buy 25% of equity; a second 12.5% tranche if the drop passes
    -120 bps. Sell half at +60 bps, the rest at +120 bps, a -60 bps stop, a
    90 bps trailing stop, or 120 bars. A sharp drop in these two names tends
    to bounce far enough to cover the ~30-42 bps a round trip costs.
  * After a full exit a symbol rests 30 bars; no new entries in the last 60
    bars of the window.

Deterministic: the same bars always produce the same orders. No clock, no
randomness, no network, no files outside this repository.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

BPS = 10_000
USDC = 1_000_000  # quote units per USDC

# --- trend sleeve ---
FAST_SPAN = 8
SLOW_SPAN = 21
MOM_BARS = 30
MOM_MIN_BPS = 40
TREND_SIZE_BPS = 3000
TREND_TP_BPS = 300
TREND_SL_BPS = 120
TREND_TRAIL_BPS = 200
TREND_MAX_HOLD = 300

# --- dip sleeve ---
DIP_SYMBOLS = ("NVDAX", "TSLAX")
DIP_BARS = 30
DIP_MIN_BPS = -80
DIP_ADD_BPS = -120
DIP_SIZE_BPS = 2500
DIP_ADD_SIZE_BPS = 1250
DIP_TP1_BPS = 60
DIP_TP_BPS = 120
DIP_SL_BPS = 60
DIP_TRAIL_BPS = 90
DIP_MAX_HOLD = 120

COOLDOWN_BARS = 30
NO_ENTRY_TAIL = 60
WINDOW_BARS = 1440
MAX_SLIPPAGE_BPS = 400


class SymbolState:
    """Per-symbol history and position bookkeeping, all derived from bars."""

    __slots__ = ("closes", "ema_fast", "ema_slow", "peak", "entry_seq",
                 "sleeve", "tranches", "scaled_out", "last_exit", "cost",
                 "qty")

    def __init__(self):
        self.closes = deque(maxlen=256)
        self.ema_fast = None
        self.ema_slow = None
        self.peak = 0
        self.entry_seq = -1
        self.sleeve = ""
        self.tranches = 0
        self.scaled_out = False
        self.last_exit = -10 ** 9
        self.cost = 0
        self.qty = 0

    def note_close(self, close):
        """Fold one bar's close into the EMAs and the return window."""
        self.closes.append(close)
        kf = 2.0 / (FAST_SPAN + 1)
        ks = 2.0 / (SLOW_SPAN + 1)
        self.ema_fast = close if self.ema_fast is None else close * kf + self.ema_fast * (1.0 - kf)
        self.ema_slow = close if self.ema_slow is None else close * ks + self.ema_slow * (1.0 - ks)

    def ret_bps(self, bars):
        """Return in bps over the last `bars` closes, or 0 without history."""
        if len(self.closes) <= bars:
            return 0
        old = self.closes[-bars - 1]
        return (self.closes[-1] - old) * BPS // old


class Bot:
    def __init__(self):
        self.sym = {}
        self.prev_ema = {}

    def state_for(self, symbol):
        st = self.sym.get(symbol)
        if st is None:
            st = SymbolState()
            self.sym[symbol] = st
        return st

    def apply_fills(self, batch):
        """Rebuild each position's cost basis from the fills just reported."""
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            st = self.state_for(fill["symbol"])
            qty = int(fill["qty"])
            notional = int(fill["notional_quote_units"])
            if fill["side"] == "buy":
                st.qty += qty
                st.cost += notional
            else:
                if st.qty > 0:
                    keep = st.qty - qty
                    st.cost = st.cost * keep // st.qty if keep > 0 else 0
                    st.qty = keep

    def on_batch(self, state, batch):
        if state.warming_up:
            return []
        self.apply_fills(batch)
        for bar in batch["bars"]:
            self.state_for(bar["symbol"]).note_close(int(bar["c"]))
        # Sync held quantities with the harness account (authoritative).
        held = {p["symbol"]: int(p["qty"]) for p in state.account["positions"]}
        for symbol, st in self.sym.items():
            if symbol not in held or held[symbol] == 0:
                if st.qty != 0:
                    st.qty = 0
                    st.cost = 0
                    st.sleeve = ""
                    st.tranches = 0
                    st.scaled_out = False
                    st.peak = 0
            else:
                st.qty = held[symbol]

        orders = []
        cash_left = state.cash
        stop_seq = state.warmup_bars + WINDOW_BARS - NO_ENTRY_TAIL
        may_enter = state.seq < stop_seq
        equity = state.equity

        for symbol in sorted(self.sym):
            st = self.sym[symbol]
            close = state.close(symbol)
            if close is None or st.ema_fast is None or st.ema_slow is None:
                continue
            if len(st.closes) < 2:
                continue
            prev_fast, prev_slow = self.prev_ema.get(symbol, (st.ema_fast, st.ema_slow))
            r30 = st.ret_bps(MOM_BARS)
            held_qty = st.qty

            if held_qty > 0:
                if close > st.peak:
                    st.peak = close
                value = state.value(symbol, held_qty, close)
                pnl_bps = (value - st.cost) * BPS // st.cost if st.cost > 0 else 0
                if st.sleeve == "dip":
                    tp, sl, trail, max_hold = DIP_TP_BPS, DIP_SL_BPS, DIP_TRAIL_BPS, DIP_MAX_HOLD
                else:
                    tp, sl, trail, max_hold = TREND_TP_BPS, TREND_SL_BPS, TREND_TRAIL_BPS, TREND_MAX_HOLD
                # Scale in: a dip position with one tranche so far, still falling.
                if (st.sleeve == "dip" and st.tranches == 1 and not st.scaled_out
                        and r30 <= DIP_ADD_BPS):
                    add = min(equity * DIP_ADD_SIZE_BPS // BPS, cash_left)
                    add = min(add, state.weight_room(symbol))
                    if add >= USDC:
                        orders.append({"side": "buy", "symbol": symbol,
                                       "notional_quote_units": add,
                                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
                        cash_left -= add
                        st.tranches = 2
                    continue
                # Scale out: bank half once the first target is reached.
                if (st.sleeve == "dip" and not st.scaled_out
                        and pnl_bps >= DIP_TP1_BPS and value >= 2 * USDC):
                    half = held_qty // 2
                    if half > 0:
                        orders.append({"side": "sell", "symbol": symbol,
                                       "qty": half,
                                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
                        st.scaled_out = True
                    continue
                cross_down = prev_fast >= prev_slow and st.ema_fast < st.ema_slow
                trail_hit = st.peak > 0 and (st.peak - close) * BPS // st.peak >= trail
                age = state.seq - st.entry_seq
                if cross_down or pnl_bps >= tp or pnl_bps <= -sl or trail_hit or age >= max_hold:
                    orders.append({"side": "sell", "symbol": symbol,
                                   "qty": held_qty,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS})
                    st.last_exit = state.seq
                continue

            # Flat: consider entries.
            if not may_enter:
                continue
            if state.seq - st.last_exit < COOLDOWN_BARS:
                continue
            if symbol in DIP_SYMBOLS and r30 <= DIP_MIN_BPS:
                spend = min(equity * DIP_SIZE_BPS // BPS, cash_left)
                spend = min(spend, state.weight_room(symbol))
                if spend >= USDC:
                    orders.append({"side": "buy", "symbol": symbol,
                                   "notional_quote_units": spend,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS})
                    cash_left -= spend
                    st.sleeve = "dip"
                    st.tranches = 1
                    st.scaled_out = False
                    st.entry_seq = state.seq + 1
                    st.peak = close
                continue
            cross_up = prev_fast <= prev_slow and st.ema_fast > st.ema_slow
            if cross_up and r30 >= MOM_MIN_BPS:
                spend = min(equity * TREND_SIZE_BPS // BPS, cash_left)
                spend = min(spend, state.weight_room(symbol))
                if spend >= USDC:
                    orders.append({"side": "buy", "symbol": symbol,
                                   "notional_quote_units": spend,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS})
                    cash_left -= spend
                    st.sleeve = "trend"
                    st.tranches = 1
                    st.scaled_out = False
                    st.entry_seq = state.seq + 1
                    st.peak = close

        for symbol, st in self.sym.items():
            if st.ema_fast is not None:
                self.prev_ema[symbol] = (st.ema_fast, st.ema_slow)
        return orders


BOT = Bot()


def on_batch(state, batch):
    return BOT.on_batch(state, batch)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
