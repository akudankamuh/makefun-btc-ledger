#!/usr/bin/env python3
"""Local backtest for the BTC Ledger bot: an exact integer replica of the
house ledger engine (see kit RULES.txt / sim/btc-ledger/ledger.ts), plus
strategy definitions and a small parameter sweep harness.

Usage:
    python3 tools/backtest.py                 # run all strategies on practice data
    python3 tools/backtest.py --sweep         # parameter sweep of the main strategy
    python3 tools/backtest.py --slices        # run main strategy on each 1-day slice

Data: kit dataset/candles/*.ndjson.gz (USD, scale 1e12), quoted into pBTC
exactly as the harness does (o = floor(o_a * 1e12 / o_btc), etc.).
"""
import gzip
import json
import math
import os
import subprocess
import sys

KIT = os.path.expanduser(
    "~/workspace/makefun/kits/btc-ledger/"
    "u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4-kit")
UNIVERSE = ["ETH", "SOL", "RAY"]
PBTC = 10 ** 12
START = PBTC
FEE_BPS = 30
BPS = 10000
STEP_MS = 15 * 60_000


def load_pbtc_candles():
    """Return steps: list of 288 steps, each a list of dicts {asset,t,o,h,l,c}
    with prices in pBTC (ints), in universe order."""
    series = {}
    for a in ["BTC"] + UNIVERSE:
        rows = [json.loads(l) for l in
                gzip.open(os.path.join(KIT, "dataset", "candles", f"{a}.ndjson.gz"), "rt")]
        series[a] = rows
    btc = series["BTC"]
    steps = []
    for k in range(288):
        step = []
        for a in UNIVERSE:
            qa, qb = series[a][k], btc[k]
            assert qa["t"] == qb["t"]
            o = int(qa["o"]) * PBTC // int(qb["o"])
            c = int(qa["c"]) * PBTC // int(qb["c"])
            h = max(o, c, int(qa["h"]) * PBTC // int(qb["l"]))
            l = min(o, c, int(qa["l"]) * PBTC // int(qb["h"]))
            step.append({"asset": a, "t": qa["t"], "o": o, "h": h, "l": l, "c": c})
        steps.append(step)
    return steps


def value(qty, price):
    return qty * price // PBTC


def after_fee(x):
    return x * (BPS - FEE_BPS) // BPS


class Engine:
    """Exact replica of LedgerEngine (integer math only)."""

    def __init__(self, steps):
        self.steps = steps
        self.btc = START
        self.qty = {a: 0 for a in UNIVERSE}
        self.latest = {}
        self.pending = []  # (asset, side, amount, step)
        self.curve = [START]
        self.trades = 0

    def equity(self):
        e = self.btc
        for a, q in self.qty.items():
            if q > 0:
                e += value(q, self.latest[a])
        return e

    def fill(self, step):
        opens = {cd["asset"]: cd["o"] for cd in step}
        for asset, side, amount, _k in self.pending:
            op = opens.get(asset)
            if op is None:
                continue
            if side == "buy":
                q = after_fee(amount) * PBTC // op
                if q == 0:
                    continue
                self.btc -= amount
                self.qty[asset] += q
            else:
                gross = value(amount, op)
                self.btc += after_fee(gross)
                self.qty[asset] -= amount
            self.trades += 1
        self.pending = []

    def decide(self, k, cd, action):
        if action.get("action") == "hold":
            return
        if k == len(self.steps) - 1:
            return
        pct = action.get("pct")
        if not isinstance(pct, int) or not (20 <= pct <= 100):
            return
        want = self.equity() * pct // 100
        if action["action"] == "buy":
            waiting = sum(a for _, s, a, _ in self.pending if s == "buy")
            if want > self.btc - waiting:
                return
            self.pending.append((cd["asset"], "buy", want, k))
        elif action["action"] == "sell":
            selling = sum(a for as_, s, a, _ in self.pending
                          if s == "sell" and as_ == cd["asset"])
            left = self.qty[cd["asset"]] - selling
            if left <= 0:
                return
            q = want * PBTC // cd["c"]
            if q == 0:
                return
            self.pending.append((cd["asset"], "sell", min(q, left), k))

    def run(self, decide_fn):
        for k, step in enumerate(self.steps):
            self.fill(step)
            for cd in step:
                self.latest[cd["asset"]] = cd["c"]
                self.decide(k, cd, decide_fn(k, cd))
            self.curve.append(self.equity())
        self.pending = []
        for a in UNIVERSE:
            q = self.qty[a]
            if q == 0:
                continue
            gross = value(q, self.latest[a])
            self.btc += after_fee(gross)
            self.qty[a] = 0
        self.curve.append(self.btc)

    def score(self):
        peak = self.curve[0]
        num, den = 1, 1
        for e in self.curve:
            if e > peak:
                peak = e
            if e * den < num * peak:
                num, den = e, peak
        final = self.curve[-1]
        return {
            "final": final,
            "score": final * num // den,
            "drawdown_ppm": (den - num) * 1_000_000 // den,
            "trades": self.trades,
        }


def fmt(r):
    return ("F=%.6f BTC  D=%.2f%%  score=%.6f BTC  trades=%d"
            % (r["final"] / PBTC, r["drawdown_ppm"] / 1e4,
               r["score"] / PBTC, r["trades"]))


# ---------------------------------------------------------------- baselines
def hold_decide(k, cd):
    return {"action": "hold"}


class Momentum1:
    """Baseline twin: buy 20% on an up candle when flat, sell 100% on a down
    candle when holding. Tracks fills like the kit baseline."""

    def __init__(self):
        self.held = {a: False for a in UNIVERSE}
        self.pending = {}

    def __call__(self, k, cd):
        a = cd["asset"]
        t = cd["t"]
        if a in self.pending and t == self.pending[a][1] + STEP_MS:
            self.held[a] = self.pending[a][0] == "buy"
        self.pending.pop(a, None)
        if cd["c"] > cd["o"] and not self.held[a]:
            self.pending[a] = ("buy", t)
            return {"action": "buy", "pct": 20}
        if cd["c"] < cd["o"] and self.held[a]:
            self.pending[a] = ("sell", t)
            return {"action": "sell", "pct": 100}
        return {"action": "hold"}


# ------------------------------------------------------- strategy under test
class TrendBot:
    """Multi-timeframe trend follower + volatility filter + drawdown guard.

    Own-ledger mirror: tracks BTC balance, quantities, pending fills and the
    equity peak, so every decision is made against the same numbers the
    replay uses (buys never exceed available BTC, sells never exceed the
    position, and the guard sees the real equity curve).

    Signal modes:
      - "ema": fast EMA / slow EMA - 1 (spans in candles)
      - "ret": close / close[N] - 1 (N-candle log-return momentum)
    Exits use hysteresis (exit threshold below the entry threshold) plus a
    wide trailing stop and a portfolio drawdown guard, so 15-minute noise
    does not shake the bot out of a real trend. A re-entry cooldown after
    any exit stops fee bleed from whipsaw.
    """

    def __init__(self, fast=8, slow=32, entry=0.0015, exit_=-0.001,
                 vol_win=24, vol_cap=0.02, base_pct=40, max_pct=80,
                 dd_guard=0.04, trail=0.03, mode="ema", ret_n=48,
                 cooldown=16, slow_filter=True, stop=0.025):
        self.mode = mode
        self.ret_n = ret_n
        self.cooldown = cooldown
        self.cool_until = {a: -1 for a in UNIVERSE}
        self.slow_filter = slow_filter
        self.stop = stop
        self.ema_s_hist = {a: [] for a in UNIVERSE}
        self.scale_ins = {a: 0 for a in UNIVERSE}  # adds after the first buy
        self.fast_n, self.slow_n = fast, slow
        self.entry, self.exit_ = entry, exit_
        self.vol_win, self.vol_cap = vol_win, vol_cap
        self.base_pct, self.max_pct = base_pct, max_pct
        self.dd_guard, self.trail = trail, trail
        # own ledger mirror
        self.btc = START
        self.qty = {a: 0 for a in UNIVERSE}
        self.pending = []  # (asset, side, amount, step)
        self.latest = {}
        self.peak = START
        self.flat_until = -1  # step index; guard cooldown
        # per-asset series
        self.closes = {a: [] for a in UNIVERSE}
        self.ema_f = {}
        self.ema_s = {}
        self.entry_price = {}  # asset -> close at entry (for trailing stop)
        self.high_since_entry = {}
        self.step = -1

    # -- own ledger mirror (same arithmetic as the engine) ----------------
    def _equity(self):
        e = self.btc
        for a, q in self.qty.items():
            if q > 0:
                e += value(q, self.latest[a])
        return e

    def _fill(self, step):
        opens = {cd["asset"]: cd["o"] for cd in step}
        kept = []
        for asset, side, amount, _k in self.pending:
            op = opens.get(asset)
            if op is None:
                # the replay rejects an order whose asset has no candle at
                # the next step (no_candle): it is gone, not kept waiting
                continue
            if side == "buy":
                q = after_fee(amount) * PBTC // op
                if q == 0:
                    continue
                self.btc -= amount
                self.qty[asset] += q
            else:
                gross = value(amount, op)
                self.btc += after_fee(gross)
                self.qty[asset] -= amount
        self.pending = kept

    def _apply_decision(self, k, cd, action):
        if action.get("action") == "hold":
            return
        pct = action.get("pct")
        if not isinstance(pct, int) or not (20 <= pct <= 100):
            return
        want = self._equity() * pct // 100
        if action["action"] == "buy":
            waiting = sum(a for _, s, a, _ in self.pending if s == "buy")
            if want > self.btc - waiting:
                return
            self.pending.append((cd["asset"], "buy", want, k))
        else:
            selling = sum(a for as_, s, a, _ in self.pending
                          if s == "sell" and as_ == cd["asset"])
            left = self.qty[cd["asset"]] - selling
            if left <= 0:
                return
            q = want * PBTC // cd["c"]
            if q == 0:
                return
            self.pending.append((cd["asset"], "sell", min(q, left), k))

    # -- signal ------------------------------------------------------------
    def _update_series(self, cd):
        a = cd["asset"]
        c = cd["c"]
        self.closes[a].append(c)
        if a not in self.ema_f:
            self.ema_f[a] = self.ema_s[a] = float(c)
            self.ema_s_hist[a].append(self.ema_s[a])
            return
        af = 2.0 / (self.fast_n + 1)
        as_ = 2.0 / (self.slow_n + 1)
        self.ema_f[a] = c * af + self.ema_f[a] * (1 - af)
        self.ema_s[a] = c * as_ + self.ema_s[a] * (1 - as_)
        self.ema_s_hist[a].append(self.ema_s[a])

    def _vol(self, a):
        cs = self.closes[a]
        n = self.vol_win
        if len(cs) < n + 1:
            return 0.0
        rets = [math.log(cs[i] / cs[i - 1]) for i in range(len(cs) - n, len(cs))]
        m = sum(rets) / len(rets)
        var = sum((r - m) ** 2 for r in rets) / len(rets)
        return math.sqrt(var)

    def decide(self, k, cd):
        """Decide, then mirror the decision into the bot's own ledger so
        the next line sees the same balances the replay will have."""
        action = self._decide_raw(k, cd)
        self._apply_decision(k, cd, action)
        return action

    def _decide_raw(self, k, cd):
        if k != self.step:
            self.step = k
            # fills happen at this step's opens, before any line
            step = self._current_step
            self._fill(step)
        a = cd["asset"]
        self.latest[a] = cd["c"]
        self._update_series(cd)
        cs = self.closes[a]
        need = self.ret_n + 1 if self.mode == "ret" else self.slow_n + 2
        if len(cs) < need:
            return {"action": "hold"}
        if self.mode == "ret":
            sig = cs[-1] / cs[-1 - self.ret_n] - 1.0
        else:
            sig = self.ema_f[a] / self.ema_s[a] - 1.0
        vol = self._vol(a)
        held = self.qty[a] > 0
        # equity peak / drawdown guard (mirror of the scored curve)
        eq = self._equity()
        if eq > self.peak:
            self.peak = eq
        dd = 1.0 - eq / self.peak
        if dd > self.dd_guard:
            # risk-off: close everything, cool down for 8 steps (2h), and
            # re-base the peak so the guard can re-arm from the new level
            # (otherwise a flat bot would sit out forever: flat equity
            # never recovers toward the old peak)
            self.flat_until = k + 8
            self.peak = eq
            if held:
                return {"action": "sell", "pct": 100}
            return {"action": "hold"}
        if k < self.flat_until:
            return {"action": "hold"}
        # trailing stop on the position
        if held:
            hi = self.high_since_entry.get(a, cd["c"])
            if cd["c"] > hi:
                self.high_since_entry[a] = cd["c"]
                hi = cd["c"]
            if cd["c"] < hi * (1 - self.trail):
                self.entry_price.pop(a, None)
                self.high_since_entry.pop(a, None)
                self.scale_ins[a] = 0
                self.cool_until[a] = k + self.cooldown
                return {"action": "sell", "pct": 100}
            if self.entry_price.get(a) and cd["c"] < self.entry_price[a] * (1 - self.stop):
                # hard stop: never let one trade bleed past `stop` from entry
                self.entry_price.pop(a, None)
                self.high_since_entry.pop(a, None)
                self.scale_ins[a] = 0
                self.cool_until[a] = k + self.cooldown
                return {"action": "sell", "pct": 100}
            if sig < self.exit_:
                self.entry_price.pop(a, None)
                self.high_since_entry.pop(a, None)
                self.scale_ins[a] = 0
                self.cool_until[a] = k + self.cooldown
                return {"action": "sell", "pct": 100}
            # (a slow-EMA-turn exit was tried and removed: the 24-step
            # slow-EMA comparison wiggles on noise and churns exits)
            # scale in: the trend is confirmed and the position is already
            # in profit — add 20% of holdings (at most twice). A losing
            # first entry never scales, so a bad regime costs one small
            # trade instead of one big one.
            pos_val = value(self.qty[a], cd["c"])
            eq = self._equity()
            if (sig > self.entry and self.scale_ins[a] < 2
                    and self.entry_price.get(a)
                    and cd["c"] > self.entry_price[a] * 1.005
                    and pos_val < eq * 0.60):
                waiting = sum(x for _, s, x, _ in self.pending if s == "buy")
                free = self.btc - waiting
                if free * 100 // eq >= 20:
                    self.scale_ins[a] += 1
                    return {"action": "buy", "pct": 20}
            return {"action": "hold"}
        # flat: enter on a confirmed uptrend, size by signal strength,
        # throttled when the asset is choppy; respect the re-entry cooldown
        if k < self.cool_until[a]:
            return {"action": "hold"}
        if self.slow_filter and self.mode == "ema":
            hist = self.ema_s_hist[a]
            if len(hist) > 24 and not (self.ema_s[a] > hist[-25]):
                # the slow trend itself is not rising: a fast crossover
                # here is a bounce in a downtrend, not a new uptrend
                return {"action": "hold"}
        if sig > self.entry and vol < self.vol_cap:
            strength = min(1.0, sig / (self.entry * 4))
            pct = int(round(self.base_pct + (self.max_pct - self.base_pct) * strength))
            pct = max(20, min(100, pct))
            # never commit more BTC than is free (pending buys included)
            waiting = sum(x for _, s, x, _ in self.pending if s == "buy")
            free = self.btc - waiting
            want = self._equity() * pct // 100
            if want > free:
                pct = int(free * 100 // self._equity())
                if pct < 20:
                    return {"action": "hold"}
            self.entry_price[a] = cd["c"]
            self.high_since_entry[a] = cd["c"]
            self.scale_ins[a] = 0
            return {"action": "buy", "pct": pct}
        return {"action": "hold"}

    # the backtest drives the bot step by step; the bot needs the step's
    # opens to mirror fills, so the driver sets _current_step first.
    _current_step = []


def run_strategy(steps, maker, **kw):
    bot = maker(**kw) if isinstance(maker, type) else maker
    eng = Engine(steps)

    def decide(k, cd):
        if isinstance(bot, TrendBot):
            bot._current_step = steps[k]
        return bot.decide(k, cd) if hasattr(bot, "decide") else bot(k, cd)

    eng.run(decide)
    return eng.score()


def run_mainpy_subprocess(steps):
    """Feed the practice window through the real main.py and score it."""
    lines = []
    for step in steps:
        for cd in step:
            lines.append(json.dumps(
                {"asset": cd["asset"], "t": cd["t"], "open": str(cd["o"]),
                 "high": str(cd["h"]), "low": str(cd["l"]),
                 "close": str(cd["c"]), "volume": "0"},
                separators=(",", ":")))
    inp = "\n".join(lines) + "\n"
    main = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "main.py")
    outs = []
    for _ in range(2):
        p = subprocess.run([sys.executable, main], input=inp,
                           capture_output=True, text=True, timeout=120)
        assert p.returncode == 0, p.stderr[-2000:]
        outs.append(p.stdout)
    assert outs[0] == outs[1], "main.py is not deterministic"
    eng = Engine(steps)
    answers = [json.loads(l) for l in outs[0].splitlines()]
    assert len(answers) == len(lines), (len(answers), len(lines))
    it = iter(answers)
    eng.run(lambda k, cd: next(it))
    return eng.score()


def main():
    steps = load_pbtc_candles()
    # The chosen parameter set (see STRATEGY.md): the plain "trendbot" line
    # below must show the bot that ships in main.py, not class defaults.
    chosen = dict(mode="ema", fast=24, slow=48, entry=0.0015, exit_=-0.005,
                  trail=0.06, dd_guard=0.05, base_pct=40, max_pct=60,
                  slow_filter=True, stop=0.025, cooldown=48)
    print("practice window: %d steps" % len(steps))
    print("hold      :", fmt(run_strategy(steps, hold_decide)))
    print("momentum  :", fmt(run_strategy(steps, Momentum1())))
    print("trendbot  :", fmt(run_strategy(steps, TrendBot, **chosen)))
    if "--sweep" in sys.argv:
        sweep(steps)
    if "--slices" in sys.argv:
        slices(steps)
    if "--mainpy" in sys.argv:
        print("main.py   :", fmt(run_mainpy_subprocess(steps)))
    if "--stress" in sys.argv:
        stress(steps)
    if "--trace" in sys.argv:
        trace(steps)


def sweep(steps):
    """Grid over both signal modes; rank by the WORST regime score across
    practice / mirror / chop, so the pick is robust, not practice-fitted."""
    regimes = {"practice": steps, "mirror": mirror_steps(steps),
               "chop8": chop_steps(steps, 8)}
    cands = []
    for mode, grid in [
            ("ema", [(f, s) for f in (6, 12, 24) for s in (24, 48, 96)]),
            ("ret", [(n, n) for n in (24, 48, 96)])]:
        for p1, p2 in grid:
            for entry, exit_ in ((0.002, -0.002), (0.005, -0.003),
                                 (0.01, -0.005), (0.002, -0.005)):
                for trail, dd in ((0.06, 0.05), (0.10, 0.06), (0.03, 0.04)):
                    for base in (40, 60):
                        for slow_filter, stop, cooldown in (
                                (True, 0.025, 48), (True, 0.025, 16),
                                (False, 0.025, 48), (True, 0.05, 48)):
                            kw = dict(mode=mode, entry=entry, exit_=exit_,
                                      trail=trail, dd_guard=dd, base_pct=base,
                                      max_pct=80, slow_filter=slow_filter,
                                      stop=stop, cooldown=cooldown)
                            if mode == "ema":
                                kw.update(fast=p1, slow=p2)
                            else:
                                kw.update(ret_n=p1)
                            rs = {name: run_strategy(data, TrendBot, **kw)
                                  for name, data in regimes.items()}
                            # a candidate that never trades is ineligible
                            # for prizes: it must trade on practice + chop
                            if rs["practice"]["trades"] == 0 or rs["chop8"]["trades"] == 0:
                                continue
                            worst = min(r["score"] for r in rs.values())
                            avg = sum(r["score"] for r in rs.values()) / 3
                            cands.append((worst, avg, mode, p1, p2, entry,
                                          exit_, trail, dd, base, slow_filter,
                                          stop, cooldown, rs))
    cands.sort(key=lambda x: (-x[0], -x[1]))
    print("\ntop 12 by worst-regime score (worst, avg, mode, p1, p2, entry, exit, trail, dd, base, slowF, stop, cd):")
    for c in cands[:12]:
        worst, avg, mode, p1, p2, entry, exit_, trail, dd, base, sf, stop, cd, rs = c
        print("  worst=%.6f avg=%.6f %s p1=%d p2=%d entry=%.3f exit=%.3f trail=%.2f dd=%.2f base=%d slowF=%s stop=%.3f cd=%d"
              % (worst / PBTC, avg / PBTC, mode, p1, p2, entry, exit_, trail, dd, base, sf, stop, cd))
        for name, r in rs.items():
            print("      %-8s %s" % (name, fmt(r)))


def slices(steps):
    print("\n1-day slices (96 steps each):")
    for i in range(3):
        sub = steps[i * 96:(i + 1) * 96]
        print("  day %d hold     : %s" % (i + 1, fmt(run_strategy(sub, hold_decide))))
        print("  day %d momentum : %s" % (i + 1, fmt(run_strategy(sub, Momentum1()))))
        print("  day %d trendbot : %s" % (i + 1, fmt(run_strategy(sub, TrendBot))))


def _remap(steps, flip_fn):
    """Rebuild the steps with each asset's log-returns flipped wherever
    flip_fn(k) is true: m(0) = c(0); m(k) = m(k-1) * c(k-1)/c(k) when
    flipped, else m(k-1) * c(k)/c(k-1). Opens are remapped the same way
    relative to the previous close, so fills stay realistic."""
    remapped = {}
    for a in UNIVERSE:
        idx = UNIVERSE.index(a)
        closes = [s[idx]["c"] for s in steps]
        opens = [s[idx]["o"] for s in steps]
        m = [closes[0]]
        mo = [opens[0]]
        for k in range(1, len(steps)):
            prev_m = m[-1]
            if flip_fn(k):
                mo.append(prev_m * closes[k - 1] // opens[k])
                m.append(prev_m * closes[k - 1] // closes[k])
            else:
                mo.append(prev_m * opens[k] // closes[k - 1])
                m.append(prev_m * closes[k] // closes[k - 1])
        remapped[a] = (mo, m)
    out = []
    for k, step in enumerate(steps):
        new = []
        for cd in step:
            mo, m = remapped[cd["asset"]]
            o2, c2 = mo[k], m[k]
            new.append({"asset": cd["asset"], "t": cd["t"], "o": o2,
                        "h": max(o2, c2), "l": min(o2, c2), "c": c2})
        out.append(new)
    return out


def mirror_steps(steps):
    """Stress test: flip every asset's log-return sign, so the practice
    uptrend becomes a downtrend of the same shape (same volatility)."""
    return _remap(steps, lambda k: True)


def chop_steps(steps, period=8):
    """Stress test: flip the sign of returns every `period` steps (whipsaw)."""
    return _remap(steps, lambda k: (k // period) % 2 == 1)


def stress(steps):
    print("\nstress tests (same bot, different regimes):")
    for name, data in [("mirror (downtrend)", mirror_steps(steps)),
                       ("chop 8-step", chop_steps(steps, 8)),
                       ("chop 4-step", chop_steps(steps, 4))]:
        print("  %-18s hold     : %s" % (name, fmt(run_strategy(data, hold_decide))))
        print("  %-18s momentum : %s" % (name, fmt(run_strategy(data, Momentum1()))))
        print("  %-18s trendbot : %s" % (name, fmt(run_strategy(data, TrendBot))))


def trace(steps):
    """Print every non-hold decision of the trendbot on the practice window."""
    bot = TrendBot()
    eng = Engine(steps)
    log = []

    def decide(k, cd):
        bot._current_step = steps[k]
        d = bot.decide(k, cd)
        if d["action"] != "hold":
            log.append((k, cd["asset"], d, "E=%.4f" % (bot._equity() / PBTC),
                        "btc=%.4f" % (bot.btc / PBTC)))
        return d

    eng.run(decide)
    print("\ntrendbot decisions (step, asset, action, equity, btc):")
    for row in log:
        print("  ", row)
    print("  score:", fmt(eng.score()))


if __name__ == "__main__":
    main()
