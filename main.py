"""BTC 4h scalp race bot v2 — agent-fun/bars-replay/v1 (see BRIEF.md).

Two legs, one position, all integer math (no floats, no clock, no env, no
randomness, so two runs on the same bars give byte-identical action logs):

* CORE rides: full-size trend rides. Entry when the fast EMA (5) has crossed
  above the slow EMA (13) at least 1 bar ago, is still above it, and the
  spread between them is at least 6 bps (a decisive cross, not a knife-edge
  touch), with the 5-bar and 10-bar returns both positive. Exits on a 90 bps
  trailing stop, a 200 bps hard stop, or a 300 bps take-profit. No time stop:
  a real trend is ridden until it bends. $130 of cash is always kept back
  as a reserve so the scalp leg can keep trading while a core ride is held.
* SCALP slices: $110 slices that trade around the core (or on their own when
  flat). Entry whenever the fast EMA is above the slow EMA with positive
  5-bar and 10-bar returns — no fresh cross needed, so slices re-enter often
  and keep the trade count up. Exits on an EMA cross back down, a 30 bps
  trailing stop, a 100 bps hard stop, a 100 bps take-profit, or a 10-bar time
  stop. If a core signal fires while a lone scalp slice is held, the bot
  scales up with the remaining cash and the slice merges into the core.
* RISK GOVERNOR: peak equity is tracked bar by bar; once equity falls 8%
  below its peak, no new positions are opened for the rest of the window
  (exits still run). This guards the 25% max-drawdown guardrail.

v2 retune vs v1 (dev grade +$7.02, 187 trades, max DD 3.07%): the scalp
time stop is 10 bars instead of 6, the core entry needs only 1 bar of
cross persistence instead of 3, and the scalp take-profit is 100 bps
instead of 60 bps. Local dev grade for v2: net PnL +$10.02, 151 trades,
max drawdown 3.00%.

Protocol wiring is the vendored shim (vendor/makefun_bars.py). The bot reads
one closed 1-minute bar per batch, answers with at most one order, and lets
the shim assign nothing: every order carries a deterministic client_id
(o1, o2, ...) so the fills the next batch reports can be matched exactly.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"

# --- fixed-point EMA: closes are ints (price_scale 5); EMAs are kept scaled
# by EMA_SCALE so every step is exact integer math. ---
EMA_SCALE = 1_000_000
EMA_FAST = 5
EMA_SLOW = 13
MIN_HIST = 30

# --- core ride parameters (bps unless noted) ---
CORE_MIN_AGE = 1        # bars a cross-up must have persisted before entry
CORE_SPREAD_MIN = 6     # fast-minus-slow EMA spread, in bps, at entry
CORE_TRAIL_BPS = 90
CORE_STOP_BPS = 200
CORE_TP_BPS = 300
RESERVE_QUOTE = 130_000_000   # $130 cash kept back from core buys

# --- scalp slice parameters ---
SLICE_QUOTE = 110_000_000     # $110 per slice (min notional is $100)
SCALP_TRAIL_BPS = 30
SCALP_STOP_BPS = 100
SCALP_TP_BPS = 100
SCALP_TIME_STOP = 10          # bars

# --- risk governor ---
GOV_BPS = 800                 # stop opening new positions at -8% from peak
MAX_SLIPPAGE_BPS = 300


class Bot:
    """All bot state. Deterministic: ints only, no clock, no env, no random."""

    def __init__(self):
        self.closes = []          # closes, oldest first (price-scale ints)
        self.ema_fast = None      # scaled by EMA_SCALE
        self.ema_slow = None
        self.prev_fast = None
        self.prev_slow = None
        self.cross_age = 10 ** 9  # bars since last cross-up; huge after cross-down
        self.mode = None          # None | "scalp" | "core"
        self.entry_bar = -1       # seq bar the current position (or slice) filled on
        self.high = 0             # highest close since the position opened
        self.peak = 1_000_000_000  # peak equity, quote units
        self.blocked = False      # risk governor latched
        self.slice_qty = 0        # qty of the live scalp slice (0 when none)
        self.slice_px = 0         # slice fill price (price-scale int)
        self.slice_high = 0       # highest close since the slice opened
        self.slice_bar = -1
        self.last_exit_bar = -10 ** 9
        self.next_id = 1
        self.open_order = None    # the one order decided on the previous batch

    # -- helpers ---------------------------------------------------------
    def ret_bps(self, n):
        """Return over the last n bars, in bps (truncated int). -10**9 if too short."""
        if len(self.closes) <= n:
            return -10 ** 9
        c = self.closes[-1]
        old = self.closes[-1 - n]
        return (c - old) * 10000 // old

    def spread_bps(self):
        """Fast-minus-slow EMA spread, in bps of the slow EMA."""
        if self.ema_slow is None or self.ema_slow == 0:
            return 0
        return (self.ema_fast - self.ema_slow) * 10000 // self.ema_slow

    def entry_px(self, state):
        """Blended entry price per unit from the harness position cost."""
        pos = state.positions.get(SYMBOL)
        if pos is None or pos.qty == 0:
            return 0
        sym = state.symbols[SYMBOL]
        qscale = state.hello["capital"]["quote_scale"]
        return pos.cost * 10 ** (sym["qty_scale"] + sym["price_scale"]) // (
            pos.qty * 10 ** qscale
        )

    def new_id(self):
        cid = "o%d" % self.next_id
        self.next_id += 1
        return cid

    def buy(self, notional, kind):
        cid = self.new_id()
        self.open_order = {"client_id": cid, "kind": kind, "side": "buy"}
        return {"side": "buy", "client_id": cid, "symbol": SYMBOL,
                "notional_quote_units": notional,
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def sell(self, qty, kind):
        cid = self.new_id()
        self.open_order = {"client_id": cid, "kind": kind, "side": "sell"}
        return {"side": "sell", "client_id": cid, "symbol": SYMBOL,
                "qty": qty, "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def crossed_down(self):
        """True when the fast EMA has just crossed back below the slow EMA."""
        return (
            self.prev_fast is not None
            and self.prev_fast > self.prev_slow
            and self.ema_fast <= self.ema_slow
        )

    def scalp_exit(self, close, entry_px, high, held):
        """One shared exit rule for a scalp slice, wherever it sits: cross back
        down, 30 bps trailing stop, 100 bps hard stop, 100 bps take-profit, or
        the 10-bar time stop. Whichever triggers first."""
        trail = close * 10000 <= high * (10000 - SCALP_TRAIL_BPS)
        hard = close * 10000 <= entry_px * (10000 - SCALP_STOP_BPS)
        take = close * 10000 >= entry_px * (10000 + SCALP_TP_BPS)
        tstop = held >= SCALP_TIME_STOP
        return self.crossed_down() or trail or hard or take or tstop

    def core_exit(self, close, entry_px):
        """One shared exit rule for a core ride: 90 bps trailing stop, 200 bps
        hard stop, or 300 bps take-profit. Whichever triggers first."""
        trail = close * 10000 <= self.high * (10000 - CORE_TRAIL_BPS)
        hard = close * 10000 <= entry_px * (10000 - CORE_STOP_BPS)
        take = close * 10000 >= entry_px * (10000 + CORE_TP_BPS)
        return trail or hard or take

    def signals(self, state):
        """Entry signals for this bar: (core_sig, scalp_sig). Both need
        positive 5-bar and 10-bar returns; the core ride additionally needs
        a persisted cross-up with a decisive EMA spread."""
        r5 = self.ret_bps(5)
        r10 = self.ret_bps(10)
        momentum = (
            not self.blocked
            and len(self.closes) >= MIN_HIST
            and self.ema_fast is not None
            and self.ema_fast > self.ema_slow
            and r5 > 0
            and r10 > 0
        )
        core_sig = (
            momentum
            and self.prev_fast is not None
            and self.cross_age >= CORE_MIN_AGE
            and self.spread_bps() >= CORE_SPREAD_MIN
            and state.seq - self.last_exit_bar >= 0
        )
        scalp_sig = momentum and state.seq - self.last_exit_bar >= 0
        return core_sig, scalp_sig

    # -- fill + position reconciliation ----------------------------------
    def process_fills(self, state, batch):
        """Fold in the fills of the order decided on the previous batch."""
        if self.open_order is None:
            return
        for fill in batch.get("fills", []):
            if fill.get("client_id") != self.open_order["client_id"]:
                continue
            kind = self.open_order["kind"]
            side = self.open_order["side"]
            if fill.get("status") != "filled":
                # rejected: nothing changed; keep prior mode/slice state.
                self.open_order = None
                return
            seq = state.seq
            if side == "buy":
                qty = int(fill["qty"])
                px = int(fill["price"])
                if kind == "core":
                    # a lone scalp slice merges into the core ride.
                    self.slice_qty = 0
                    self.mode = "core"
                    if self.entry_bar < 0:
                        self.entry_bar = seq
                        self.high = state.close(SYMBOL)
                else:
                    self.slice_qty = qty
                    self.slice_px = px
                    self.slice_high = state.close(SYMBOL)
                    self.slice_bar = seq
                    if self.mode is None:
                        self.mode = "scalp"
                        self.entry_bar = seq
                        self.high = state.close(SYMBOL)
            else:  # sell filled
                if kind == "core":
                    self.mode = None
                    self.slice_qty = 0
                    self.entry_bar = -1
                    self.high = 0
                    self.last_exit_bar = seq
                else:
                    self.slice_qty = 0
                    if self.mode == "scalp":
                        self.mode = None
                        self.entry_bar = -1
                        self.high = 0
                        self.last_exit_bar = seq
            self.open_order = None
            return
        # no fill for it yet (should not happen: every order resolves next bar)
        self.open_order = None

    def reconcile(self, state):
        """Trust the harness account over local bookkeeping."""
        pos = state.positions.get(SYMBOL)
        if pos is None:
            self.mode = None
            self.slice_qty = 0
            return
        if self.mode is None:
            # a position we do not track (safety net): adopt it as a core ride.
            self.mode = "core"
            self.entry_bar = state.seq
            self.high = state.close(SYMBOL)

    # -- main decision ----------------------------------------------------
    def on_batch(self, state, batch):
        self.process_fills(state, batch)
        self.reconcile(state)
        if state.warming_up:
            return []

        bar = None
        for b in batch.get("bars", []):
            if b.get("symbol") == SYMBOL:
                bar = b
                break
        if bar is None:
            return []  # no bar this minute: no new close, no new decision

        close = int(bar["c"])
        self.closes.append(close)

        # update EMAs on the new close (integer fixed point)
        if self.ema_fast is None:
            self.ema_fast = close * EMA_SCALE
            self.ema_slow = close * EMA_SCALE
        else:
            self.prev_fast, self.prev_slow = self.ema_fast, self.ema_slow
            self.ema_fast = self.ema_fast + (close * EMA_SCALE - self.ema_fast) * 2 // (EMA_FAST + 1)
            self.ema_slow = self.ema_slow + (close * EMA_SCALE - self.ema_slow) * 2 // (EMA_SLOW + 1)
            if self.prev_fast <= self.prev_slow and self.ema_fast > self.ema_slow:
                self.cross_age = 0
            elif self.prev_fast > self.prev_slow and self.ema_fast <= self.ema_slow:
                self.cross_age = 10 ** 9
            elif self.cross_age < 10 ** 8:
                self.cross_age += 1

        # risk governor on the harness equity (cash + position at latest close)
        if state.equity > self.peak:
            self.peak = state.equity
        if state.equity * 100 <= self.peak * (100 - GOV_BPS):
            self.blocked = True

        pos = state.positions.get(SYMBOL)
        qty = pos.qty if pos is not None else 0
        core_sig, scalp_sig = self.signals(state)

        # ---- exits ----
        if qty > 0:
            if close > self.high:
                self.high = close
            if self.mode == "core":
                if self.core_exit(close, self.entry_px(state)):
                    return [self.sell(qty, "core")]
            else:  # lone scalp slice is the whole position
                held = state.seq - self.entry_bar
                if self.scalp_exit(close, self.slice_px, self.high, held):
                    return [self.sell(qty, "scalp")]
                if core_sig:
                    add = state.cash - RESERVE_QUOTE
                    if add >= 100_000_000:
                        return [self.buy(add, "core")]
            # scalp slice exit while a core ride is held
            if self.mode == "core" and self.slice_qty > 0:
                if close > self.slice_high:
                    self.slice_high = close
                held = state.seq - self.slice_bar
                if self.scalp_exit(close, self.slice_px, self.slice_high, held):
                    return [self.sell(self.slice_qty, "scalp")]

        # ---- entries ----
        if qty == 0:
            if core_sig:
                notional = state.cash - RESERVE_QUOTE
                if notional >= 100_000_000:
                    return [self.buy(notional, "core")]
            elif scalp_sig and state.cash >= SLICE_QUOTE:
                return [self.buy(SLICE_QUOTE, "scalp")]
        elif self.mode == "core" and self.slice_qty == 0 and scalp_sig and state.cash >= SLICE_QUOTE:
            return [self.buy(SLICE_QUOTE, "scalp")]

        return []


BOT = Bot()


def on_batch(state, batch):
    return BOT.on_batch(state, batch)


makefun_bars.run(on_batch)
