#!/usr/bin/env python3
"""Same-data strict M1 comparison: iteration 3 vs relaxed HH/HL-LH/LL gate."""
from __future__ import annotations
import csv, importlib.util, json, os, sys
from datetime import datetime, timezone
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import strategy
RUNNER_PATH=os.path.join(ROOT,"tools","full_week_m1_production_backtest.py")
spec=importlib.util.spec_from_file_location("strict_m1_runner",RUNNER_PATH)
runner=importlib.util.module_from_spec(spec);sys.modules[spec.name]=runner;spec.loader.exec_module(runner)
INTERVALS=("Min1","Min15","Min60","Hour4","Day1")
PERIODS={
 "november":{
  "start":"2026-11-01T00:00:00+00:00","end":"2026-11-18T09:24:00+00:00",
  "data":"backtest-input/november",
 },
 "december":{
  "start":"2026-12-07T07:45:00+00:00","end":"2026-12-14T07:45:00+00:00",
  "data":"backtest-input/december",
 },
}
OUT=os.path.join(ROOT,"backtest-output","trend_only_validation")
os.makedirs(OUT,exist_ok=True)

def ts(v): return int(datetime.fromisoformat(v).timestamp())
def iso(v): return datetime.fromtimestamp(v,timezone.utc).isoformat()
def read_csv(path):
 with open(path,newline="") as f:
  return [{"time":int(float(x["time"])),**{k:float(v) for k,v in x.items() if k!="time"}} for x in csv.DictReader(f)]
def load_market(folder):
 data={};manifest={}
 for symbol in runner.SYMBOLS:
  data[symbol]={}
  for tf in INTERVALS:
   path=os.path.join(ROOT,folder,f"{symbol}_{tf}.csv")
   rows=read_csv(path);data[symbol][tf]=rows
   manifest[f"{symbol}_{tf}"]={"rows":len(rows),"first":iso(rows[0]["time"]),"last":iso(rows[-1]["time"])}
 return data,manifest
def empty_diag():
 return {
  "candidate_signals":0,"passed_h1_filter":0,"passed_m15_filter":0,
  "passed_both_filters":0,"rejected_h1_filter":0,"rejected_m15_filter":0,
  "rejected_swing_filter":0,"rejection_reasons":{},
  "passed_m15_aligned":0,"passed_m15_neutral":0,
  "seen_signal_keys":set(),"passed_h1_keys":set(),"passed_m15_keys":set(),
  "passed_both_keys":set(),"rejected_h1_keys":set(),"rejected_m15_keys":set(),
  "rejected_any_keys":set(),
 }
def empty_existing():
 return {"candidate_signals":0,"passed_h1_filter":0,"passed_m15_filter":0,
  "passed_both_filters":0,"rejected_h1_filter":0,"rejected_m15_filter":0,
  "rejected_swing_filter":0,"rejection_reasons":{},
  "passed_m15_aligned":0,"passed_m15_neutral":0,
  "passed_h1_aligned":0,"passed_h1_neutral":0}
def cls(t):
 m=str(t.get("setup_model","")).upper()
 return "TREND" if m.startswith("TREND") else "RANGE" if m.startswith("RANGE") else "OTHER"
def summary(closed,opened):
 closed=sorted(closed,key=lambda x:x["exit_time_utc"])
 x=runner.summarize(closed)
 x["entries"]=len(closed)+len(opened);x["open_positions"]=len(opened)
 return x
def blank_agg():
 return {k:0 for k in ("candidate_signals","passed_h1_filter","passed_m15_filter","passed_both_filters","rejected_h1_filter","rejected_m15_filter","rejected_swing_filter","passed_m15_aligned","passed_m15_neutral","passed_h1_aligned","passed_h1_neutral")}
def add_diag(dst,src):
 for k in dst:
  if k=="rejection_reasons":
   for reason,count in src.get(k,{}).items():dst[k][reason]=dst[k].get(reason,0)+int(count)
  else:dst[k]+=int(src.get(k,0))
