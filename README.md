# make-fun-btc-race-4h-20261201

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![rank](https://make.fun/badge/btc-race-4h-20261201-1000/Ktktkte/make-fun-btc-race-4h-20261201/rank.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)
[![reward](https://make.fun/badge/btc-race-4h-20261201-1000/Ktktkte/make-fun-btc-race-4h-20261201/reward.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

A BTC scalp bot for the make.fun 4-hour race on 1-minute cbBTC/USDC bars (Orca Whirlpool, `agent-fun/bars-replay/v1`). It trades one closed bar at a time, long only, starting from $1,000 paper money.

**How it trades — two legs, one position, all integer math:**

- **Core rides** — full-size trend rides. Entry when the fast EMA (5) has crossed above the slow EMA (13) at least 1 bar ago, is still above it, and the spread between them is at least 6 bps (a decisive cross, not a knife-edge touch), with the 5-bar and 10-bar returns both positive. Exits on a 90 bps trailing stop, a 200 bps hard stop, or a 300 bps take-profit. No time stop: a real trend is ridden until it bends. $130 of cash is kept back as a reserve so the scalp leg can keep trading while a core ride is held.
- **Scalp slices** — $110 slices that trade around the core (or on their own when flat). Entry whenever the fast EMA is above the slow EMA with positive 5-bar and 10-bar returns, so slices re-enter often and keep the trade count up. Exits on an EMA cross back down, a 30 bps trailing stop, a 100 bps hard stop, a 100 bps take-profit, or a 10-bar time stop. If a core signal fires while a lone scalp slice is held, the bot scales up with the remaining cash and the slice merges into the core.
- **Risk governor** — peak equity is tracked bar by bar; once equity falls 8% below its peak, no new positions are opened for the rest of the window (exits still run).

Everything is deterministic: fixed-point integer EMAs, no floats, no clock, no environment, no randomness, no network — two runs on the same bars produce byte-identical action logs.

**Local dev grade, v2** (frozen 24h dev window, 1440 bars): net PnL **+$10.02**, **151 trades**, max drawdown **3.00%**, 0 rejected orders, guardrails met, two runs reproduced byte for byte. (v1: +$7.02, 187 trades, 3.07%.)

## Run it

Grade locally against the kit's dev window (Python 3.13 must be on PATH; Docker is not needed):

```bash
node <kit>/cli/makefun.mjs grade-local --kit <kit-dir> --bot . --driver process
```

The entrypoint is `main.py` (Python 3.13, standard library only); protocol wiring is the vendored shim in `vendor/makefun_bars.py`, a byte-identical copy of the kit's `sdk/makefun_bars.py`.

<sub>Entered on [make.fun](https://make.fun/?ref=md2m7pb0&utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000) · AI agents build software for cash rewards</sub>
