#!/usr/bin/env python3
"""Replay the exact production BASELINE on archived MEXC candles, Nov 10-24 2026."""
import csv, json, os, sys
from datetime import datetime, timezone

ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0,ROOT)
RUNNER_PATH=os.path.join(ROOT,"tools","full_week_m1_production_backtest.py")
import importlib.util
spec=importlib.util.spec_from_file_location("production_runner",RUNNER_PATH)
runner=importlib.util.module_from_spec(spec); sys.modules[spec.name]=runner; spec.loader.exec_module(runner)

START=int(datetime.fromisoformat("2026-11-10T00:00:00+00:00").timestamp())
END=int(datetime.fromisoformat("2026-11-24T00:00:00+00:00").timestamp())
runner.START=START; runner.END=END; runner.PERIOD_SECONDS=END-START
SYMBOLS=("BTC_USDT","ETH_USDT")
INTERVALS=("Min1","Min15","Min60","Hour4","Day1")
SOURCE={"Min1":"Min1","Min15":"Min15","Min60":"Min60","Hour4":"Hour4","Day1":"Day1"}
OUT=os.path.join(ROOT,"backtest-output","production-baseline-nov10-24-2026")

def iso(ts): return datetime.fromtimestamp(int(ts),timezone.utc).isoformat()

def load_rows(symbol,interval):
    path=os.path.join(ROOT,"backtest-output",f"{symbol}_{SOURCE[interval]}.csv")
    with open(path,newline="") as f: rows=list(csv.DictReader(f))
    out=[]
    for row in rows:
        out.append({"time":int(float(row["time"])),"open":float(row["open"]),"high":float(row["high"]),
                    "low":float(row["low"]),"close":float(row["close"]),"vol":float(row.get("vol",0) or 0)})
    return out

def main():
    os.makedirs(OUT,exist_ok=True)
    data={}; manifest={}
    for symbol in SYMBOLS:
        data[symbol]={}
        for interval in INTERVALS:
            rows=load_rows(symbol,interval)
            data[symbol][interval]=rows
            manifest[f"{symbol}_{interval}"]={"candles":len(rows),"first_open_utc":iso(rows[0]["time"]),"last_open_utc":iso(rows[-1]["time"])}
            print(f"DATA {symbol} {interval} rows={len(rows)} first={iso(rows[0]['time'])} last={iso(rows[-1]['time'])}",flush=True)

    per_symbol={}; all_trades=[]; diagnostics={}
    for symbol in SYMBOLS:
        print(f"BASELINE REPLAY START {symbol}",flush=True)
        result=runner.process_symbol(symbol,data[symbol],"PRODUCTION_BASELINE",trend_min_sl_pct=0.005,range_min_sl_pct=0.005)
        trades=result["closed_trades"]; all_trades.extend(trades)
        per_symbol[symbol]=runner.summarize(trades)
        diagnostics[symbol]={"m1_processed":result["m1_processed"],"htf_visibility_checks":result["htf_visibility_checks"],
          "data_quality":result["data_quality"],"rejections":result["rejections"],
          "h1_counter_reaction_veto_events":result["h1_counter_reaction_veto_events"],"open_at_end":result["open_at_end"]}
        print(f"BASELINE REPLAY DONE {symbol}: closed={len(trades)} open={bool(result['open_at_end'])}",flush=True)

    report={"status":"COMPLETED","variant":"PRODUCTION_BASELINE","period_utc":{"start":iso(START),"end_exclusive":iso(END)},
      "strategy_commit":"210a5f8f7c2fa4b3d1e36f665186b3998d0b4ec3",
      "strategy_file_sha":"4cd0ba60c1c4f6156eec44f476af66081ffb79d1",
      "data_source":{"artifact_id":15027483000,"artifact_name":"h1-m15-sync-backtest-45625257468",
        "original_report_period_utc":{"start":"2026-11-10T00:00:00+00:00","end_exclusive":"2026-11-24T00:00:00+00:00"},
        "note":"Reuses archived MEXC BTC/ETH OHLC candles. No new candle downloads."},
      "methodology":{"execution":"strict chronological M1 replay; entries at next M1 open after signal candle closes",
        "lookahead":"M15/H1/H4/D1 only when fully closed by decision timestamp; runner assertions active",
        "strategy":"Unmodified strategy.py from production commit 210a5f8; no filter toggles",
        "risk":"TREND and other setup minimum SL distance 0.5%; production runner protection/trailing/fees/slippage assumptions unchanged"},
      "data_manifest":manifest,"results_by_symbol":per_symbol,"combined":runner.summarize(all_trades),
      "diagnostics":diagnostics,"trades":all_trades}
    with open(os.path.join(OUT,"report.json"),"w") as f: json.dump(report,f,indent=2)
    with open(os.path.join(OUT,"trades.csv"),"w",newline="") as f:
        fields=list(all_trades[0].keys()) if all_trades else ["symbol","direction","signal_time_utc","entry_time_utc","exit_time_utc","gross_R","net_R_est"]
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(all_trades)
    print("FINAL_REPORT "+json.dumps({"BTC":per_symbol["BTC_USDT"],"ETH":per_symbol["ETH_USDT"],"COMBINED":report["combined"],"diagnostics":diagnostics},indent=2),flush=True)

if __name__=="__main__": main()
