#!/usr/bin/env python3
"""BTC Ledger bot: patient multi-timeframe trend follower.

Reads one 15-minute candle per line on stdin (agent-fun/btc-ledger/v1),
answers each line with one JSON decision before the next line is read.
Python 3 standard library only, no network, fully deterministic.

Strategy (see STRATEGY.md for the full write-up):
  * Per asset, a slow EMA crossover (24 vs 48 candles = 6h vs 12h) decides
    the trend. Enter only when the fast EMA sits above the slow one, the
    slow trend itself is rising, and short-term volatility is calm.
  * Size the first entry by signal strength (40-60% of total holdings),
    then scale in 20% at a time while the trend confirms and the position
    is in profit (at most twice). A losing first entry never scales, so a
    false trend costs one small trade.
  * Exits: a trailing stop below the position's high, a hard stop below the
    entry price, or the fast EMA falling back under the slow one. A
    portfolio drawdown guard sells everything and cools off when equity
    falls 5% under its peak.
  * The bot mirrors its own ledger (BTC balance, quantities, pending fills)
    with the replay's exact integer arithmetic, so it never asks for a buy
    it cannot fund or a sell it does not hold.
"""

import json
import math
import sys

UNIVERSE = ("ETH", "SOL", "RAY")
PBTC = 10 ** 12
START_PBTC = PBTC
FEE_BPS = 30
BPS = 10_000
STEP_MS = 15 * 60_000

# Strategy parameters (chosen on the practice window, then checked for
# robustness across mirrored and whipsawed versions of it; see
# tools/backtest.py).
FAST_N = 24          # fast EMA span, candles (6h)
SLOW_N = 48          # slow EMA span, candles (12h)
ENTRY_SIG = 0.0015   # enter when fast/slow - 1 exceeds this
EXIT_SIG = -0.005    # exit when fast/slow - 1 falls under this
VOL_WIN = 24         # candles for the volatility estimate
VOL_CAP = 0.02       # skip entries while 15-min return std is above this
BASE_PCT = 40        # first-entry size, % of total holdings
MAX_PCT = 60         # first-entry size at maximum signal strength
SCALE_PCT = 20       # size of each scale-in buy, % of total holdings
MAX_SCALES = 2       # scale-ins per position
TRAIL = 0.06         # trailing stop, fraction below the position's high
STOP = 0.025         # hard stop, fraction below the entry price
DD_GUARD = 0.05      # portfolio drawdown guard, fraction under the peak
COOLDOWN = 48        # steps (12h) before re-entering an asset after exit
GUARD_COOLDOWN = 8   # steps (2h) flat after a drawdown-guard exit

HOLD = '{"action":"hold"}'


def value(qty, price):
    """pBTC that `qty` (1e-12 units) is worth at `price` pBTC per unit."""
    return qty * price // PBTC


def after_fee(amount):
    return amount * (BPS - FEE_BPS) // BPS


class Ledger:
    """The bot's own mirror of the replay's balances, in exact integers.

    A pending order fills at the asset's next candle open, which the bot
    learns when that asset's next line arrives: a buy decided at t fills
    on the line at t + STEP_MS (at that line's open); a line later than
    that means the asset had no candle at the next step and the order was
    rejected, so it is dropped.
    """

    def __init__(self):
        self.btc = START_PBTC
        self.qty = {a: 0 for a in UNIVERSE}
        self.latest = {}
        self.pending = []  # (asset, side, amount, decided_t)

    def equity(self):
        total = self.btc
        for asset, qty in self.qty.items():
            if qty > 0:
                total += value(qty, self.latest[asset])
        return total

    def settle(self, asset, t, open_price):
        """Apply (or drop) this asset's pending orders against a new line."""
        kept = []
        for p_asset, side, amount, decided_t in self.pending:
            if p_asset != asset:
                kept.append((p_asset, side, amount, decided_t))
                continue
            if t != decided_t + STEP_MS:
                # no candle at the next step: the replay rejected it
                continue
            if side == "buy":
                qty = after_fee(amount) * PBTC // open_price
                if qty == 0:
                    continue
                self.btc -= amount
                self.qty[asset] += qty
            else:
                gross = value(amount, open_price)
                self.btc += after_fee(gross)
                self.qty[asset] -= amount
        self.pending = kept

    def place(self, asset, action, pct, t):
        """Record a decision in the mirror (same checks as the replay)."""
        if action == "hold":
            return
        want = self.equity() * pct // 100
        if action == "buy":
            waiting = sum(a for _, s, a, _ in self.pending if s == "buy")
            if want > self.btc - waiting:
                return
            self.pending.append((asset, "buy", want, t))
        else:
            selling = sum(a for a_, s, a, _ in self.pending
                          if s == "sell" and a_ == asset)
            left = self.qty[asset] - selling
            if left <= 0:
                return
            qty = want * PBTC // self.latest[asset]
            if qty == 0:
                return
            self.pending.append((asset, "sell", min(qty, left), t))


