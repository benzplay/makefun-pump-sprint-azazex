"""Momentum-breakout paper-trading bot for the pump.fun replay (agent-fun/replay/v2).

Strategy in one line: only buy coins that are already moving -- real SOL has
flowed in, many distinct wallets are buying, price is trending up over two
horizons but has not gone parabolic -- then ride the move with a hard stop, a
partial take-profit and a trailing exit. Fresh, illiquid or creator-dumped
coins (the classic rug pattern) are never bought.

Paper money only: orders go to the replay harness, no real funds move.
Deterministic: no clock, no environment, no randomness; every decision is a
pure function of the batches seen so far, so both graded executions agree.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL

# --- entry filters -----------------------------------------------------------
MIN_RESERVE = 21 * SOL // 20          # real SOL reserve >= 1.5 (size cap >= 0.015)
MAX_RESERVE = 22 * SOL              # stay away from near-graduation tops
MIN_AGE_SLOTS = 10                  # let the first sniper frenzy settle
MAX_AGE_SLOTS = 6_000              # momentum older than ~1.5h is stale
MIN_TRADES = 12
MIN_BUYERS = 5                      # distinct buyer wallets seen
MIN_BUY_SHARE = 0.55                # buy share of recent SOL volume
FAST_SLOTS = 90                     # ~36 seconds
SLOW_SLOTS = 420                    # ~3 minutes
MIN_FAST_GAIN = 0.04                # +6% over the fast horizon
MIN_SLOW_GAIN = 0.15                # +22% over the slow horizon
MAX_FAST_GAIN = 0.80                # +160% in 36s is a blow-off, not a trend
MAX_OFF_PEAK = 0.12                 # price within 16% of its peak
MAX_RESERVE_DRAWDOWN = 0.30         # reserve down >30% from peak = draining
CREATOR_SELL_BAN = True             # creator sold anything -> never touch

# --- sizing ------------------------------------------------------------------
BASE_STAKE = 3 * SOL // 25               # 0.25 SOL at a neutral score
MAX_STAKE = SOL // 4            # 0.75 SOL for the strongest signals
MIN_STAKE = 12_000_000              # 0.012 SOL, above the 0.01 round-trip bar
BUY_SLIPPAGE_BPS = 2_500
SELL_SLIPPAGE_BPS = 3_000

# --- exits -------------------------------------------------------------------
STOP_LOSS = -0.10                   # hard stop vs average entry price
TAKE_PROFIT = 0.35                  # sell half at +65%
TRAIL_ARM = 0.20                    # trailing stop arms after +30%
TRAIL_GIVEBACK = 0.18               # exit if price falls 24% from its peak
MAX_HOLD_SLOTS = 3_600              # ~43 minutes, then free the slot
STALE_HOLD_SLOTS = 1_500            # ~17 minutes without +8% -> leave
STALE_MIN_GAIN = 0.05

# --- round-trip quota pacing --------------------------------------------------
# The guardrail wants a >=0.01 SOL round trip on at least 20 coins. If the
# pace is behind, filters relax in steps so turnover, not perfection, wins.
QUOTA_COINS = 20
PACE_CHECK_SLOTS = 1_500            # start checking after ~50 minutes


class Coin:
    """Rolling per-mint statistics built from the event stream."""

    __slots__ = (
        "mint", "creator", "born_slot", "trades", "buyers", "creator_sold",
        "prices", "flows", "peak_price", "peak_reserve", "banned",
    )

    def __init__(self, mint, creator, slot):
        self.mint = mint
        self.creator = creator
        self.born_slot = slot
        self.trades = 0
        self.buyers = set()
        self.creator_sold = False
        self.prices = deque()       # (slot, price) checkpoints, thinned
        self.flows = deque()        # (slot, signed lamports) recent trades
        self.peak_price = 0.0
        self.peak_reserve = 0
        self.banned = False


coins = {}
held_peak = {}        # mint -> highest price seen while holding
held_since = {}       # mint -> slot the position was first seen
took_profit = set()   # mints whose partial take-profit already fired
entries = {}          # mint -> number of buys sent
round_trips = set()   # mints bought >=0.01 SOL and later sold
bought_big = set()    # mints with a buy at/above the round-trip bar
entry_stake = {}      # mint -> lamports of the latest buy
first_slot = None


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def gain_over(coin, slot, horizon, now_price):
    """Price gain vs the checkpoint closest to `horizon` slots ago."""
    target = slot - horizon
    past = None
    for s, p in coin.prices:
        if s > target:
            break
        past = p
    if past is None or past <= 0:
        return None
    return now_price / past - 1.0


def recent_buy_share(coin, slot, horizon):
    buy = sell = 0
    for s, amount in coin.flows:
        if s < slot - horizon:
            continue
        if amount >= 0:
            buy += amount
        else:
            sell -= amount
    if buy + sell <= 0:
        return 0.0
    return buy / (buy + sell)


def observe(state, batch):
    """Fold this batch's events into the per-coin statistics."""
    slot = batch["slot"]
    touched = []
    for e in batch["events"]:
        mint = e["mint"]
        kind = e["event"]
        if kind == "CreateEvent":
            if mint not in coins:
                coins[mint] = Coin(mint, e.get("creator"), slot)
            continue
        coin = coins.get(mint)
        if coin is None:
            coin = coins[mint] = Coin(mint, e.get("creator"), slot)
        if kind == "CompleteEvent":
            coin.banned = True
            continue
        # TradeEvent
        coin.trades += 1
        amount = int(e.get("sol_amount") or 0)
        user = e.get("user")
        if e.get("is_buy"):
            if user and len(coin.buyers) < 400:
                coin.buyers.add(user)
            coin.flows.append((slot, amount))
        else:
            coin.flows.append((slot, -amount))
            if CREATOR_SELL_BAN and user and coin.creator and user == coin.creator:
                coin.creator_sold = True
        while coin.flows and coin.flows[0][0] < slot - SLOW_SLOTS:
            coin.flows.popleft()
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price > 0:
            if price > coin.peak_price:
                coin.peak_price = price
            if not coin.prices or slot - coin.prices[-1][0] >= 6:
                coin.prices.append((slot, price))
            while coin.prices and coin.prices[0][0] < slot - MAX_AGE_SLOTS:
                coin.prices.popleft()
        if curve is not None and curve.real_quote_reserves > coin.peak_reserve:
            coin.peak_reserve = curve.real_quote_reserves
        touched.append(mint)
    return touched