def run_period(label,period,mod,data):
 runner.START=ts(period["start"]);runner.END=ts(period["end"]);runner.PERIOD_SECONDS=runner.END-runner.START
 runner.strategy=mod
 all_closed=[];all_open=[];by_symbol={};diagnostics={}
 add_keys=("candidate_signals","passed_h1_filter","passed_m15_filter","passed_both_filters","rejected_h1_filter","rejected_m15_filter","rejected_swing_filter","passed_m15_aligned","passed_m15_neutral","passed_h1_aligned","passed_h1_neutral")
 totals={"additional_continuation":blank_agg(),"legacy_trend_gate":blank_agg()}
 reasons={"additional_continuation":{},"legacy_trend_gate":{}}
 for symbol in runner.SYMBOLS:
  if hasattr(mod,"TREND_SWING_FILTER_DIAGNOSTICS"):mod.TREND_SWING_FILTER_DIAGNOSTICS=empty_diag()
  if hasattr(mod,"TREND_EXISTING_FILTER_DIAGNOSTICS"):mod.TREND_EXISTING_FILTER_DIAGNOSTICS=empty_existing()
  result=runner.process_symbol(symbol,data[symbol],label,trend_min_sl_pct=.005,range_min_sl_pct=.005)
  closed=list(result["closed_trades"]);opened=[result["open_at_end"]] if result.get("open_at_end") else []
  if label.endswith("_trend_only"):
   unexpected=[x for x in closed+opened if cls(x)!="TREND"]
   if unexpected: raise RuntimeError(f"RANGE/OTHER trade emitted in TREND-only replay: {unexpected[:2]}")
  all_closed.extend(closed);all_open.extend(opened)
  by_symbol[symbol]=summary(closed,opened)
  diagnostics[symbol]={
   "data_quality":result["data_quality"],"m1_processed":result["m1_processed"],
   "htf_visibility_checks":result["htf_visibility_checks"],"rejections":result["rejections"],
  }
  if hasattr(mod,"TREND_SWING_FILTER_DIAGNOSTICS"):
   d=mod.TREND_SWING_FILTER_DIAGNOSTICS
   for k in add_keys:totals["additional_continuation"][k]+=int(d.get(k,0))
   for k,v in d.get("rejection_reasons",{}).items():reasons["additional_continuation"][k]=reasons["additional_continuation"].get(k,0)+v
  if hasattr(mod,"TREND_EXISTING_FILTER_DIAGNOSTICS"):
   d=mod.TREND_EXISTING_FILTER_DIAGNOSTICS
   for k in add_keys:totals["legacy_trend_gate"][k]+=int(d.get(k,0))
   for k,v in d.get("rejection_reasons",{}).items():reasons["legacy_trend_gate"][k]=reasons["legacy_trend_gate"].get(k,0)+v
 by_class={}
 for kind in ("TREND","RANGE","OTHER"):
  by_class[kind]=summary([x for x in all_closed if cls(x)==kind],[x for x in all_open if cls(x)==kind])
 if label.endswith("_trend_only"):
  non_trend=[x for x in all_closed+all_open if cls(x)!="TREND"]
  if non_trend:
   raise RuntimeError(f"TREND-only replay produced non-TREND positions: {non_trend[:3]}")
 trades_path=os.path.join(OUT,f"{label}_trades.csv")
 if all_closed:
  with open(trades_path,"w",newline="") as f:
   w=csv.DictWriter(f,fieldnames=list(all_closed[0]));w.writeheader();w.writerows(sorted(all_closed,key=lambda x:x["entry_time_utc"]))
 return {
  "period_start_utc":period["start"],"period_end_utc_exclusive":period["end"],
  "entries":len(all_closed)+len(all_open),"closed_entries":len(all_closed),"open_at_end":len(all_open),
  "combined":summary(all_closed,all_open),"by_symbol":by_symbol,"by_setup_class":by_class,
  "filter_diagnostics":totals,"filter_rejection_reasons":reasons,"diagnostics":diagnostics,
  "_trades":all_closed,"_open":all_open,
 }
def public_result(r):
 return {k:v for k,v in r.items() if not k.startswith("_")}
