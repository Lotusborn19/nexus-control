#!/usr/bin/env python3
"""
nyx_doctor -- why isn't the bot trading?

    python nyx_doctor.py                      # BTC-USD across every timeframe
    python nyx_doctor.py --product ETH-USD

Replays the same candles the backtest uses, but instead of counting trades it
counts REASONS. Tells you which filter is doing the blocking, and what the
market would have to do for a setup to pass.
"""
import argparse
import sys

import nyx_trader as N


def diagnose(md, product, granularity):
    N.CFG.product_id = product
    N.CFG.granularity = granularity
    candles = md.candles(product, granularity, N.CFG.lookback)
    if len(candles) < 130:
        print(f"{granularity:<16} only {len(candles)} candles returned, skipping")
        return

    closes = [c.close for c in candles]
    highs = [c.high for c in candles]
    lows = [c.low for c in candles]

    f = N.ema(closes, N.CFG.ema_fast)
    s = N.ema(closes, N.CFG.ema_slow)
    t = N.ema(closes, N.CFG.trend_ema)
    r = N.rsi(closes, N.CFG.rsi_len)
    a = N.atr(highs, lows, closes, N.CFG.atr_len)

    start = max(N.CFG.trend_ema, N.CFG.ema_slow) + 5
    crosses = uptrend = rsi_ok = vol_ok = fee_ok = 0

    for i in range(start, len(candles)):
        if not (f[i - 1] <= s[i - 1] and f[i] > s[i]):
            continue
        crosses += 1
        px = closes[i]
        if px <= t[i]:
            continue
        uptrend += 1
        if r[i] >= N.CFG.rsi_long_max:
            continue
        rsi_ok += 1
        if a[i] / px < N.CFG.min_atr_pct:
            continue
        vol_ok += 1
        if (N.CFG.atr_target_mult * a[i]) / px >= 2 * N.CFG.fee_rate * N.CFG.min_edge_multiple:
            fee_ok += 1

    # what the market is actually offering right now
    px = closes[-1]
    atr_pct = a[-1] / px * 100
    target_pct = N.CFG.atr_target_mult * a[-1] / px * 100
    hurdle = 2 * N.CFG.fee_rate * N.CFG.min_edge_multiple * 100
    needed_atr = hurdle / N.CFG.atr_target_mult

    span_h = N.GRAN_SECONDS[granularity] * len(candles) / 3600
    print(f"\n{granularity}  ({len(candles)} bars = {span_h:.0f}h of history)")
    print(f"  crosses found        {crosses}")
    print(f"  ...above trend       {uptrend}")
    print(f"  ...RSI not overbought{rsi_ok:>4}")
    print(f"  ...enough volatility {vol_ok}")
    print(f"  ...clears fees       {fee_ok}   <- these become trades")
    print(f"  current ATR          {atr_pct:.2f}% of price")
    print(f"  that implies target  {target_pct:.2f}%   (needs {hurdle:.2f}%)")
    if target_pct < hurdle:
        print(f"  VERDICT: fee-blocked. ATR would need to be {needed_atr:.2f}% of price here.")
    elif crosses == 0:
        print("  VERDICT: no crosses in this window. Trend is too smooth or too choppy.")
    elif fee_ok == 0:
        print("  VERDICT: crosses exist but every one failed a filter above.")
    else:
        print(f"  VERDICT: {fee_ok} tradeable setups. Backtest this one.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--product", default="BTC-USD")
    ap.add_argument("--granularity", default=None)
    args = ap.parse_args()

    N.setup_logging(verbose=False)
    md = N.MarketData(None)
    grans = [args.granularity] if args.granularity else [
        "FIVE_MINUTE", "FIFTEEN_MINUTE", "ONE_HOUR", "SIX_HOUR", "ONE_DAY"]

    print(f"diagnosing {args.product}")
    print(f"fee assumption {N.CFG.fee_rate*100:.2f}% per side, "
          f"edge multiple {N.CFG.min_edge_multiple}x")
    for g in grans:
        try:
            diagnose(md, args.product, g)
        except Exception as e:  # noqa: BLE001
            print(f"\n{g}  failed: {e}")

    print("\nIf every timeframe says fee-blocked, that is the honest answer:")
    print("this strategy cannot clear a 0.6%/side fee. Lower CFG.fee_rate only")
    print("if your actual Coinbase fee tier is lower -- check it, do not guess.")


if __name__ == "__main__":
    sys.exit(main())
