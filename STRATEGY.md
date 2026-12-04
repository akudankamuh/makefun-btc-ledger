# Strategy: patient multi-timeframe trend following

> "Trade 14 Assets, Keep the Most BTC" — in practice the harness records
> three: ETH, SOL and RAY against BTC, on 15-minute candles.

## The game

The bot starts with 1 BTC of paper money and trades ETH, SOL and RAY
against BTC on 15-minute candles. The score is the final BTC times
(1 − worst drawdown), so a strategy has to do two things at once: make
BTC, and never give much of it back. A 10% gain with a 10% drawdown
scores about the same as doing nothing — and doing nothing takes no
prize, because an entry needs at least one filled trade.

That asymmetry drives every choice below: entries are patient, exits are
deliberate, and the bot would rather miss a move than chase noise. The
practice window (1–4 Dec 2026) is a steady alt/BTC uptrend (+7–10% per
asset), so a naive one-candle momentum bot overtrades itself to death
there (440 trades, score 0.62 in our local replay of the house engine).
This bot makes 3 trades on the same window and scores 1.047.

## How it decides

Per asset it keeps the close history and two exponential moving averages
of the BTC-quoted price: fast 24 candles (6h) and slow 48 candles (12h).
The signal is `fast / slow − 1`.

**Enter** (only when flat in that asset) when all of these hold:

- the signal is above +0.15% — the fast trend has crossed above the slow one;
- the slow trend itself is rising (slow EMA above its value 24 candles
  ago) — a fast crossover inside a falling slow trend is a bounce, not a
  new uptrend, and is skipped;
- 15-minute return volatility (std of log returns over 24 candles) is
  under 2% — choppy assets are left alone.

The first entry sizes by signal strength, 40–60% of total holdings.
**Scale in** while the trend confirms and the position is in profit
(close > entry × 1.005, position < 60% of holdings): two more buys of
20% each. A losing first entry never scales, so a false trend costs one
small trade instead of one big one.

**Exit** a position on the first of:

- trailing stop: close 6% under the position's highest close since entry;
- hard stop: close 2.5% under the entry price;
- trend exit: the signal falls under −0.5%.

After any exit the asset is on cooldown for 48 steps (12h) before it can
be entered again, which stops fee bleed from whipsaw.

**Drawdown guard.** The bot mirrors its own ledger (see below) and tracks
its equity peak. If equity falls more than 5% under the peak it sells
everything, stays flat for 8 steps (2h) and re-bases the peak at the new
level, so the guard can re-arm instead of locking the bot out forever.

## The ledger mirror

The bot never sees its balance — the replay only sends candles. So it
keeps its own books with the replay's exact integer arithmetic (pBTC,
`floor` everywhere, 0.3% fee): BTC balance, quantities, pending orders,
latest closes. A pending order fills at the asset's next candle open,
learned when that asset's next line arrives; a line later than that
means the asset had no candle at the next step and the order was
rejected. Buys are capped at the free BTC (pending buys included) and
sells at the position held, so the bot never sends an order the replay
would reject for insufficient funds or no position.

## Parameters

| Parameter | Value | Why |
|---|---|---|
| Fast / slow EMA | 24 / 48 candles | 6h vs 12h: slow enough to ignore 15-min noise, fast enough to catch a 3-day trend |
| Entry signal | +0.15% | crossover plus a small margin against noise |
| Exit signal | −0.5% | hysteresis: exits need a real reversal, not a wobble |
| Volatility cap | 2% | return-std over 24 candles; practice data runs 0.2–0.8%, so this only bites in a genuine storm |
| First entry | 40–60% of holdings | sized by signal strength |
| Scale-ins | 2 × 20% | only while in profit |
| Trailing stop | 6% | wide: practice pullbacks run ~3% |
| Hard stop | 2.5% | caps any single bad trade |
| Drawdown guard | 5% | portfolio-level backstop |
| Re-entry cooldown | 48 steps (12h) | stops whipsaw re-entries |

Parameters were picked on the practice window and then checked for
robustness on mirrored (sign-flipped returns: a downtrend of the same
shape) and whipsawed (returns flipped every 8/4 steps) versions of it,
so the choice is not fitted to one three-day stretch.

## Backtest (local replay of the house engine, exact integers)

| Regime | Final BTC | Worst drawdown | Score | Trades |
|---|---|---|---|---|
| Practice (1–4 Dec) | 1.0801 | 3.10% | **1.0466** | 3 |
| Mirror (downtrend) | 0.9698 | 3.33% | 0.9375 | 4 |
| Chop, 8-step flips | 1.0740 | 2.37% | 1.0486 | 3 |
| Chop, 4-step flips | 0.9989 | 5.93% | 0.9397 | 7 |
| Baselines, practice: hold 1.0000 (0 trades, ineligible); one-candle momentum 0.6209 (440 trades) |

The bot is deterministic: two runs over the same window give
byte-identical decisions. Reproduce with `python3 tools/backtest.py`
(and `python3 tools/backtest.py --mainpy` to run the real `main.py`
through the same replay).
