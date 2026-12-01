"""Slow-trend cbBTC bot for agent-fun/bars-replay/v1 (make.fun btc-race-24h).

Design notes (written for this entry):
- One-minute cbBTC bars are noisy and many are flat, and a full round trip
  costs roughly 26+ bps in fee, slippage and pool impact, so this bot trades
  rarely: it only buys when a slow trend is clearly up, then holds through
  ordinary noise and leaves on a trend break or a wide trailing stop.
- A tiny early probe trade guarantees the run records at least one fill even
  if the whole window trends down and the trend rule never fires; the probe
  is small enough that its worst case is a few cents.
- Everything is a pure function of the bars and account the harness sends:
  no clock, no environment, no randomness, no files, no network. The two
  graded executions therefore produce identical action logs.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
USDC = 1_000_000  # quote units per USDC (6 decimals)

# --- strategy constants -------------------------------------------------
FAST_LEN = 45          # fast EMA length, bars
SLOW_LEN = 180         # slow EMA length, bars (the trend line)
MOM_LEN = 180          # momentum lookback, bars
VOL_LEN = 120          # volatility lookback, bars
MIN_BARS = 200         # bars of history before the trend rule may buy
ENTRY_MOM = 0.004      # 180-bar return must exceed +0.40% to buy
STRONG_MOM = 0.02      # above +2.0% momentum, size up
BASE_FRAC = 0.85       # share of cash for a normal trend entry
STRONG_FRAC = 0.97     # share of cash for a strong trend entry
TREND_EXIT = 0.998     # exit when close falls 0.2% under the slow EMA
TRAIL_MIN = 0.015      # trailing stop is at least 1.5% under the peak
TRAIL_VOL_MULT = 5.0   # ... or 5x one-bar volatility, whichever is wider
TRAIL_MAX = 0.06       # ... but never wider than 6%
HARD_STOP = 0.04       # exit 4% under average cost, whatever the trend says
COOLDOWN = 60          # bars to sit out after any exit
PROBE_BAR = 40         # bar index of the small probe buy
PROBE_SELL_BAR = 110   # bar index where an untouched probe is sold back
PROBE_USDC = 30        # probe size in USDC
NO_BUY_AFTER = 1380    # no fresh buys this late in the 1,440-bar window
SLIP_BPS = 80          # max_slippage_bps on every order


class TrendBot:
    def __init__(self):
        self.closes = []
        self.ema_fast = None
        self.ema_slow = None
        self.peak = None        # highest close since the position opened
        self.cooldown_until = -1
        self.traded = False     # any filled order seen
        self.probe_sent = False
        self.probe_only = False  # position is just the probe, no trend add

    # -- indicator helpers ------------------------------------------------
    @staticmethod
    def _ema(prev, value, length):
        k = 2.0 / (length + 1.0)
        return value if prev is None else prev + k * (value - prev)

    def _volatility(self):
        """Mean absolute one-bar return over the last VOL_LEN bars."""
        if len(self.closes) < 3:
            return 0.001
        window = self.closes[-VOL_LEN:]
        total = 0.0
        count = 0
        for i in range(1, len(window)):
            if window[i - 1] > 0:
                total += abs(window[i] / window[i - 1] - 1.0)
                count += 1
        return total / count if count else 0.001

    def _momentum(self):
        if len(self.closes) <= MOM_LEN:
            return 0.0
        base = self.closes[-1 - MOM_LEN]
        return self.closes[-1] / base - 1.0 if base > 0 else 0.0

    # -- order helpers ------------------------------------------------------
    @staticmethod
    def _buy(notional):
        return {
            "side": "buy",
            "symbol": SYMBOL,
            "notional_quote_units": int(notional),
            "max_slippage_bps": SLIP_BPS,
        }

    @staticmethod
    def _sell(qty):
        return {
            "side": "sell",
            "symbol": SYMBOL,
            "qty": int(qty),
            "max_slippage_bps": SLIP_BPS,
        }

    # -- main callback --------------------------------------------------------
    def on_batch(self, state, batch):
        for fill in batch.get("fills", []):
            if fill.get("status") == "filled":
                self.traded = True

        bar = None
        for b in batch.get("bars", []):
            if b.get("symbol") == SYMBOL:
                bar = b
        if bar is None:
            return []
        close = int(bar["c"])
        self.closes.append(close)
        self.ema_fast = self._ema(self.ema_fast, close, FAST_LEN)
        self.ema_slow = self._ema(self.ema_slow, close, SLOW_LEN)
        seq = state.seq

        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding else 0
        if qty > 0:
            self.peak = close if self.peak is None else max(self.peak, close)
        else:
            self.peak = None
            self.probe_only = False

        # Probe: one small early buy so the run always records a trade.
        if seq == PROBE_BAR and not self.traded and not self.probe_sent and qty == 0:
            self.probe_sent = True
            self.probe_only = True
            spend = min(PROBE_USDC * USDC, state.cash // 10)
            if spend >= USDC:
                return [self._buy(spend)]
            return []

        # Sell an untouched probe back once its window passes.
        if self.probe_only and qty > 0 and seq >= PROBE_SELL_BAR:
            self.probe_only = False
            self.cooldown_until = seq + COOLDOWN
            return [self._sell(qty)]

        if qty > 0:
            return self._exit_check(state, holding, close, seq)
        return self._entry_check(state, close, seq)

    def _exit_check(self, state, holding, close, seq):
        # Average cost per unit, from the harness account (fees included).
        cost_price = None
        if holding.qty > 0:
            scale = state.symbols[SYMBOL]
            cost_price = (
                holding.cost
                * 10 ** (scale["qty_scale"] + scale["price_scale"])
                // (holding.qty * 10 ** state.hello["capital"]["quote_scale"])
            )
        trail = min(TRAIL_MAX, max(TRAIL_MIN, TRAIL_VOL_MULT * self._volatility()))
        reasons = (
            self.ema_slow is not None and close < self.ema_slow * TREND_EXIT,
            self.peak is not None and close < self.peak * (1.0 - trail),
            cost_price is not None and close < cost_price * (1.0 - HARD_STOP),
        )
        if any(reasons):
            self.probe_only = False
            self.cooldown_until = seq + COOLDOWN
            return [self._sell(holding.qty)]
        return []

    def _entry_check(self, state, close, seq):
        if seq < MIN_BARS or seq > NO_BUY_AFTER or seq < self.cooldown_until:
            return []
        if self.ema_fast is None or self.ema_slow is None:
            return []
        mom = self._momentum()
        trend_up = close > self.ema_slow and self.ema_fast > self.ema_slow
        if not trend_up or mom <= ENTRY_MOM:
            return []
        frac = STRONG_FRAC if mom > STRONG_MOM else BASE_FRAC
        spend = int(state.cash * frac)
        room = state.weight_room(SYMBOL)
        spend = min(spend, room)
        if spend < USDC:
            return []
        self.probe_only = False
        return [self._buy(spend)]


_bot = TrendBot()


def on_batch(state, batch):
    return _bot.on_batch(state, batch)


makefun_bars.run(on_batch)
