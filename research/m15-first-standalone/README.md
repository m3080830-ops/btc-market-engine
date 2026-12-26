# M15-first standalone BTC research

Branch: research/m15-first-standalone-20261226
Base: main
Scope: isolated offline replay only; no live orders.

## Approved H1 veto
Variant B blocks an M15 entry only when H1 has completed the entire opposite sequence:
FIRST_BREAK -> RETRACE -> confirmed LH/HL -> REBREAK.
Partial H1 structure or impulse is not a veto.

## Replay design
- M15 owns the EMA9/EMA18 break/reclaim sequence and confirmed LH/HL pivot.
- Pivot confirmation: strict 2-left/2-right swing, available only after the right confirmation candle closes.
- A: H1 veto off. B: full opposite H1 sequence veto.
- Each A/B variant runs M15 mode off and minimal.
- Minimal M15 filter: require 4 closed bars; reject last range > 2.5x median previous 3; reject SHORT lower wick >50% of range; reject LONG upper wick >50%.
- Entry at first available M1 open at/after M15 signal close.
- EXP management: initial SL at confirmed M15 pivot; +0.5R protection to -0.5R; M1 2L/2R swing trailing from +0.7R, monotonic and effective next M1 bar.
- Costs: estimates only (taker 0.08% per side + 5 bps slippage per side; illustrative $100 risk budget).

## Data window
BTC_USDT archived M1/M15/H1 candles: 2026-11-15 07:45 UTC through 2026-12-14 07:45 UTC (end-exclusive). Short comparison window is the final 30 hours of this archive.

## Isolation guarantee
No changes to main.py, strategy.py, mexc_futures_live.py, production deployment, or Neptune. This branch is research-only. The executable replay and its result package are maintained separately from production code.
