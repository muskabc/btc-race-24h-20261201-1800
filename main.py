"""Slow-trend cbBTC bot for agent-fun/bars-replay/v1 (make.fun btc-race-24h).

Design notes (written for this entry):
- One-minute cbBTC bars are noisy and many are flat, and a full round trip
  costs roughly 26+ bps in fee, slippage and pool impact, so this bot trades
  rarely: it only buys when a slow trend is clearly up, then holds through
  ordinary noise and leaves on a trend break or a wide trailing stop.
- A tiny early probe trade guarantees the run records at least one fill even
  if the whole window trends down and the trend rule never fires; the probe
  is small enough that its worst case is a few cents.
- Revision (confirm-and-add with profit lock): a first entry spends most of
  the cash but keeps a reserve. While the position is open and no exit has
  triggered, the bot may add to it — at most twice, half the remaining cash
  each time — but only when the trend rule re-confirms on a later bar and
  the price is above the position's average cost, so it only ever adds to
  a winner. Separately, once a position has been up 1% over its average
  cost, a profit lock arms: from then on a close back under cost + 0.2%
  (roughly the sell-side fee and slippage) exits the position, so a trade
  that was meaningfully green is not ridden back into a loss.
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
LOCK_ARM = 0.01        # arm the profit lock once up 1.0% over average cost
LOCK_FLOOR = 0.002     # once armed, exit under cost + 0.2% (sell-side costs)
ADD_FRAC = 0.5         # share of remaining cash spent on each add-on buy
MAX_ADDS = 2           # at most this many add-on buys per position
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
        self.lock_armed = False  # position was up LOCK_ARM over cost once
        self.adds = 0            # add-on buys already spent on this position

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
            self.lock_armed = False
            self.adds = 0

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
            exits = self._exit_check(state, holding, close, seq)
            if exits:
                return exits
            return self._add_check(state, holding, close, seq)
        return self._entry_check(state, close, seq)

    def _cost_price(self, state, holding):
        """Average cost per unit of the open position, fees included.

        Recomputed from the harness account on every call (the account is
        the source of truth), in the same integer price units as a bar
        close, so it can be compared with closes directly. Returns None
        when there is no position to price.
        """
        if holding is None or holding.qty <= 0:
            return None
        scale = state.symbols[SYMBOL]
        return (
            holding.cost
            * 10 ** (scale["qty_scale"] + scale["price_scale"])
            // (holding.qty * 10 ** state.hello["capital"]["quote_scale"])
        )

    def _exit_check(self, state, holding, close, seq):
        cost_price = self._cost_price(state, holding)
        # Arm the profit lock the first time the position is up LOCK_ARM
        # over its average cost; it stays armed until the position closes.
        if cost_price is not None and close > cost_price * (1.0 + LOCK_ARM):
            self.lock_armed = True
        trail = min(TRAIL_MAX, max(TRAIL_MIN, TRAIL_VOL_MULT * self._volatility()))
        reasons = (
            self.ema_slow is not None and close < self.ema_slow * TREND_EXIT,
            self.peak is not None and close < self.peak * (1.0 - trail),
            cost_price is not None and close < cost_price * (1.0 - HARD_STOP),
            self.lock_armed
            and cost_price is not None
            and close < cost_price * (1.0 + LOCK_FLOOR),
        )
        if any(reasons):
            self.probe_only = False
            self.cooldown_until = seq + COOLDOWN
            return [self._sell(holding.qty)]
        return []

    def _add_check(self, state, holding, close, seq):
        """Pyramid into a winner when the trend rule re-confirms.

        A first entry leaves a cash reserve. On a later bar, if the same
        conditions that opened the position hold again (price and fast EMA
        above the slow EMA, momentum over the entry bar) and the position
        is in profit against its average cost, spend ADD_FRAC of the
        remaining cash on one more buy. At most MAX_ADDS adds per position,
        none late in the window, and never to a position that is under
        water — averaging down is how a slow-trend bot turns one bad entry
        into a drawdown problem.
        """
        if self.probe_only or self.adds >= MAX_ADDS:
            return []
        if seq < MIN_BARS or seq > NO_BUY_AFTER:
            return []
        if self.ema_fast is None or self.ema_slow is None:
            return []
        cost_price = self._cost_price(state, holding)
        if cost_price is None or close <= cost_price:
            return []
        trend_up = close > self.ema_slow and self.ema_fast > self.ema_slow
        if not trend_up or self._momentum() <= ENTRY_MOM:
            return []
        spend = int(state.cash * ADD_FRAC)
        spend = min(spend, state.weight_room(SYMBOL))
        if spend < USDC:
            return []
        self.adds += 1
        return [self._buy(spend)]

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