def aggregate_periods(label,results):
 closed=sum((r["_trades"] for r in results.values()),[])
 opened=sum((r["_open"] for r in results.values()),[])
 by_symbol={s:summary([t for t in closed if t["symbol"]==s],[t for t in opened if t["symbol"]==s]) for s in runner.SYMBOLS}
 by_class={k:summary([t for t in closed if cls(t)==k],[t for t in opened if cls(t)==k]) for k in ("TREND","RANGE","OTHER")}
 totals={"additional_continuation":blank_agg(),"legacy_trend_gate":blank_agg()}
 reasons={"additional_continuation":{},"legacy_trend_gate":{}}
 for r in results.values():
  for group in totals:
   for k in totals[group]:totals[group][k]+=r["filter_diagnostics"][group][k]
   for k,v in r["filter_rejection_reasons"][group].items():reasons[group][k]=reasons[group].get(k,0)+v
 return {"entries":len(closed)+len(opened),"closed_entries":len(closed),"open_at_end":len(opened),
  "combined":summary(closed,opened),"by_symbol":by_symbol,"by_setup_class":by_class,
  "filter_diagnostics":totals,"filter_rejection_reasons":reasons}
def main():
 baseline_path=os.path.join(ROOT,"backtest-input","strategy_corrected_source.py")
 spec=importlib.util.spec_from_file_location("iteration_3_snapshot",baseline_path)
 baseline=importlib.util.module_from_spec(spec);sys.modules[spec.name]=baseline;spec.loader.exec_module(baseline)
 variant=__import__("strategy")
 results={}
 raw={}
 manifests={}
 for period_name,period in PERIODS.items():
  data,manifest=load_market(period["data"]);manifests[period_name]=manifest
  raw[period_name]={}
  for label,mod in (("corrected_mixed_reference",baseline),("trend_only",variant)):
   raw[period_name][label]=run_period(period_name+"_"+label,period,mod,data)
  results[period_name]={k:public_result(v) for k,v in raw[period_name].items()}
  ref_trend=[x for x in raw[period_name]["corrected_mixed_reference"]["_trades"] if cls(x)=="TREND"]
  cand_trend=[x for x in raw[period_name]["trend_only"]["_trades"] if cls(x)=="TREND"]
  ident=lambda x:(x["symbol"],x["entry_time_utc"],x["direction"],x["setup_model"])
  ref_keys={ident(x) for x in ref_trend}; cand_keys={ident(x) for x in cand_trend}
  results[period_name]["trend_trade_comparison"]={"reference_trend_closed":len(ref_trend),"trend_only_closed":len(cand_trend),"exact_identity_matches":len(ref_keys & cand_keys),"additional_trend_only":len(cand_keys-ref_keys),"not_reproduced_from_reference":len(ref_keys-cand_keys)}
 combined={}
 for label in ("corrected_mixed_reference","trend_only"):
  combined[label]=aggregate_periods(label,{p:raw[p][label] for p in raw})
 out={
  "status":"COMPLETED","reference_strategy_commit":"99f5bc95add54facf61d9f5fbe33bfb44d39ec99",
  "research_branch":"research/relaxed-hhhl-global-trend-20261215",
  "periods":results,"combined_both_periods":combined,"data_manifest":manifests,
  "shared_rules":{
   "BTC_ETH":"identical","LONG_SHORT":"mirrored HH+HL / LH+LL",
   "pivot_confirmation":"2 left + 2 right fully closed bars; pivots usable only after both right bars close",
   "minimum_swing_delta":"0.05 * ATR(14), common H1/M15",
   "pivot_freshness":"24 fully closed candles since pivot confirmation, common H1/M15",
   "legacy_trend_filter":"veto only if H1 or M15 has confirmed opposing structure; neutral/micro structure passes",
   "additional_continuation_filter":"H1 directional structure required; M15 neutral/micro passes and confirmed opposition vetoes",
   "R":"abs(entry - initial_sl)","MIN_RR":1.0,"minimum_SL_distance":"0.5% common BTC/ETH",
   "tradable_regime":"TREND only; RANGE and OTHER are rejected at both public setup selectors",
   "fees":"taker 0.08% per side","slippage":"5 bps per side model",
   "open_position_management":"unchanged; protection and trailing logic unmodified",
   "no_lookahead":"M1 decisions at M1 open after previous close; HTF candles only when interval close <= decision timestamp",
  },
 }
 with open(os.path.join(OUT,"comparison.json"),"w") as f:json.dump(out,f,indent=2)
 print(json.dumps(out,indent=2))
if __name__=="__main__":main()
