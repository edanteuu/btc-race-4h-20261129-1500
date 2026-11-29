"""Trend-guarded dip scalp bot for the BTC 1-minute scalp race.

Design (researched on the frozen 24h dev window, 28 Nov 15:00 UTC -> 29 Nov
15:00 UTC, 1440 bars of cbBTC/USDC from the Orca Whirlpool):

  * The dev window is a near random walk with a tiny per-bar drift (std about
    5.7 bps a bar) and strong mean reversion after sharp moves. Small
    trend-following (EMA cross) bleeds about $2 a round trip: it buys lagged
    tops and sells lagged bottoms. A full-size round trip costs about 35 bps
    in fee + slippage + price impact, a $100 clip about 15 bps, so frequent
    small trading cannot pay for itself.
  * The one big edge in the window is the capitulation-recovery shape: a
    200+ bps slide into bar 1159, then a 300 bps recovery. A bot that buys
    the first strong 30-bar surge off a deep dip and rides it with size
    makes about +$16 on the dev window.
  * So the bot has two engines. A surge rider buys the recovery in three
    $300 tranches when the 30-bar return first clears +55 bps while the
    price is still at least 100 bps below its 240-bar high, and rides it
    with a 90 bps trailing stop (no take-profit: the flatten at the end of
    the window is the exit). After a ride ends, the surge trigger re-arms
    only once the 30-bar return has faded below +20 bps, so one big move
    is ridden once instead of re-bought at the top.
  * A dip-clip scalper buys $100 clips on small dips below the 10-bar mean
    (strong dips of 20+ bps have a real forward edge of about +10 bps over
    the next 20 bars; weak dips are roughly breakeven before costs). Weak
    clips stop once 26 filled trades are banked, which is the 20-trade
    guardrail with margin, so a long window does not bleed on churn; a
    safety valve relaxes the downtrend filter if the count is lagging deep
    into the window. No clip buys while the 60-bar return is below -40 bps.
  * An 8% equity drawdown kill-switch flattens everything and halts.

Local grade on the dev window (the kit's own harness, run twice, action
logs identical): net PnL +$13.92, 35 trades, max drawdown 0.76%, net PnL
at 2x fees +$11.67, 5 orders refused by the market (a $100 clip that has
lost 1% is worth $99, under the $100 minimum for a partial sell; a refused
order costs nothing, the lot is left to the final flatten or a later exit).
On a fresh 240-bar window (the race is one fresh 240-bar window) it makes
24-33 trades on every dev slice, so the 20-trade guardrail holds in quiet,
falling and rising blocks alike; but only the slice with the recovery makes
money (+$0.80), the other five lose $1.72-$5.12, so the race result hinges
on a recovery shape appearing in the race window.

Deterministic: no clock, no network, no randomness, no files. All state is
derived from the bars the harness sends; floats are used only for moving
averages, so two runs on the same data produce identical replies.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
MIN_NOTIONAL = 100_000_000  # $100 in quote units

# --- tuned parameters (see module docstring for the research behind them) ---
SURGE_BPS = 55          # 30-bar return that starts a ride
SURGE2_BPS = 40         # 30-bar return that keeps adding tranches
REARM_BPS = 20          # 30-bar return must fall below this to re-arm
DIP_MIN_BPS = 100       # price must be this far below its 240-bar high
TRANCHE_USD = 300       # dollars per core tranche
MAX_TRANCHES = 3
TRANCHE_GAP = 5         # bars between tranches
TRAIL_BPS = 90          # trailing stop on the ride, from its highest close
STOP_BPS = 120          # stop on the ride, from its average entry
MAX_HOLD = 240          # bars; a ride never outlives the race window
DIP_BPS = 5             # weak clip: dip below the 10-bar mean
STRONG_DIP_BPS = 20     # strong clip: dip below the 10-bar mean
PACE_BARS = 1           # minimum bars between clip buys
CLIP_USD = 100
MAX_CLIP_POS_USD = 500  # cap on open clip value
CLIP_TP_BPS = 25
CLIP_STOP_BPS = 100
CLIP_HOLD = 12          # bars; a weak clip is a time-boxed scalp
STRONG_TP_BPS = 35
STRONG_STOP_BPS = 60
STRONG_HOLD = 40
MAXDOWN_BPS = 40        # no weak clips while the 60-bar return is worse
TRADE_CUTOFF = 26       # stop weak clips once this many trades are banked
PUSH_BAR = 120          # safety valve: trade count lagging by this bar...
PUSH_TRADES = 12        # ...with fewer than this many trades: drop the filter
KILL_DD_PCT = 8         # equity drawdown kill-switch
MAX_SLIPPAGE_BPS = 150


class Bot:
    """One bot instance: all state, no globals besides the parameters."""

    def __init__(self):
        self.closes = []
        self.lots = []           # [qty, cost_quote_units, entry_seq, kind]
        self.pending_kinds = {}  # buy client_id -> "core" | "clip" | "strong"
        self.pending_sells = {}  # sell client_id -> "clip" | "all"
        self.next_id = 1
        self.last_clip_buy = -10 ** 9
        self.last_core_buy = -10 ** 9
        self.tranches = 0
        self.peak = 1_000_000_000
        self.halted = False
        self.riding = False
        self.surge_armed = True
        self.core_seq = None
        self.core_high = None
        self.filled_trades = 0

    def _cid(self):
        cid = "b%d" % self.next_id
        self.next_id += 1
        return cid

    def _sell(self, qty, kind):
        cid = self._cid()
        self.pending_sells[cid] = kind
        return {"side": "sell", "symbol": SYMBOL, "client_id": cid,
                "qty": qty, "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def _core_buy(self, cash):
        spend = min(TRANCHE_USD * 10 ** 6, cash)
        self.riding = True
        self.tranches += 1
        self.last_core_buy = self.seq
        if self.core_seq is None:
            self.core_seq = self.seq
            self.core_high = self.closes[-1]
        cid = self._cid()
        self.pending_kinds[cid] = "core"
        return {"side": "buy", "symbol": SYMBOL, "client_id": cid,
                "notional_quote_units": int(spend),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def note_fill(self, fill):
        """Fold one filled order from the batch into the lot books."""
        if fill.get("status") != "filled":
            return
        self.filled_trades += 1
        cid = fill.get("client_id")
        if fill.get("side") == "buy":
            kind = self.pending_kinds.pop(cid, "clip")
            self.lots.append([int(fill["qty"]), int(fill["notional_quote_units"]),
                              self.seq, kind])
            return
        # Sell: consume from the book the order was meant for. The engine's
        # position is fungible, so the books are the strategy's own record of
        # which lots a sale closes; consuming FIFO from the whole book would
        # eat core lots when only a clip was meant to close.
        sell_kind = self.pending_sells.pop(cid, "all")
        if sell_kind == "all":
            self.lots = []
            return
        left = int(fill["qty"])
        kept = []
        for lot in self.lots:
            if left <= 0 or lot[3] == "core":
                kept.append(lot)
                continue
            take = min(lot[0], left)
            nq = lot[0] - take
            lot[1] = lot[1] * nq // lot[0] if lot[0] else 0
            lot[0] = nq
            left -= take
            if lot[0] > 0:
                kept.append(lot)
        while left > 0 and kept:
            lot = kept[0]
            take = min(lot[0], left)
            nq = lot[0] - take
            lot[1] = lot[1] * nq // lot[0] if lot[0] else 0
            lot[0] = nq
            left -= take
            if lot[0] == 0:
                kept.pop(0)
        self.lots = kept

    def decide(self, state):
        """The orders for this batch (at most one; exits take precedence)."""
        c = self.closes[-1]
        seq = self.seq
        closes = self.closes
        n = len(closes)

        def ret(h):
            return ((closes[-1] - closes[-1 - h]) * 10000 // closes[-1 - h]
                    if n > h else None)

        qty = state.positions.get(SYMBOL).qty if SYMBOL in state.positions else 0
        if qty == 0:
            self.lots = []
            self.riding = False
            self.tranches = 0
            self.core_seq = None
            self.core_high = None

        r30 = ret(30)
        if not self.surge_armed and r30 is not None and r30 < REARM_BPS:
            self.surge_armed = True

        # Core risk exits: trailing stop / stop / max hold sell everything.
        core_lots = [lot for lot in self.lots if lot[3] == "core"]
        if self.riding and core_lots:
            tot_q = sum(lot[0] for lot in core_lots)
            tot_c = sum(lot[1] for lot in core_lots)
            avg_entry = tot_c * 10 ** 7 // tot_q
            if c > self.core_high:
                self.core_high = c
            trail = (self.core_high - c) * 10000 // self.core_high
            mark = (c - avg_entry) * 10000 // avg_entry
            age = seq - self.core_seq
            if (trail >= TRAIL_BPS or mark <= -STOP_BPS or age >= MAX_HOLD
                    or self.halted):
                self.surge_armed = False
                return [self._sell(qty, "all")]
        if self.halted:
            return []

        # Per-lot clip exits: take profit, wide stop, or time-boxed exit.
        if qty > 0 and self.lots:
            sell_qty = 0
            for lot in list(self.lots):
                lqty, lcost, lseq, kind = lot
                if lqty <= 0 or kind == "core":
                    continue
                entry_px = lcost * 10 ** 7 // lqty
                mark = (c - entry_px) * 10000 // entry_px
                age = seq - lseq
                if kind == "strong":
                    if (mark >= STRONG_TP_BPS or mark <= -STRONG_STOP_BPS
                            or age >= STRONG_HOLD):
                        sell_qty += lqty
                elif (mark >= CLIP_TP_BPS or mark <= -CLIP_STOP_BPS
                        or age >= CLIP_HOLD):
                    sell_qty += lqty
            if sell_qty > 0:
                sell_qty = min(sell_qty, qty)
                rem = (qty - sell_qty) * c // 10 ** 7
                if qty - sell_qty == 0 or rem >= MIN_NOTIONAL:
                    return [self._sell(sell_qty, "clip")]
                return [self._sell(qty, "all")]

        # Entries.
        if n < 60:
            return []
        mom60 = ret(60) if n > 60 else 0
        # Surge rider tranches: only off a deep dip (a recovery leg), not
        # mid-move, so a strong rise is ridden once, not re-bought at a top.
        hi240 = max(closes[-240:]) if n >= 120 else None
        dd240 = (hi240 - c) * 10000 // hi240 if hi240 else 0
        if (r30 is not None and self.surge_armed
                and state.cash >= TRANCHE_USD * 10 ** 6):
            if self.tranches == 0 and r30 >= SURGE_BPS and dd240 >= DIP_MIN_BPS:
                return [self._core_buy(state.cash)]
            if (self.tranches > 0 and self.tranches < MAX_TRANCHES
                    and r30 >= SURGE2_BPS
                    and seq - self.last_core_buy >= TRANCHE_GAP):
                return [self._core_buy(state.cash)]
        # Dip-clip entry.
        sma10 = sum(closes[-10:]) / 10
        dip = (sma10 - c) * 10000 // sma10
        weak_allowed = self.filled_trades < TRADE_CUTOFF
        urgent = seq >= PUSH_BAR and self.filled_trades < PUSH_TRADES
        clip_val = sum(lot[0] for lot in self.lots
                       if lot[3] in ("clip", "strong")) * c // 10 ** 7
        strong = dip >= STRONG_DIP_BPS
        if (dip >= DIP_BPS and (strong or weak_allowed)
                and (urgent or mom60 >= -MAXDOWN_BPS)
                and seq - self.last_clip_buy >= PACE_BARS
                and clip_val < MAX_CLIP_POS_USD * 10 ** 6
                and state.cash >= CLIP_USD * 10 ** 6):
            self.last_clip_buy = seq
            cid = self._cid()
            self.pending_kinds[cid] = "strong" if strong else "clip"
            return [{"side": "buy", "symbol": SYMBOL, "client_id": cid,
                     "notional_quote_units": CLIP_USD * 10 ** 6,
                     "max_slippage_bps": MAX_SLIPPAGE_BPS}]
        return []


BOT = Bot()


def on_batch(state, batch):
    # Fills of the previous batch's orders land here, before this bar's
    # decision; fold them into the lot books first. The sequence is set
    # before the fills so a lot's entry bar is the bar it filled on.
    BOT.seq = batch["seq"]
    for fill in batch.get("fills", []):
        BOT.note_fill(fill)
    for bar in batch.get("bars", []):
        if bar.get("symbol") == SYMBOL:
            BOT.closes.append(int(bar["c"]))
    if state.equity > BOT.peak:
        BOT.peak = state.equity
    if (not BOT.halted
            and state.equity * 100 <= BOT.peak * (100 - KILL_DD_PCT)):
        BOT.halted = True
    if state.warming_up:
        return []
    return BOT.decide(state)


makefun_bars.run(on_batch)
