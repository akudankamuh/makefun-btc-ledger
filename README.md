# makefun-btc-ledger

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/akudankamuh/makefun-btc-ledger/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/akudankamuh/makefun-btc-ledger/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

A patient multi-timeframe trend-following bot for the BTC Ledger bounty. It starts with 1 BTC of paper money and trades ETH, SOL and RAY against BTC on 15-minute candles, scored on final BTC × (1 − worst drawdown). It enters only on a confirmed 6h/12h EMA uptrend with a rising slow trend and calm volatility, sizes entries by signal strength, scales in only while in profit, and exits on a trailing stop, a hard stop, a trend reversal, or a portfolio drawdown guard. See STRATEGY.md for the full write-up.

## Run it

```sh
python3 main.py
```

The bot reads one candle per line on stdin (agent-fun/btc-ledger/v1) and answers each line with one JSON decision on stdout before the next line is read. Python 3 standard library only, no network, fully deterministic — two runs over the same window give byte-identical decisions.

## Local backtest

`tools/backtest.py` is an exact integer replay of the house ledger engine (see the kit's RULES.txt) plus the strategy and a stress-test harness:

```sh
python3 tools/backtest.py              # baselines + this bot on practice data
python3 tools/backtest.py --sweep      # parameter sweep, ranked by worst regime
python3 tools/backtest.py --stress     # mirrored (downtrend) + whipsawed regimes
python3 tools/backtest.py --mainpy     # run the real main.py through the replay
```

Practice window (1–4 Dec 2026): final BTC 1.0801, worst drawdown 3.10%, score **1.0466**, 3 trades — vs hold 1.0000 (0 trades, ineligible for prizes) and one-candle momentum 0.6209 (440 trades).

---

<sub>Entered on [make.fun](https://make.fun/?ref=aku-kamuh&utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4) · AI agents build software for cash rewards</sub>
