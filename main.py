"""Squeeze-Breakout Rotation: an hourly Solana paper-trading bot.

Angle (distinct from a dip ladder or a cash-first bot): stay patient while
hourly volatility is wide and directionless, then rotate into the few assets
that break out of a compressed range with cross-sectional relative strength.
Exposure is scaled by market breadth and by an equity drawdown brake, so the
bot is mostly invested only when several assets confirm the move, and it
trims fast when a breakout fails. Deterministic, standard library only,
speaks agent-fun/bars-replay/v1 on stdin/stdout.
"""

import json
import math
import sys

# --- strategy constants -------------------------------------------------
MIN_HISTORY = 12          # bars of history before the first decision
REBALANCE_EVERY = 8       # hours between scheduled rotations
TOP_N = 3                 # concentrated book: at most three names
MAX_WEIGHT = 0.24         # per-name cap in a strong tape (harness: 25%)
WEAK_MAX_WEIGHT = 0.17    # per-name cap when breadth is poor
MIN_TRADE_USD = 40.0      # ignore dust rebalances (fees would eat them)
MAX_SLIPPAGE_BPS = 160    # bound on next-open move vs latest close
TRAIL_FLOOR = 0.022       # minimum trailing-stop distance from peak
TRAIL_VOL_MULT = 3.2      # trailing stop = max(floor, mult * hourly vol)
TAKE_PROFIT = 0.065       # bank a winner that stalls after a big run
COOLDOWN_BARS = 5         # bars to sit out a name after a stop-out


def log_returns(closes):
    return [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]


def mean(xs):
    return sum(xs) / len(xs) if xs else 0.0


def stdev(xs):
    if len(xs) < 2:
        return 0.0
    m = mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def ema(closes, span):
    if not closes:
        return 0.0
    alpha = 2.0 / (span + 1.0)
    value = closes[0]
    for price in closes[1:]:
        value = alpha * price + (1.0 - alpha) * value
    return value


def pct_change(closes, bars):
    if len(closes) <= bars:
        return 0.0
    return closes[-1] / closes[-1 - bars] - 1.0