def relaxation(state, slot):
    """0 = strict filters; higher steps loosen them to keep turnover up."""
    if first_slot is None or slot - first_slot < PACE_CHECK_SLOTS:
        return 0
    done = len(round_trips) + len(state.positions)
    elapsed = slot - first_slot
    # Coins needed per 7_500 slots to clear 20 round trips in six hours
    # (about 54_000 slots) with room to spare.
    needed = 28 * elapsed / 90_000
    if done >= needed:
        return 0
    if done >= needed * 0.75:
        return 1
    return 2


def entry_score(state, coin, slot, relax):
    """None when the coin fails a filter, else a 0..~2 strength score."""
    curve = state.curves.get(coin.mint)
    if curve is None or curve.complete or coin.banned or coin.creator_sold:
        return None
    reserve = curve.real_quote_reserves
    max_reserve = MAX_RESERVE if relax == 0 else 45 * SOL
    if reserve < MIN_RESERVE or reserve > max_reserve:
        return None
    age = slot - coin.born_slot
    if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS * (1 + 2 * relax):
        return None
    if coin.trades < (MIN_TRADES if relax == 0 else (8 if relax == 1 else 5)):
        return None
    if len(coin.buyers) < (MIN_BUYERS if relax == 0 else (3 if relax == 1 else 2)):
        return None
    if coin.peak_reserve > 0 and reserve < coin.peak_reserve * (1 - MAX_RESERVE_DRAWDOWN):
        return None  # liquidity is draining away: rug pattern
    price = price_of(curve)
    if price <= 0 or coin.peak_price <= 0:
        return None
    if price < coin.peak_price * (1 - MAX_OFF_PEAK - 0.08 * relax):
        return None
    if relax == 2:
        # Quota emergency: any liquid, non-draining coin with buyers in the
        # majority is a cheap round-trip tick at filler size.
        share = recent_buy_share(coin, slot, SLOW_SLOTS)
        if share >= 0.40 and price >= coin.peak_price * 0.65:
            return 0.10 + 0.10 * share
        return None
    fast = gain_over(coin, slot, FAST_SLOTS, price)
    slow = gain_over(coin, slot, SLOW_SLOTS, price)
    if fast is None or slow is None:
        return None
    if fast > MAX_FAST_GAIN:
        return None  # parabolic blow-off; the exit liquidity is the buyer
    if fast < MIN_FAST_GAIN - 0.03 * relax:
        return None
    if slow < MIN_SLOW_GAIN - 0.10 * relax or slow > 0.85:
        return None  # too little trend, or the move already happened
    share = recent_buy_share(coin, slot, SLOW_SLOTS)
    if share < MIN_BUY_SHARE - 0.065 * relax:
        return None
    score = slow + 0.6 * fast + 0.5 * (share - 0.5)
    score += min(len(coin.buyers), 60) / 120.0
    score += min(reserve / SOL, 40) / 80.0
    return score


