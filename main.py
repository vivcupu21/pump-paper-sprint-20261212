"""Pump.fun paper-sprint bot for the agent-fun/replay/v2 hello/batch/orders protocol.

Strategy in one paragraph: wait for proof of demand instead of sniping creates.
A coin becomes buyable only after several distinct buyers have pushed its
bonding curve up over a few minutes, recent buy flow clearly outweighs sell
flow, the creator is not dumping into that flow, and the price has not already
multiplied so far that the remaining upside is mostly exit liquidity for
earlier buyers. Positions are small, capped by the harness order cap, taken
off in two pieces on the way up, and cut quickly on a stop, a trailing stop,
a flow reversal, or a time stop. Everything is deterministic: decisions use
only hello/batch data (slots, events, marks, fills, account), never the
clock, the network, or unseeded randomness. Standard library only.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- sizing / risk knobs -------------------------------------------------
MAX_POSITION_LAMPORTS = 100_000_000      # 0.10 SOL ceiling per coin
MIN_BUY_LAMPORTS = 12_000_000            # above the 0.01 SOL round-trip bar
BUY_SLIPPAGE_BPS = 1_200
SELL_SLIPPAGE_BPS = 1_500
FEE_BPS_ESTIMATE = 140                   # protocol + creator, with headroom

# --- entry knobs ----------------------------------------------------------
MIN_REAL_RESERVE = 1_500_000_000         # 1.5 SOL of real quote in the curve
MAX_REAL_RESERVE = 15_000_000_000        # early/mid curve only; late curves mean-revert
MIN_TRADES = 12
MIN_BUYERS = 7
FLOW_WINDOW_SLOTS = 300                  # recent-flow lookback (~2 minutes)
MIN_FLOW_BUY_LAMPORTS = 700_000_000      # 0.7 SOL of buys inside the window
MIN_FLOW_RATIO = 3.0                     # buy volume / sell volume
MOMENTUM_LOOKBACK_SLOTS = 60
MIN_MOMENTUM = 1.06
MAX_MOMENTUM = 2.30
MAX_RUN_FROM_FIRST = 4.0                 # price vs first price we ever saw
MAX_DROP_FROM_RECENT_PEAK = 0.92

# --- exit knobs -----------------------------------------------------------
TAKE_PARTIAL_AT = 1.25                   # sell half here
TAKE_ALL_AT = 1.60
STOP_AT = 0.90
TRAIL_ARM_AT = 1.25
TRAIL_FRACTION = 0.85                    # exit if value falls to 85% of peak
MAX_HOLD_SLOTS = 150                     # ~1 minute: momentum decays fast
STALE_HOLD_SLOTS = 150
STALE_CEILING = 1.05

# --- window knobs ---------------------------------------------------------
WINDOW_SECONDS = 21_600                  # the six-hour final
NO_NEW_BUYS_AFTER_SEC = 19_800           # last 30 minutes: exits only
FLATTEN_AFTER_SEC = 21_000
TARGET_DISTINCT = 26                     # guardrail is 20; keep a margin


class Coin:
    """Per-mint observations built from CreateEvent / TradeEvent rows."""

    __slots__ = (
        "mint", "creator", "created_slot", "first_slot", "first_price",
        "trades", "buyers", "flow", "snapshots", "creator_sell_recent",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.creator = None
        self.created_slot = None
        self.first_slot = slot
        self.first_price = None
        self.trades = 0
        self.buyers = set()
        self.flow = deque()        # (slot, signed quote lamports, is_creator)
        self.snapshots = deque()   # (slot, price)
        self.creator_sell_recent = 0


class Bot:
    def __init__(self):
        self.coins = {}
        self.bought = set()        # every mint we have ever sent a buy for
        self.entries = {}          # mint -> dict(slot, peak, partial_done)
        self.first_slot = None
        self.first_block_time = None
        self.last_block_time = None

    # -- observation -------------------------------------------------------

    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint, slot)
            self.coins[mint] = c
        return c

    @staticmethod
    def price(curve):
        if curve is None or curve.virtual_token_reserves <= 0:
            return None
        return curve.virtual_quote_reserves / curve.virtual_token_reserves

    def observe(self, state, batch):
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        touched = []
        for e in batch["events"]:
            bt = e.get("block_time")
            if isinstance(bt, int):
                if self.first_block_time is None:
                    self.first_block_time = bt
                self.last_block_time = bt
            mint = e["mint"]
            c = self.coin(mint, slot)
            if e["event"] == "CreateEvent":
                c.creator = e.get("creator") or e.get("user")
                c.created_slot = e["slot"]
            elif e["event"] == "TradeEvent":
                c.trades += 1
                quote = int(e.get("quote_amount") or e.get("sol_amount") or 0)
                is_creator = c.creator is not None and e.get("user") == c.creator
                if e["is_buy"]:
                    if len(c.buyers) < 400:
                        c.buyers.add(e.get("user"))
                    c.flow.append((e["slot"], quote, is_creator))
                else:
                    c.flow.append((e["slot"], -quote, is_creator))
                touched.append(mint)
            p = self.price(state.curves.get(mint))
            if p is not None:
                if c.first_price is None:
                    c.first_price = p
                if not c.snapshots or c.snapshots[-1][0] != slot:
                    c.snapshots.append((slot, p))
                else:
                    c.snapshots[-1] = (slot, p)
            while c.flow and c.flow[0][0] < slot - 900:
                c.flow.popleft()
            while c.snapshots and c.snapshots[0][0] < slot - 2_400:
                c.snapshots.popleft()
        return touched

    def elapsed_seconds(self, slot):
        if self.first_block_time is not None and self.last_block_time is not None:
            return max(0, self.last_block_time - self.first_block_time)
        if self.first_slot is None:
            return 0
        return int((slot - self.first_slot) * 0.4)

    # -- derived stats ------------------------------------------------------

    @staticmethod
    def flow_stats(c, slot, window):
        buy = sell = creator_sell = 0
        for s, signed, is_creator in c.flow:
            if s < slot - window:
                continue
            if signed >= 0:
                buy += signed
            else:
                sell += -signed
                if is_creator:
                    creator_sell += -signed
        return buy, sell, creator_sell

    @staticmethod
    def price_ago(c, slot, lookback):
        target = slot - lookback
        best = None
        for s, p in c.snapshots:
            if s <= target:
                best = p
            else:
                break
        return best

    @staticmethod
    def recent_peak(c, slot, window):
        peak = None
        for s, p in c.snapshots:
            if s >= slot - window and (peak is None or p > peak):
                peak = p
        return peak

    # -- exits ---------------------------------------------------------------

    def estimated_multiple(self, state, mint, holding):
        curve = state.curves.get(mint)
        if curve is None or holding.cost_lamports <= 0:
            return None
        vt = curve.virtual_token_reserves
        vq = curve.virtual_quote_reserves
        tokens = holding.token_amount
        if vt <= 0 or vq <= 0 or tokens <= 0:
            return None
        gross = vq * tokens // (vt + tokens)
        net = gross * (10_000 - FEE_BPS_ESTIMATE) // 10_000
        return net / holding.cost_lamports

    def sell_orders(self, state, slot, elapsed):
        orders = []
        pending_sells = {
            p.order["mint"] for p in state.pending.values() if p.order["side"] == "sell"
        }
        for mint in sorted(state.positions):
            if mint in pending_sells:
                continue
            curve = state.curves.get(mint)
            if curve is not None and curve.complete:
                continue  # the harness closes completed coins itself
            holding = state.positions[mint]
            entry = self.entries.setdefault(
                mint, {"slot": slot, "peak": 1.0, "partial_done": False}
            )
            mult = self.estimated_multiple(state, mint, holding)
            if mult is not None and mult > entry["peak"]:
                entry["peak"] = mult
            held = slot - entry["slot"]
            c = self.coins.get(mint)
            reason = None
            fraction = 1.0
            if elapsed >= FLATTEN_AFTER_SEC:
                reason = "flatten"
            elif mult is not None and mult >= TAKE_ALL_AT:
                reason = "take_all"
            elif mult is not None and mult <= STOP_AT:
                reason = "stop"
            elif (
                mult is not None
                and entry["peak"] >= TRAIL_ARM_AT
                and mult <= entry["peak"] * TRAIL_FRACTION
            ):
                reason = "trail"
            elif held >= MAX_HOLD_SLOTS:
                reason = "time"
            elif held >= STALE_HOLD_SLOTS and (mult is None or mult < STALE_CEILING):
                reason = "stale"
            elif c is not None and held >= 120:
                buy, sell, _ = self.flow_stats(c, slot, 110)
                if sell > buy * 1.6 and sell >= 250_000_000 and (mult is None or mult < 1.10):
                    reason = "flow_reversal"
            elif (
                mult is not None
                and mult >= TAKE_PARTIAL_AT
                and not entry["partial_done"]
            ):
                reason = "take_partial"
                fraction = 0.5
            if reason is None:
                continue
            amount = int(holding.token_amount * fraction)
            if amount <= 0:
                continue
            if fraction >= 1.0:
                amount = holding.token_amount
                entry["partial_done"] = True
            else:
                entry["partial_done"] = True
            orders.append(
                {
                    "side": "sell",
                    "mint": mint,
                    "token_amount": amount,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                }
            )
        return orders

    # -- entries -------------------------------------------------------------

    def urgency(self, elapsed):
        """0 = picky, 3 = the distinct-coin guardrail is at risk."""
        done = len(self.bought)
        if elapsed > 16_200 and done < TARGET_DISTINCT:
            return 3
        if elapsed > 10_800 and done < 16:
            return 2
        if elapsed > 5_400 and done < 8:
            return 1
        return 0

    def candidate_score(self, state, mint, slot, urgency):
        c = self.coins.get(mint)
        curve = state.curves.get(mint)
        if c is None or curve is None or curve.complete:
            return None
        if not (MIN_REAL_RESERVE <= curve.real_quote_reserves <= MAX_REAL_RESERVE):
            return None
        min_trades = MIN_TRADES - 3 * urgency
        min_buyers = MIN_BUYERS - urgency
        if c.trades < min_trades or len(c.buyers) < min_buyers:
            return None
        if c.created_slot is not None and slot - c.created_slot < 15:
            return None
        p = self.price(curve)
        if p is None or c.first_price is None:
            return None
        if p / c.first_price > MAX_RUN_FROM_FIRST + urgency:
            return None
        ago = self.price_ago(c, slot, MOMENTUM_LOOKBACK_SLOTS)
        if ago is None or ago <= 0:
            return None
        momentum = p / ago
        if not (MIN_MOMENTUM - 0.03 * urgency <= momentum <= MAX_MOMENTUM):
            return None
        peak = self.recent_peak(c, slot, FLOW_WINDOW_SLOTS)
        if peak is not None and p < peak * MAX_DROP_FROM_RECENT_PEAK:
            return None
        buy, sell, creator_sell = self.flow_stats(c, slot, FLOW_WINDOW_SLOTS)
        if buy < MIN_FLOW_BUY_LAMPORTS // (1 + urgency):
            return None
        if buy < sell * (MIN_FLOW_RATIO - 0.25 * urgency):
            return None
        if creator_sell > buy // 8:
            return None
        score = (
            (momentum - 1.0) * 3.0
            + min(buy / max(sell, 1), 6.0) * 0.35
            + min(len(c.buyers), 40) * 0.02
            + min(curve.real_quote_reserves / SOL, 40.0) * 0.01
        )
        return score

    def buy_orders(self, state, touched, slot, elapsed, room):
        if room <= 0 or elapsed >= NO_NEW_BUYS_AFTER_SEC:
            # Late-window exception: only tiny guardrail-completion buys.
            if not (elapsed < FLATTEN_AFTER_SEC and len(self.bought) < 21 and room > 0):
                return []
        urgency = self.urgency(elapsed)
        pending_mints = {p.order["mint"] for p in state.pending.values()}
        seen = set()
        scored = []
        for mint in touched:
            if mint in seen or mint in pending_mints:
                continue
            if mint in state.positions:
                continue
            seen.add(mint)
            score = self.candidate_score(state, mint, slot, urgency)
            if score is None:
                continue
            # No re-entries at all: in the dev window second entries on the
            # same coin systematically bought the echo of the first move.
            if mint in self.bought:
                continue
            scored.append((score, mint))
        scored.sort(key=lambda item: (-item[0], item[1]))
        orders = []
        free_cash = state.free_cash_lamports()
        for score, mint in scored:
            if len(orders) >= room:
                break
            cap = state.max_buy_lamports(mint)
            if cap < MIN_BUY_LAMPORTS:
                continue
            want = MAX_POSITION_LAMPORTS
            if urgency >= 3 and len(self.bought) < TARGET_DISTINCT:
                want = 40_000_000
            size = min(cap * 95 // 100, want, free_cash // 2)
            if size < MIN_BUY_LAMPORTS:
                continue
            orders.append(
                {
                    "side": "buy",
                    "mint": mint,
                    "quote_lamports": size,
                    "max_slippage_bps": BUY_SLIPPAGE_BPS,
                }
            )
            self.bought.add(mint)
            self.entries[mint] = {"slot": slot, "peak": 1.0, "partial_done": False}
            free_cash -= size + state.tx_fee_lamports()
        return orders

    # -- protocol callbacks ---------------------------------------------------

    def on_batch(self, state, batch):
        slot = batch["slot"]
        touched = self.observe(state, batch)
        elapsed = self.elapsed_seconds(slot)
        orders = self.sell_orders(state, slot, elapsed)
        max_open = state.hello["caps"]["max_open_positions"]
        room = max_open - state.committed_position_count()
        # A full exit decided this batch frees its slot only after it fills,
        # so do not count it as room yet.
        orders.extend(self.buy_orders(state, touched, slot, elapsed, room))
        cap = state.hello["caps"]["max_orders_per_batch"]
        return orders[:cap]


def main():
    bot = Bot()
    makefun_bot.run(bot.on_batch)


if __name__ == "__main__":
    main()