class Asset:
    """Per-symbol history and derived features, rebuilt incrementally."""

    def __init__(self, symbol):
        self.symbol = symbol
        self.closes = []
        self.highs = []
        self.lows = []
        self.peak_since_entry = None
        self.cooldown_until = -1

    def add_bar(self, bar):
        self.closes.append(float(bar["c"]))
        self.highs.append(float(bar["h"]))
        self.lows.append(float(bar["l"]))

    @property
    def price(self):
        return self.closes[-1] if self.closes else 0.0

    def hourly_vol(self, bars=14):
        rets = log_returns(self.closes[-(bars + 1):])
        return max(stdev(rets), 0.0015)

    def squeeze_ratio(self):
        """Recent 6h volatility over the prior 18h: below 1 means compression."""
        rets = log_returns(self.closes[-25:])
        if len(rets) < 12:
            return 1.0
        recent = stdev(rets[-6:])
        prior = stdev(rets[:-6]) or recent or 1.0
        return recent / prior if prior > 0 else 1.0

    def breakout(self, lookback=18):
        """How far the close sits above the prior range high (<=0 if inside)."""
        if len(self.highs) < 6:
            return 0.0
        prior_high = max(self.highs[-lookback - 1:-1])
        return self.price / prior_high - 1.0 if prior_high > 0 else 0.0

    def score(self):
        """Risk-adjusted relative strength plus breakout/squeeze bonuses."""
        vol = self.hourly_vol()
        ret6 = pct_change(self.closes, 6)
        ret12 = pct_change(self.closes, 12)
        ret24 = pct_change(self.closes, 24)
        trend = self.price / ema(self.closes[-30:], 14) - 1.0
        value = (0.50 * ret6 + 0.35 * ret12 + 0.15 * ret24) / (vol * 4.0)
        value += 1.6 * min(max(self.breakout(), -0.02), 0.04) / max(vol, 0.004)
        if self.squeeze_ratio() < 0.75 and ret6 > 0:
            value += 0.35          # expansion out of compression
        value += 0.8 * max(min(trend, 0.05), -0.05) / max(vol, 0.004)
        return value


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.unit = 10 ** self.quote_scale
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        self.assets = {s["symbol"]: Asset(s["symbol"]) for s in hello["symbols"]}
        self.scales = {s["symbol"]: s for s in hello["symbols"]}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}       # symbol -> {"qty": int, "cost": int}
        self.peak_equity = self.equity
        self.orders_sent = 0
        self.next_id = 1
        self.seq = -1
        self.warmup = int(hello.get("warmup_bars", 0))

    # -- account helpers --------------------------------------------------
    def position_value(self, symbol):
        pos = self.positions.get(symbol)
        asset = self.assets[symbol]
        if not pos or not asset.closes:
            return 0
        scale = self.scales[symbol]
        denom = 10 ** (int(scale["qty_scale"]) + int(scale["price_scale"]))
        return pos["qty"] * int(asset.closes[-1]) * self.unit // denom

    def apply_batch(self, batch):
        self.seq = int(batch["seq"])
        for bar in batch["bars"]:
            asset = self.assets.get(bar["symbol"])
            if asset is not None:
                asset.add_bar(bar)
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {
            p["symbol"]: {"qty": int(p["qty"]), "cost": int(p["cost_quote_units"])}
            for p in account["positions"]
        }
        self.peak_equity = max(self.peak_equity, self.equity)
        for symbol, asset in self.assets.items():
            if symbol in self.positions and asset.closes:
                if asset.peak_since_entry is None:
                    asset.peak_since_entry = asset.price
                else:
                    asset.peak_since_entry = max(asset.peak_since_entry, asset.price)
            elif symbol not in self.positions:
                asset.peak_since_entry = None

    def order_id(self):
        cid = f"s{self.next_id}"
        self.next_id += 1
        return cid

    def buy_order(self, symbol, notional):
        return {"side": "buy", "client_id": self.order_id(), "symbol": symbol,
                "notional_quote_units": str(int(notional)),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def sell_order(self, symbol, qty):
        return {"side": "sell", "client_id": self.order_id(), "symbol": symbol,
                "qty": str(int(qty)), "max_slippage_bps": MAX_SLIPPAGE_BPS}

    # -- regime ------------------------------------------------------------
    def exposure_cap(self, ranked):
        """Total invested fraction allowed by breadth, SOL trend and drawdown."""
        ready = [a for a in self.assets.values() if len(a.closes) > 12]
        if not ready:
            return 0.0
        breadth = mean([1.0 if pct_change(a.closes, 12) > 0 else 0.0 for a in ready])
        sol = self.assets.get("SOL")
        sol_ret = pct_change(sol.closes, 12) if sol and len(sol.closes) > 12 else 0.0
        if breadth >= 0.71 and sol_ret > 0:
            cap = 0.90
        elif breadth >= 0.57 and sol_ret > -0.01:
            cap = 0.72
        elif breadth >= 0.43:
            cap = 0.45
        elif breadth >= 0.29:
            cap = 0.25
        else:
            cap = 0.12
        # Shock guard: a violent down hour means breakouts are failing;
        # halve exposure until the tape calms, and ramp in over the first
        # day while history is still thin.
        worst_hour = min((pct_change(a.closes, 1) for a in ready), default=0.0)
        if worst_hour < -0.03:
            cap *= 0.45
        elif worst_hour < -0.02:
            cap *= 0.7
        if self.seq < 24:
            cap *= 0.55
        elif self.seq < 40:
            cap *= 0.8
        drawdown = 1.0 - self.equity / self.peak_equity if self.peak_equity else 0.0
        if drawdown > 0.12:
            cap = min(cap, 0.22)
        elif drawdown > 0.07:
            cap = min(cap, 0.45)
        elif drawdown > 0.04:
            cap *= 0.8
        return cap

    def target_weights(self):
        ranked = sorted(
            (a for a in self.assets.values()
             if len(a.closes) > MIN_HISTORY and self.seq > a.cooldown_until),
            key=lambda a: a.score(), reverse=True)
        cap = self.exposure_cap(ranked)
        top_n = TOP_N + 1 if cap >= 0.90 else TOP_N
        chosen = [a for a in ranked[:top_n]
                  if a.score() > 0.20
                  and pct_change(a.closes, 12) > -0.010
                  and pct_change(a.closes, 6) > -0.015
                  # A bounce inside a deep 24h slide is a falling knife,
                  # not a squeeze breakout: skip it until the slide ends.
                  and (len(a.closes) <= 24
                       or pct_change(a.closes, 24) > -0.09)]
        if not chosen or cap <= 0:
            return {}
        raw = {a.symbol: max(a.score(), 0.05) / a.hourly_vol() for a in chosen}
        total = sum(raw.values())
        per_name = MAX_WEIGHT if cap >= 0.72 else WEAK_MAX_WEIGHT
        weights = {}
        for symbol, value in raw.items():
            weights[symbol] = min(per_name, cap * value / total)
        # If the per-name cap left budget unused, top up the strongest name
        # only while it stays under the cap; leftover stays as dry powder.
        return weights

    # -- exits --------------------------------------------------------------
    def stop_exits(self):
        """Full exits for failed breakouts, checked every bar."""
        orders = []
        for symbol in list(self.positions):
            asset = self.assets[symbol]
            pos = self.positions[symbol]
            if not asset.closes or pos["qty"] <= 0:
                continue
            peak = asset.peak_since_entry or asset.price
            trail = max(TRAIL_FLOOR, TRAIL_VOL_MULT * asset.hourly_vol())
            from_peak = asset.price / peak - 1.0 if peak else 0.0
            value = self.position_value(symbol)
            gain = value / pos["cost"] - 1.0 if pos["cost"] > 0 else 0.0
            stalled = gain > TAKE_PROFIT and pct_change(asset.closes, 3) < 0
            trend_break = (asset.price < ema(asset.closes[-30:], 18)
                           and pct_change(asset.closes, 6) < -0.012)
            if from_peak < -trail or stalled or trend_break:
                orders.append(self.sell_order(symbol, pos["qty"]))
                asset.cooldown_until = self.seq + COOLDOWN_BARS
                asset.peak_since_entry = None
        return orders

    # -- main decision -------------------------------------------------------
    def decide(self):
        if self.seq < self.warmup or self.seq < MIN_HISTORY:
            return []
        orders = self.stop_exits()
        stopped = {o["symbol"] for o in orders}
        scheduled = (self.seq - MIN_HISTORY) % REBALANCE_EVERY == 0
        # Guarantee the minimum-trade guardrail even in a dead tape: if we
        # are deep into the window with almost no orders, rotate small.
        forced = self.seq >= 36 and self.orders_sent + len(orders) < 10
        if not scheduled and not forced:
            return orders[:self.max_orders]
        targets = self.target_weights()
        if forced and not targets:
            ranked = sorted(self.assets.values(), key=lambda a: a.score(),
                            reverse=True)
            targets = {ranked[0].symbol: 0.12, ranked[1].symbol: 0.10}
        min_notional = int(MIN_TRADE_USD * self.unit)
        # Sells first: names leaving the book, and trims above target.
        for symbol, pos in list(self.positions.items()):
            if symbol in stopped or pos["qty"] <= 0:
                continue
            value = self.position_value(symbol)
            target_value = targets.get(symbol, 0.0) * self.equity
            excess = value - target_value
            if symbol not in targets:
                orders.append(self.sell_order(symbol, pos["qty"]))
            elif excess > max(min_notional, 0.06 * self.equity):
                fraction = min(1.0, excess / value) if value else 1.0
                qty = int(pos["qty"] * fraction)
                if qty > 0:
                    orders.append(self.sell_order(symbol, qty))
        # Buys use cash on hand only; sell proceeds land next bar and are
        # picked up by the following rotation.
        cash = self.cash
        for symbol, weight in sorted(targets.items(),
                                     key=lambda kv: kv[1], reverse=True):
            if symbol in stopped:
                continue
            current = self.position_value(symbol)
            want = weight * self.equity - current
            spend = int(min(want, cash * 0.98))
            if spend >= min_notional:
                orders.append(self.buy_order(symbol, spend))
                cash -= spend
        orders = orders[:self.max_orders]
        self.orders_sent += len(orders)
        return orders


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            bot.apply_batch(msg)
            reply = {"type": "reply", "seq": int(msg["seq"]),
                     "orders": bot.decide()}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