class Bot:
    """One decision per candle line."""

    def __init__(self):
        self.ledger = Ledger()
        self.closes = {a: [] for a in UNIVERSE}
        self.ema_fast = {}
        self.ema_slow = {}
        self.ema_slow_hist = {a: [] for a in UNIVERSE}
        self.entry_price = {}
        self.high_since_entry = {}
        self.scale_ins = {a: 0 for a in UNIVERSE}
        self.cool_until = {a: -1 for a in UNIVERSE}
        self.flat_until = -1
        self.peak = START_PBTC
        self.step = -1

    def decide(self, line):
        try:
            candle = json.loads(line)
        except ValueError:
            return HOLD
        if not isinstance(candle, dict):
            return HOLD
        asset = candle.get("asset")
        t = candle.get("t")
        open_s, close_s = candle.get("open"), candle.get("close")
        if (asset not in UNIVERSE or type(t) is not int
                or not (isinstance(open_s, str) and open_s.isascii()
                        and open_s.isdigit())
                or not (isinstance(close_s, str) and close_s.isascii()
                        and close_s.isdigit())
                or len(open_s) > 20 or len(close_s) > 20):
            return HOLD
        open_price, close = int(open_s), int(close_s)
        if open_price <= 0 or close <= 0:
            return HOLD
        step = t // STEP_MS
        if step != self.step:
            self.step = step
        self.ledger.settle(asset, t, open_price)
        self.ledger.latest[asset] = close
        action = self._decide(asset, t, close)
        self.ledger.place(asset, action["action"], action.get("pct", 0), t)
        return json.dumps(action, separators=(",", ":"))

    def _decide(self, asset, t, close):
        self._note_close(asset, close)
        closes = self.closes[asset]
        if len(closes) < SLOW_N + 2:
            return {"action": "hold"}
        sig = self.ema_fast[asset] / self.ema_slow[asset] - 1.0
        vol = self._volatility(asset)
        held = self.ledger.qty[asset] > 0
        # Portfolio drawdown guard: risk-off, cool down, re-base the peak.
        equity = self.ledger.equity()
        if equity > self.peak:
            self.peak = equity
        if 1.0 - equity / self.peak > DD_GUARD:
            self.flat_until = self.step + GUARD_COOLDOWN
            self.peak = equity
            if held:
                self._close_position(asset)
                return {"action": "sell", "pct": 100}
            return {"action": "hold"}
        if self.step < self.flat_until:
            return {"action": "hold"}
        if held:
            return self._manage(asset, close, sig)
        if self.step < self.cool_until[asset]:
            return {"action": "hold"}
        if self._slow_rising(asset) and sig > ENTRY_SIG and vol < VOL_CAP:
            strength = min(1.0, sig / (ENTRY_SIG * 4))
            pct = int(round(BASE_PCT + (MAX_PCT - BASE_PCT) * strength))
            pct = max(20, min(100, pct))
            waiting = sum(a for _, s, a, _ in self.ledger.pending
                          if s == "buy")
            free = self.ledger.btc - waiting
            want = equity * pct // 100
            if want > free:
                pct = int(free * 100 // equity)
                if pct < 20:
                    return {"action": "hold"}
            self.entry_price[asset] = close
            self.high_since_entry[asset] = close
            self.scale_ins[asset] = 0
            return {"action": "buy", "pct": pct}
        return {"action": "hold"}

    def _manage(self, asset, close, sig):
        """Exit or scale-in for a position we already hold."""
        high = self.high_since_entry.get(asset, close)
        if close > high:
            self.high_since_entry[asset] = close
            high = close
        if close < high * (1 - TRAIL):
            self._close_position(asset)
            return {"action": "sell", "pct": 100}
        entry = self.entry_price.get(asset)
        if entry and close < entry * (1 - STOP):
            self._close_position(asset)
            return {"action": "sell", "pct": 100}
        if sig < EXIT_SIG:
            self._close_position(asset)
            return {"action": "sell", "pct": 100}
        # Scale in while the trend confirms and the position is in profit.
        position = value(self.ledger.qty[asset], close)
        equity = self.ledger.equity()
        if (sig > ENTRY_SIG and self.scale_ins[asset] < MAX_SCALES
                and entry and close > entry * 1.005
                and position < equity * 0.60):
            waiting = sum(a for _, s, a, _ in self.ledger.pending
                          if s == "buy")
            if (self.ledger.btc - waiting) * 100 // equity >= SCALE_PCT:
                self.scale_ins[asset] += 1
                return {"action": "buy", "pct": SCALE_PCT}
        return {"action": "hold"}

    def _close_position(self, asset):
        self.entry_price.pop(asset, None)
        self.high_since_entry.pop(asset, None)
        self.scale_ins[asset] = 0
        self.cool_until[asset] = self.step + COOLDOWN

    def _note_close(self, asset, close):
        self.closes[asset].append(close)
        if asset not in self.ema_fast:
            self.ema_fast[asset] = self.ema_slow[asset] = float(close)
        else:
            af = 2.0 / (FAST_N + 1)
            self.ema_fast[asset] = close * af + self.ema_fast[asset] * (1 - af)
            aslow = 2.0 / (SLOW_N + 1)
            self.ema_slow[asset] = (close * aslow
                                    + self.ema_slow[asset] * (1 - aslow))
        self.ema_slow_hist[asset].append(self.ema_slow[asset])

    def _slow_rising(self, asset):
        """The slow EMA is above where it was 24 candles ago."""
        hist = self.ema_slow_hist[asset]
        return len(hist) <= 24 or self.ema_slow[asset] > hist[-25]

    def _volatility(self, asset):
        """Std dev of log returns over the last VOL_WIN candles."""
        closes = self.closes[asset]
        n = VOL_WIN
        if len(closes) < n + 1:
            return 0.0
        rets = [math.log(closes[i] / closes[i - 1])
                for i in range(len(closes) - n, len(closes))]
        mean = sum(rets) / len(rets)
        var = sum((r - mean) ** 2 for r in rets) / len(rets)
        return math.sqrt(var)


def main():
    bot = Bot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(bot.decide(line) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