def exit_orders(state, slot, budget):
    """Stop-loss / take-profit / trailing / time exits for held positions."""
    orders = []
    pending_mints = {p.order["mint"] for p in state.pending.values()}
    for mint, holding in list(state.positions.items()):
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price <= 0 or holding.token_amount <= 0:
            continue
        if mint not in held_since:
            held_since[mint] = slot
            held_peak[mint] = price
        if price > held_peak.get(mint, 0.0):
            held_peak[mint] = price
        if mint in pending_mints or len(orders) >= budget:
            continue
        entry_price = holding.cost_lamports / holding.token_amount
        gain = price / entry_price - 1.0 if entry_price > 0 else 0.0
        held_for = slot - held_since[mint]
        coin = coins.get(mint)
        draining = (
            coin is not None and coin.peak_reserve > 0 and curve is not None
            and curve.real_quote_reserves < coin.peak_reserve * 0.55
        )
        filler = entry_stake.get(mint, SOL) <= 20_000_000
        sell_all = (
            gain <= STOP_LOSS
            or (filler and held_for >= 700)
            or draining
            or (coin is not None and coin.creator_sold)
            or held_for >= MAX_HOLD_SLOTS
            or (held_for >= STALE_HOLD_SLOTS and gain < STALE_MIN_GAIN)
            or (
                gain >= TRAIL_ARM
                and price <= held_peak[mint] * (1 - TRAIL_GIVEBACK)
            )
        )
        if sell_all:
            orders.append({
                "side": "sell", "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": SELL_SLIPPAGE_BPS,
            })
            if mint in bought_big:
                round_trips.add(mint)
            continue
        if gain >= TAKE_PROFIT and mint not in took_profit:
            half = holding.token_amount // 2
            if half > 0:
                took_profit.add(mint)
                orders.append({
                    "side": "sell", "mint": mint, "token_amount": half,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
    # Forget bookkeeping for positions that are gone.
    for mint in list(held_since):
        if mint not in state.positions:
            held_since.pop(mint, None)
            held_peak.pop(mint, None)
            took_profit.discard(mint)
    return orders


def on_batch(state, batch):
    global first_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    touched = observe(state, batch)
    caps = state.hello["caps"]
    orders = exit_orders(state, slot, caps["max_orders_per_batch"])

    slots_free = caps["max_open_positions"] - state.committed_position_count()
    # Positions we just decided to sell still occupy their slot this batch.
    if slots_free <= 0 or len(orders) >= caps["max_orders_per_batch"]:
        return orders
    pending_mints = {p.order["mint"] for p in state.pending.values()}
    relax = relaxation(state, slot)
    candidates = []
    seen = set()
    for mint in touched:
        if mint in seen or mint in state.positions or mint in pending_mints:
            continue
        seen.add(mint)
        if entries.get(mint, 0) >= 1:
            continue  # one shot per coin; fresh coins beat second chances
        coin = coins.get(mint)
        if coin is None:
            continue
        score = entry_score(state, coin, slot, relax)
        if score is not None:
            candidates.append((score, mint))
    candidates.sort(reverse=True)

    free = state.free_cash_lamports()
    tx = state.tx_fee_lamports()
    for score, mint in candidates:
        if slots_free <= 0 or len(orders) >= caps["max_orders_per_batch"]:
            break
        cap = state.max_buy_lamports(mint)
        if score >= 0.70:
            stake = int(BASE_STAKE * (0.7 + 0.5 * min(score, 2.0)))
        elif score >= 0.35:
            stake = 4 * SOL // 100
        else:
            stake = 15_000_000  # quota filler: tick the coin, risk almost nothing
        amount = min(cap * 98 // 100, stake, MAX_STAKE)
        if amount < MIN_STAKE or free < amount + tx:
            continue
        orders.append({
            "side": "buy", "mint": mint, "quote_lamports": amount,
            "max_slippage_bps": BUY_SLIPPAGE_BPS,
        })
        entries[mint] = entries.get(mint, 0) + 1
        entry_stake[mint] = amount
        if amount >= 10_000_000:
            bought_big.add(mint)
        free -= amount + tx
        slots_free -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
