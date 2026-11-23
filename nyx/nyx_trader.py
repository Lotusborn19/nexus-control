#!/usr/bin/env python3
"""
NYX // autonomous day-trading agent for Coinbase Advanced Trade
================================================================
Single file. Runs in Termux. Paper mode by default.

    pip install coinbase-advanced-py requests

    python nyx_trader.py --paper          # simulated fills, no keys needed
    python nyx_trader.py --backtest       # replay last N candles
    python nyx_trader.py --live           # real money, requires --i-understand

ARCHITECTURE
    market data  ->  indicators  ->  strategy (deterministic signal)
                                          |
                                     risk manager  (can only VETO or SHRINK)
                                          |
                                     LLM advisor   (can only VETO or SHRINK)
                                          |
                                       broker      (paper | live)

The deterministic strategy is the ONLY thing allowed to open a position.
The LLM never initiates a trade. It can veto one or reduce its size.
That asymmetry is the whole safety design -- do not remove it.

Kill switch: `touch STOP` in the working directory. The loop exits flat.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import signal
import sys
import time
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

import requests

# ----------------------------------------------------------------------------
# CONFIG  -- everything you'd want to tune lives here
# ----------------------------------------------------------------------------


@dataclass
class Config:
    product_id: str = "BTC-USD"
    granularity: str = "FIVE_MINUTE"     # ONE_MINUTE FIVE_MINUTE FIFTEEN_MINUTE ONE_HOUR
    candle_seconds: int = 300
    lookback: int = 300                  # candles held in memory

    # --- strategy -----------------------------------------------------------
    ema_fast: int = 12
    ema_slow: int = 34
    trend_ema: int = 120                 # only long above it, only short below
    rsi_len: int = 14
    rsi_long_max: float = 72.0           # don't chase overbought
    rsi_short_min: float = 28.0
    atr_len: int = 14
    atr_stop_mult: float = 1.8
    atr_target_mult: float = 2.7         # ~1.5 R:R
    min_atr_pct: float = 0.0015          # skip dead chop (ATR < 0.15% of price)
    min_edge_multiple: float = 2.5       # target move must clear round-trip fees by this much
    allow_shorts: bool = False           # spot account: keep False

    # --- risk ---------------------------------------------------------------
    equity_usd: float = 500.0            # paper starting equity / live cap
    risk_per_trade: float = 0.005        # 0.5% of equity risked per trade
    max_position_pct: float = 0.25       # never more than 25% of equity in one position
    max_notional_usd: float = 200.0      # hard ceiling regardless of the above
    daily_loss_limit_pct: float = 0.03   # stop trading for the day at -3%
    max_trades_per_day: int = 6
    cooldown_minutes: int = 20           # after a loss
    max_consecutive_losses: int = 3      # then halt until manually resumed
    fee_rate: float = 0.006              # taker fee assumption for paper fills
    slippage_bps: float = 8.0            # paper fill slippage

    # --- LLM advisor --------------------------------------------------------
    use_llm: bool = False
    llm_model: str = "claude-sonnet-5-5"
    llm_veto_only: bool = True           # DO NOT SET FALSE. see module docstring.

    # --- runtime ------------------------------------------------------------
    poll_seconds: int = 30
    state_file: str = "nyx_state.json"
    log_file: str = "nyx.log"
    stop_file: str = "STOP"


CFG = Config()

log = logging.getLogger("nyx")


def setup_logging(verbose: bool = True) -> None:
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    log.addHandler(sh)
    fh = logging.FileHandler(CFG.log_file)
    fh.setFormatter(fmt)
    log.addHandler(fh)


# ----------------------------------------------------------------------------
# INDICATORS  -- pure python, no numpy/pandas (Termux friendly)
# ----------------------------------------------------------------------------


def ema(values: list[float], length: int) -> list[float]:
    if not values:
        return []
    k = 2.0 / (length + 1.0)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def rsi(closes: list[float], length: int = 14) -> list[float]:
    if len(closes) < length + 1:
        return [50.0] * len(closes)
    out = [50.0] * len(closes)
    gains = losses = 0.0
    for i in range(1, length + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0.0)
        losses += max(-d, 0.0)
    avg_g, avg_l = gains / length, losses / length
    out[length] = 100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l)
    for i in range(length + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        avg_g = (avg_g * (length - 1) + max(d, 0.0)) / length
        avg_l = (avg_l * (length - 1) + max(-d, 0.0)) / length
        out[i] = 100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l)
    return out


def atr(highs: list[float], lows: list[float], closes: list[float], length: int = 14) -> list[float]:
    n = len(closes)
    if n < 2:
        return [0.0] * n
    trs = [highs[0] - lows[0]]
    for i in range(1, n):
        trs.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        ))
    out = [0.0] * n
    if n < length:
        return out
    seed = sum(trs[:length]) / length
    out[length - 1] = seed
    for i in range(length, n):
        out[i] = (out[i - 1] * (length - 1) + trs[i]) / length
    return out


# ----------------------------------------------------------------------------
# MARKET DATA
# ----------------------------------------------------------------------------

GRAN_SECONDS = {
    "ONE_MINUTE": 60, "FIVE_MINUTE": 300, "FIFTEEN_MINUTE": 900,
    "THIRTY_MINUTE": 1800, "ONE_HOUR": 3600, "SIX_HOUR": 21600, "ONE_DAY": 86400,
}


@dataclass
class Candle:
    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float


class MarketData:
    """Candles from Coinbase. Uses the authed SDK when present, public REST otherwise."""

    PUBLIC = "https://api.exchange.coinbase.com"

    def __init__(self, client: Any = None) -> None:
        self.client = client
        self.session = requests.Session()

    def candles(self, product_id: str, granularity: str, limit: int) -> list[Candle]:
        secs = GRAN_SECONDS.get(granularity, 300)
        end = int(time.time())
        start = end - secs * limit
        if self.client is not None:
            try:
                return self._via_sdk(product_id, granularity, start, end)
            except Exception as e:  # noqa: BLE001
                log.warning("SDK candles failed (%s), falling back to public REST", e)
        return self._via_public(product_id, secs, limit)

    def _via_sdk(self, product_id: str, granularity: str, start: int, end: int) -> list[Candle]:
        resp = self.client.get_candles(
            product_id=product_id, start=str(start), end=str(end), granularity=granularity
        )
        raw = resp.to_dict() if hasattr(resp, "to_dict") else resp
        rows = raw.get("candles", [])
        out = [
            Candle(int(c["start"]), float(c["open"]), float(c["high"]),
                   float(c["low"]), float(c["close"]), float(c["volume"]))
            for c in rows
        ]
        out.sort(key=lambda c: c.ts)
        return out

    def _via_public(self, product_id: str, secs: int, limit: int) -> list[Candle]:
        r = self.session.get(
            f"{self.PUBLIC}/products/{product_id}/candles",
            params={"granularity": secs}, timeout=20,
        )
        r.raise_for_status()
        rows = r.json()  # [ time, low, high, open, close, volume ]
        out = [Candle(int(x[0]), float(x[3]), float(x[2]), float(x[1]), float(x[4]), float(x[5]))
               for x in rows]
        out.sort(key=lambda c: c.ts)
        return out[-limit:]

    def last_price(self, product_id: str) -> float:
        r = self.session.get(f"{self.PUBLIC}/products/{product_id}/ticker", timeout=15)
        r.raise_for_status()
        return float(r.json()["price"])


# ----------------------------------------------------------------------------
# STRATEGY
# ----------------------------------------------------------------------------


@dataclass
class Signal:
    action: str                # "buy" | "sell" | "hold"
    price: float
    stop: float = 0.0
    target: float = 0.0
    reason: str = ""
    features: dict = field(default_factory=dict)


class Strategy:
    """EMA cross, gated by a slow trend EMA, an RSI sanity filter and an ATR
    volatility floor. Deliberately boring. Boring is the point."""

    def evaluate(self, candles: list[Candle]) -> Signal:
        need = max(CFG.trend_ema, CFG.ema_slow, CFG.rsi_len, CFG.atr_len) + 5
        if len(candles) < need:
            return Signal("hold", candles[-1].close if candles else 0.0,
                          reason=f"warming up ({len(candles)}/{need} candles)")

        closes = [c.close for c in candles]
        highs = [c.high for c in candles]
        lows = [c.low for c in candles]
        px = closes[-1]

        f = ema(closes, CFG.ema_fast)
        s = ema(closes, CFG.ema_slow)
        t = ema(closes, CFG.trend_ema)
        r = rsi(closes, CFG.rsi_len)
        a = atr(highs, lows, closes, CFG.atr_len)

        cross_up = f[-2] <= s[-2] and f[-1] > s[-1]
        cross_dn = f[-2] >= s[-2] and f[-1] < s[-1]
        atr_now = a[-1]
        atr_pct = atr_now / px if px else 0.0

        feats = {
            "price": round(px, 2), "ema_fast": round(f[-1], 2), "ema_slow": round(s[-1], 2),
            "trend_ema": round(t[-1], 2), "rsi": round(r[-1], 1),
            "atr": round(atr_now, 2), "atr_pct": round(atr_pct * 100, 3),
            "above_trend": px > t[-1],
        }

        if atr_pct < CFG.min_atr_pct:
            return Signal("hold", px, reason=f"volatility too low ({atr_pct*100:.3f}%)", features=feats)

        # Fee reality check. Round trip costs 2x the taker fee. If the target move
        # is not several times that, the setup is a losing trade even when it wins.
        target_move_pct = (CFG.atr_target_mult * atr_now) / px
        round_trip = 2 * CFG.fee_rate
        feats["target_move_pct"] = round(target_move_pct * 100, 3)
        feats["fee_hurdle_pct"] = round(round_trip * CFG.min_edge_multiple * 100, 3)
        if target_move_pct < round_trip * CFG.min_edge_multiple:
            return Signal("hold", px, features=feats, reason=(
                f"fee drag: target {target_move_pct*100:.2f}% vs "
                f"{round_trip*CFG.min_edge_multiple*100:.2f}% hurdle"))

        if cross_up and px > t[-1] and r[-1] < CFG.rsi_long_max:
            return Signal(
                "buy", px,
                stop=px - CFG.atr_stop_mult * atr_now,
                target=px + CFG.atr_target_mult * atr_now,
                reason=f"EMA{CFG.ema_fast}>{CFG.ema_slow} cross, above trend EMA, RSI {r[-1]:.0f}",
                features=feats,
            )

        if CFG.allow_shorts and cross_dn and px < t[-1] and r[-1] > CFG.rsi_short_min:
            return Signal(
                "sell", px,
                stop=px + CFG.atr_stop_mult * atr_now,
                target=px - CFG.atr_target_mult * atr_now,
                reason=f"EMA{CFG.ema_fast}<{CFG.ema_slow} cross, below trend EMA, RSI {r[-1]:.0f}",
                features=feats,
            )

        return Signal("hold", px, reason="no setup", features=feats)


# ----------------------------------------------------------------------------
# RISK
# ----------------------------------------------------------------------------


@dataclass
class Position:
    side: str
    entry: float
    size: float          # base units
    stop: float
    target: float
    opened_ts: int
    order_id: str = ""


@dataclass
class AgentState:
    equity: float = CFG.equity_usd
    day: str = ""
    day_start_equity: float = CFG.equity_usd
    trades_today: int = 0
    consecutive_losses: int = 0
    halted: bool = False
    halt_reason: str = ""
    cooldown_until: float = 0.0
    position: Optional[dict] = None
    history: list = field(default_factory=list)


class RiskManager:
    def __init__(self, state: AgentState) -> None:
        self.s = state

    def roll_day(self) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self.s.day != today:
            self.s.day = today
            self.s.day_start_equity = self.s.equity
            self.s.trades_today = 0
            if self.s.halted and self.s.halt_reason == "daily loss limit":
                self.s.halted, self.s.halt_reason = False, ""
            log.info("--- new session %s | equity $%.2f ---", today, self.s.equity)

    def day_pnl_pct(self) -> float:
        if not self.s.day_start_equity:
            return 0.0
        return (self.s.equity - self.s.day_start_equity) / self.s.day_start_equity

    def can_open(self) -> tuple[bool, str]:
        if self.s.halted:
            return False, f"halted: {self.s.halt_reason}"
        if self.s.position:
            return False, "already in a position"
        if self.s.trades_today >= CFG.max_trades_per_day:
            return False, "max trades for the day"
        if time.time() < self.s.cooldown_until:
            mins = (self.s.cooldown_until - time.time()) / 60
            return False, f"cooldown ({mins:.0f}m left)"
        if self.day_pnl_pct() <= -CFG.daily_loss_limit_pct:
            self.halt("daily loss limit")
            return False, "daily loss limit"
        return True, "ok"

    def size_for(self, sig: Signal) -> float:
        """Position size from risk-per-trade and stop distance, then hard caps."""
        risk_dollars = self.s.equity * CFG.risk_per_trade
        stop_dist = abs(sig.price - sig.stop)
        if stop_dist <= 0:
            return 0.0
        size = risk_dollars / stop_dist
        notional = size * sig.price
        cap = min(self.s.equity * CFG.max_position_pct, CFG.max_notional_usd, self.s.equity)
        if notional > cap:
            size = cap / sig.price
        return math.floor(size * 1e8) / 1e8

    def halt(self, reason: str) -> None:
        self.s.halted, self.s.halt_reason = True, reason
        log.error("HALTED: %s", reason)

    def record_close(self, pnl: float) -> None:
        self.s.equity += pnl
        self.s.trades_today += 1
        if pnl < 0:
            self.s.consecutive_losses += 1
            self.s.cooldown_until = time.time() + CFG.cooldown_minutes * 60
            if self.s.consecutive_losses >= CFG.max_consecutive_losses:
                self.halt(f"{self.s.consecutive_losses} losses in a row")
        else:
            self.s.consecutive_losses = 0


# ----------------------------------------------------------------------------
# LLM ADVISOR  -- veto / shrink only
# ----------------------------------------------------------------------------


class LLMAdvisor:
    URL = "https://api.anthropic.com/v1/messages"

    SYSTEM = (
        "You are a risk reviewer for an automated crypto trading system. A deterministic "
        "strategy has proposed a trade. You cannot propose trades, change direction, or "
        "increase size. You may only APPROVE, REDUCE size, or VETO. Be skeptical: veto on "
        "obvious chop, exhausted moves, or when the stop sits inside recent noise. "
        "Reply with ONLY a JSON object, no prose and no markdown fences: "
        '{"decision":"approve|reduce|veto","size_multiplier":0.0-1.0,"reason":"one short sentence"}'
    )

    def __init__(self, api_key: Optional[str]) -> None:
        self.key = api_key

    def review(self, sig: Signal, candles: list[Candle], state: AgentState) -> tuple[float, str]:
        """Returns (size_multiplier, reason). Fails CLOSED: no key or error -> veto."""
        if not self.key:
            return 0.0, "LLM enabled but ANTHROPIC_API_KEY missing (failing closed)"
        recent = [
            {"o": round(c.open, 2), "h": round(c.high, 2), "l": round(c.low, 2), "c": round(c.close, 2)}
            for c in candles[-30:]
        ]
        payload = {
            "model": CFG.llm_model,
            "max_tokens": 300,
            "system": self.SYSTEM,
            "messages": [{
                "role": "user",
                "content": json.dumps({
                    "product": CFG.product_id,
                    "proposed": {"side": sig.action, "entry": sig.price,
                                 "stop": sig.stop, "target": sig.target, "why": sig.reason},
                    "indicators": sig.features,
                    "last_30_candles": recent,
                    "session": {"trades_today": state.trades_today,
                                "consecutive_losses": state.consecutive_losses,
                                "day_pnl_pct": round(
                                    (state.equity - state.day_start_equity)
                                    / max(state.day_start_equity, 1e-9) * 100, 2)},
                }),
            }],
        }
        try:
            r = requests.post(
                self.URL, timeout=45,
                headers={"content-type": "application/json",
                         "x-api-key": self.key,
                         "anthropic-version": "2023-06-01"},
                json=payload,
            )
            r.raise_for_status()
            text = "".join(b.get("text", "") for b in r.json().get("content", []))
            data = json.loads(text.replace("```json", "").replace("```", "").strip())
        except Exception as e:  # noqa: BLE001
            return 0.0, f"advisor error, vetoing: {e}"

        decision = str(data.get("decision", "veto")).lower()
        reason = str(data.get("reason", ""))[:200]
        if decision == "veto":
            return 0.0, reason
        mult = float(data.get("size_multiplier", 1.0))
        mult = max(0.0, min(1.0, mult))          # never lets it scale up
        if decision == "approve":
            mult = min(mult if mult > 0 else 1.0, 1.0)
        return mult, reason


# ----------------------------------------------------------------------------
# BROKERS
# ----------------------------------------------------------------------------


class PaperBroker:
    name = "paper"

    def buy(self, product_id: str, size: float, price: float) -> dict:
        fill = price * (1 + CFG.slippage_bps / 10000)
        return {"id": f"paper-{uuid.uuid4().hex[:10]}", "fill": fill,
                "fee": fill * size * CFG.fee_rate}

    def sell(self, product_id: str, size: float, price: float) -> dict:
        fill = price * (1 - CFG.slippage_bps / 10000)
        return {"id": f"paper-{uuid.uuid4().hex[:10]}", "fill": fill,
                "fee": fill * size * CFG.fee_rate}


class LiveBroker:
    """Market orders via coinbase-advanced-py. Requires CDP API keys."""
    name = "live"

    def __init__(self, client: Any, md: MarketData) -> None:
        self.client = client
        self.md = md

    def buy(self, product_id: str, size: float, price: float) -> dict:
        quote = round(size * price, 2)
        resp = self.client.market_order_buy(
            client_order_id=uuid.uuid4().hex, product_id=product_id, quote_size=str(quote)
        )
        return self._settle(resp, product_id, price, size)

    def sell(self, product_id: str, size: float, price: float) -> dict:
        resp = self.client.market_order_sell(
            client_order_id=uuid.uuid4().hex, product_id=product_id, base_size=f"{size:.8f}"
        )
        return self._settle(resp, product_id, price, size)

    def _settle(self, resp: Any, product_id: str, price: float, size: float) -> dict:
        d = resp.to_dict() if hasattr(resp, "to_dict") else resp
        oid = (d.get("success_response") or {}).get("order_id", "")
        if not d.get("success", True):
            raise RuntimeError(f"order rejected: {d.get('error_response')}")
        time.sleep(2)
        try:
            fill = self.md.last_price(product_id)
        except Exception:  # noqa: BLE001
            fill = price
        return {"id": oid, "fill": fill, "fee": fill * size * CFG.fee_rate}


# ----------------------------------------------------------------------------
# ENGINE
# ----------------------------------------------------------------------------


class Agent:
    def __init__(self, broker: Any, md: MarketData, advisor: Optional[LLMAdvisor]) -> None:
        self.broker = broker
        self.md = md
        self.advisor = advisor
        self.strategy = Strategy()
        self.state = self._load()
        self.risk = RiskManager(self.state)
        self._running = True

    # -- persistence ---------------------------------------------------------
    def _load(self) -> AgentState:
        if os.path.exists(CFG.state_file):
            try:
                with open(CFG.state_file) as fh:
                    return AgentState(**json.load(fh))
            except Exception as e:  # noqa: BLE001
                log.warning("could not read state (%s), starting fresh", e)
        return AgentState(equity=CFG.equity_usd, day_start_equity=CFG.equity_usd)

    def save(self) -> None:
        tmp = CFG.state_file + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(asdict(self.state), fh, indent=2)
        os.replace(tmp, CFG.state_file)

    # -- position handling ---------------------------------------------------
    def open_position(self, sig: Signal, size: float) -> None:
        order = self.broker.buy(CFG.product_id, size, sig.price) if sig.action == "buy" \
            else self.broker.sell(CFG.product_id, size, sig.price)
        self.state.position = asdict(Position(
            side=sig.action, entry=order["fill"], size=size,
            stop=sig.stop, target=sig.target,
            opened_ts=int(time.time()), order_id=order["id"],
        ))
        log.info("OPEN %s %.8f @ %.2f | stop %.2f target %.2f | %s",
                 sig.action.upper(), size, order["fill"], sig.stop, sig.target, sig.reason)
        self.save()

    def close_position(self, price: float, why: str) -> None:
        p = Position(**self.state.position)
        order = self.broker.sell(CFG.product_id, p.size, price) if p.side == "buy" \
            else self.broker.buy(CFG.product_id, p.size, price)
        exit_px = order["fill"]
        gross = (exit_px - p.entry) * p.size if p.side == "buy" else (p.entry - exit_px) * p.size
        fees = p.entry * p.size * CFG.fee_rate + order.get("fee", 0.0)
        pnl = gross - fees
        self.risk.record_close(pnl)
        self.state.history.append({
            "opened": p.opened_ts, "closed": int(time.time()), "side": p.side,
            "entry": round(p.entry, 2), "exit": round(exit_px, 2),
            "size": p.size, "pnl": round(pnl, 2), "why": why,
        })
        self.state.history = self.state.history[-200:]
        self.state.position = None
        log.info("CLOSE %s @ %.2f | %s | pnl $%.2f | equity $%.2f",
                 p.side.upper(), exit_px, why, pnl, self.state.equity)
        self.save()

    def manage_open(self, price: float) -> bool:
        """Stop / target / time exit. Returns True if we closed."""
        if not self.state.position:
            return False
        p = Position(**self.state.position)
        if p.side == "buy":
            if price <= p.stop:
                self.close_position(price, "stop loss"); return True
            if price >= p.target:
                self.close_position(price, "target"); return True
        else:
            if price >= p.stop:
                self.close_position(price, "stop loss"); return True
            if price <= p.target:
                self.close_position(price, "target"); return True
        if time.time() - p.opened_ts > 6 * 3600:
            self.close_position(price, "time exit (6h)"); return True
        return False

    # -- main loop -----------------------------------------------------------
    def tick(self) -> None:
        self.risk.roll_day()
        candles = self.md.candles(CFG.product_id, CFG.granularity, CFG.lookback)
        if not candles:
            log.warning("no candles returned")
            return
        price = candles[-1].close

        if self.manage_open(price):
            return
        if self.state.position:
            p = Position(**self.state.position)
            unreal = (price - p.entry) * p.size if p.side == "buy" else (p.entry - price) * p.size
            log.debug("holding %s | px %.2f | unrealized $%.2f", p.side, price, unreal)
            return

        sig = self.strategy.evaluate(candles)
        if sig.action == "hold":
            log.debug("hold | %s | %s", sig.reason, sig.features)
            return

        ok, why = self.risk.can_open()
        if not ok:
            log.info("signal %s suppressed: %s", sig.action, why)
            return

        size = self.risk.size_for(sig)
        if size * sig.price < 5:
            log.info("signal %s skipped: size below exchange minimum", sig.action)
            return

        if self.advisor:
            mult, reason = self.advisor.review(sig, candles, self.state)
            if mult <= 0:
                log.info("advisor VETO: %s", reason)
                return
            if mult < 1.0:
                log.info("advisor reduced size to %.0f%%: %s", mult * 100, reason)
                size = math.floor(size * mult * 1e8) / 1e8
                if size * sig.price < 5:
                    log.info("reduced size below minimum, skipping")
                    return

        self.open_position(sig, size)

    def run(self) -> None:
        signal.signal(signal.SIGINT, self._sigint)
        log.info("NYX online | %s | %s | %s broker | equity $%.2f",
                 CFG.product_id, CFG.granularity, self.broker.name, self.state.equity)
        while self._running:
            if os.path.exists(CFG.stop_file):
                log.warning("STOP file detected")
                if self.state.position:
                    self.close_position(self.md.last_price(CFG.product_id), "kill switch")
                break
            try:
                self.tick()
            except requests.RequestException as e:
                log.warning("network issue: %s", e)
            except Exception as e:  # noqa: BLE001
                log.exception("tick failed: %s", e)
            self.save()
            time.sleep(CFG.poll_seconds)
        log.info("NYX offline | equity $%.2f | %d closed trades",
                 self.state.equity, len(self.state.history))

    def _sigint(self, *_: Any) -> None:
        log.info("interrupt received, finishing current tick")
        self._running = False


# ----------------------------------------------------------------------------
# BACKTEST
# ----------------------------------------------------------------------------


def backtest(candles: list[Candle]) -> None:
    """Bar-by-bar replay. Intrabar order is unknown, so a bar touching both stop
    and target is scored as a LOSS. Pessimistic on purpose."""
    strat = Strategy()
    equity = CFG.equity_usd
    pos: Optional[Position] = None
    wins = losses = 0
    need = max(CFG.trend_ema, CFG.ema_slow) + 5

    for i in range(need, len(candles)):
        window = candles[:i + 1]
        bar = candles[i]
        if pos:
            hit_stop = bar.low <= pos.stop if pos.side == "buy" else bar.high >= pos.stop
            hit_tgt = bar.high >= pos.target if pos.side == "buy" else bar.low <= pos.target
            exit_px = pos.stop if hit_stop else (pos.target if hit_tgt else None)
            if exit_px is not None:
                gross = (exit_px - pos.entry) * pos.size if pos.side == "buy" \
                    else (pos.entry - exit_px) * pos.size
                pnl = gross - (pos.entry + exit_px) * pos.size * CFG.fee_rate
                equity += pnl
                wins += pnl > 0
                losses += pnl <= 0
                pos = None
            continue

        sig = strat.evaluate(window)
        if sig.action == "hold":
            continue
        stop_dist = abs(sig.price - sig.stop)
        if stop_dist <= 0:
            continue
        size = min(equity * CFG.risk_per_trade / stop_dist,
                   min(equity * CFG.max_position_pct, CFG.max_notional_usd) / sig.price)
        pos = Position(sig.action, sig.price, size, sig.stop, sig.target, bar.ts)

    n = wins + losses
    ret = (equity - CFG.equity_usd) / CFG.equity_usd * 100
    print("\n=== BACKTEST ===")
    print(f"bars           {len(candles)}")
    print(f"trades         {n}")
    print(f"win rate       {(wins / n * 100) if n else 0:.1f}%  ({wins}W / {losses}L)")
    print(f"start / end    ${CFG.equity_usd:.2f} -> ${equity:.2f}")
    print(f"return         {ret:+.2f}%")
    print("\nA single backtest on one window proves nothing. Fees and slippage")
    print("eat most edges at this timeframe. Treat a good number with suspicion.\n")


# ----------------------------------------------------------------------------
# ENTRY
# ----------------------------------------------------------------------------


def build_client() -> Any:
    key, secret = os.getenv("COINBASE_API_KEY"), os.getenv("COINBASE_API_SECRET")
    if not key or not secret:
        return None
    try:
        from coinbase.rest import RESTClient  # type: ignore
    except ImportError:
        log.error("pip install coinbase-advanced-py")
        return None
    return RESTClient(api_key=key, api_secret=secret.replace("\\n", "\n"))


def main() -> None:
    ap = argparse.ArgumentParser(description="NYX day-trading agent for Coinbase")
    ap.add_argument("--paper", action="store_true", help="simulated fills (default)")
    ap.add_argument("--live", action="store_true", help="REAL MONEY")
    ap.add_argument("--backtest", action="store_true")
    ap.add_argument("--i-understand", action="store_true",
                    help="required with --live: you accept you can lose all of it")
    ap.add_argument("--product", default=CFG.product_id)
    ap.add_argument("--granularity", default=CFG.granularity, choices=list(GRAN_SECONDS))
    ap.add_argument("--equity", type=float, default=CFG.equity_usd)
    ap.add_argument("--llm", action="store_true", help="enable the veto advisor")
    ap.add_argument("--reset", action="store_true", help="wipe saved state")
    args = ap.parse_args()

    CFG.product_id = args.product
    CFG.granularity = args.granularity
    CFG.candle_seconds = GRAN_SECONDS[args.granularity]
    CFG.equity_usd = args.equity
    CFG.use_llm = args.llm
    setup_logging()

    if args.reset and os.path.exists(CFG.state_file):
        os.remove(CFG.state_file)
        log.info("state reset")

    client = build_client()
    md = MarketData(client)

    if args.backtest:
        backtest(md.candles(CFG.product_id, CFG.granularity, CFG.lookback))
        return

    if args.live:
        if not args.i_understand:
            print("Refusing to run live without --i-understand.")
            print("Run --backtest, then --paper for at least a few weeks first.")
            sys.exit(1)
        if client is None:
            print("Live mode needs COINBASE_API_KEY and COINBASE_API_SECRET in the environment.")
            sys.exit(1)
        broker: Any = LiveBroker(client, md)
        log.warning("LIVE MODE -- real orders, real money, cap $%.2f", CFG.max_notional_usd)
    else:
        broker = PaperBroker()

    advisor = LLMAdvisor(os.getenv("ANTHROPIC_API_KEY")) if CFG.use_llm else None
    Agent(broker, md, advisor).run()


if __name__ == "__main__":
    main()
