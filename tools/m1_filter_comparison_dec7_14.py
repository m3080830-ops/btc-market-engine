#!/usr/bin/env python3
"""Compare isolated TREND filter variants on identical MEXC candles."""
from __future__ import annotations
import csv, importlib.util, json, os, sys
from collections import Counter
from datetime import datetime, timezone

ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0,ROOT)
RUNNER_PATH=os.path.join(ROOT,"tools","full_week_m1_production_backtest.py")
spec=importlib.util.spec_from_file_location("strict_m1_runner",RUNNER_PATH)
runner=importlib.util.module_from_spec(spec); sys.modules[spec.name]=runner; spec.loader.exec_module(runner)
strategy=runner.strategy
START=int(datetime.fromisoformat("2026-12-07T07:45:00+00:00").timestamp())
END=int(datetime.fromisoformat("2026-12-14T07:45:00+00:00").timestamp())
runner.START=START; runner.END=END; runner.PERIOD_SECONDS=END-START
SYMBOLS=("BTC_USDT","ETH_USDT")
INTERVALS=("Min1","Min15","Min60","Hour4","Day1")
WARMUP={"Min1":22,"Min15":30,"Min60":30,"Hour4":30,"Day1":75}
OUT=os.path.join(ROOT,"backtest-output","m1-filter-comparison-20261207-14")

VARIANTS={
 "BASELINE":(),
 "H4_SOFT_GATE_OFF":("soft_h4",),
 "H1_COUNTER_REACTION_OFF":("h1_counter",),
 "SWING_VETO_OFF":("swing_veto",),
 "H4_SOFT_PLUS_H1_COUNTER_OFF":("soft_h4","h1_counter"),
 "H4_SOFT_PLUS_SWING_VETO_OFF":("soft_h4","swing_veto"),
 "ALL_THREE_OFF":("soft_h4","h1_counter","swing_veto"),
}
def iso(t): return datetime.fromtimestamp(int(t),timezone.utc).isoformat()

def install(flags):
    originals={}
    def patch(name,fn):
        originals[name]=getattr(strategy,name); setattr(strategy,name,fn)
    if "soft_h4" in flags:
        orig=strategy._h4_context
        def h4(*a,**kw):
            x=orig(*a,**kw)
            if x and x.get("strength")=="SOFT":
                x=dict(x); x["strength"]="ALIGNED"
            return x
        patch("_h4_context",h4)
    if "h1_counter" in flags:
        patch("_h1_counter_reaction_veto",lambda *a,**kw:False)
    if "swing_veto" in flags:
        patch("_variant_c_allows",lambda *a,**kw:True)
        patch("_trend_existing_structure_allows",lambda *a,**kw:True)
    return originals

def restore(originals):
    for name,fn in originals.items(): setattr(strategy,name,fn)

def main():
    os.makedirs(OUT,exist_ok=True)
    market={}
    for symbol in SYMBOLS:
        market[symbol]={}
        for interval in INTERVALS:
            path=os.path.join(ROOT,"backtest-output",f"{symbol}_{interval}.csv")
            with open(path,newline="") as f:
                rows=list(csv.DictReader(f))
            for row in rows:
                for key in ("time","open","high","low","close","vol"):
                    row[key]=float(row[key]) if key!="time" else int(float(row[key]))
            market[symbol][interval]=rows
            print(f"ARCHIVED_DATA {symbol} {interval} {len(rows)}",flush=True)

    results={}
    for variant,flags in VARIANTS.items():
        results[variant]={}
        originals=install(flags)
        try:
            for symbol in SYMBOLS:
                calls=Counter(); models=Counter()
                original_find=strategy.find_latest_setup
                def counted(*a,**kw):
                    calls["decisions"]+=1
                    s=original_find(*a,**kw)
                    if s:
                        calls["setups"]+=1; models[str(s.get("model","UNKNOWN"))]+=1
                    return s
                strategy.find_latest_setup=counted
                try:
                    r=runner.process_symbol(symbol,market[symbol],variant,trend_min_sl_pct=.005,range_min_sl_pct=.005)
                finally:
                    strategy.find_latest_setup=original_find
                closed=r["closed_trades"]
                results[variant][symbol]={
                    "m1_processed":r["m1_processed"],
                    "m15_decisions":r["htf_visibility_checks"],
                    "setup_calls":calls["decisions"],
                    "setups_returned":calls["setups"],
                    "models":dict(models),
                    "closed_trades":len(closed),
                    "open_at_end":r["open_at_end"],
                    "summary":runner.summarize(closed),
                    "trades":closed,
                    "rejections":r["rejections"],
                }
                print(f"RESULT {variant} {symbol} setups={calls['setups']} closed={len(closed)}",flush=True)
        finally:
            restore(originals)

    compact={}
    for variant,by_symbol in results.items():
        compact[variant]={}
        all_trades=[]
        for symbol,r in by_symbol.items():
            compact[variant][symbol]={k:v for k,v in r.items() if k not in ("trades","open_at_end")}
            all_trades.extend(r["trades"])
        compact[variant]["COMBINED"]={
            "setups_returned":sum(x["setups_returned"] for x in by_symbol.values()),
            "closed_trades":len(all_trades),
            "summary":runner.summarize(all_trades),
        }
    report={
      "status":"COMPLETED",
      "period_utc":{"start":"2026-12-23T10:00:00+00:00","end_exclusive":"2026-12-24T22:00:00+00:00"},
      "source_commit":"210a5f8f7c2fa4b3d1e36f665186b3998d0b4ec3",
      "data_source_run_id":49246064987,
      "method":"Reuses exact archived MEXC OHLC candle files from workflow run 49246064987 (7-14 Dec 2026). Strict chronological M1 execution for every variant. Only listed strategy vetoes are toggled. RANGE-like regime block, TREND-only requirement, EMA retest, pullback quality, price-action, SL, RR, fees, slippage and trailing remain unchanged.",
      "variant_flags":{k:list(v) for k,v in VARIANTS.items()},
      "results":compact,
      "trades_by_variant":{k:{s:v["trades"] for s,v in x.items()} for k,x in results.items()},
    }
    path=os.path.join(OUT,"filter_comparison.json")
    with open(path,"w") as f: json.dump(report,f,indent=2)
    print("FINAL_COMPARISON",json.dumps(compact,indent=2),flush=True)

if __name__=="__main__": main()
