import csv,importlib.util,json,os,sys
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)));sys.path.insert(0,ROOT)
def load(p,n):
 s=importlib.util.spec_from_file_location(n,p);m=importlib.util.module_from_spec(s);sys.modules[n]=m;s.loader.exec_module(m);return m
runner=load(os.path.join(ROOT,"tools","full_week_m1_production_backtest.py"),"dual_runner")
DATA=os.path.join(ROOT,"backtest-input","archive","backtest-output");OUT=os.path.join(ROOT,"backtest-output","trend_swing_h1_m15");os.makedirs(OUT,exist_ok=True)
def read(p):
 with open(p,newline="") as f:return [{k:int(float(v)) if k=="time" else float(v) for k,v in x.items()} for x in csv.DictReader(f)]
def market():
 d={};manifest={}
 for sym in runner.SYMBOLS:
  d[sym]={}
  for tf in runner.WARMUP_DAYS:
   d[sym][tf]=read(os.path.join(DATA,f"{sym}_{tf}.csv"));manifest[f"{sym}_{tf}"]=len(d[sym][tf])
 return d,manifest
def empty():
 keys=("candidate_signals","passed_h1_filter","passed_m15_filter","passed_both_filters","rejected_h1_filter","rejected_m15_filter","rejected_swing_filter")
 sets=("seen_signal_keys","passed_h1_keys","passed_m15_keys","passed_both_keys","rejected_h1_keys","rejected_m15_keys","rejected_any_keys")
 return {**{k:0 for k in keys},**{k:set() for k in sets}}
def cls(t):
 m=str(t.get("setup_model","")).upper()
 return "TREND" if m.startswith("TREND") else "RANGE" if m.startswith("RANGE") else "OTHER"
def summ(c,o):
 x=runner.summarize(c);x["entries"]=len(c)+len(o);x["open_positions"]=len(o);return x
def run(label,mod,data):
 runner.strategy=mod;trades=[];opens=[];symbols={};diagnostics={};totals={k:0 for k in ("candidate_signals","passed_h1_filter","passed_m15_filter","passed_both_filters","rejected_h1_filter","rejected_m15_filter","rejected_swing_filter")}
 for sym in runner.SYMBOLS:
  if hasattr(mod,"TREND_SWING_FILTER_DIAGNOSTICS"):mod.TREND_SWING_FILTER_DIAGNOSTICS=empty()
  r=runner.process_symbol(sym,data[sym],label,trend_min_sl_pct=.005,range_min_sl_pct=.005)
  c=list(r["closed_trades"]);o=[r["open_at_end"]] if r.get("open_at_end") else []
  trades+=c;opens+=o;symbols[sym]=summ(c,o)
  diagnostics[sym]={"rejections":r["rejections"],"m1_processed":r["m1_processed"],"htf_visibility_checks":r["htf_visibility_checks"],"data_quality":r["data_quality"]}
  if hasattr(mod,"TREND_SWING_FILTER_DIAGNOSTICS"):
   for k in totals:totals[k]+=int(mod.TREND_SWING_FILTER_DIAGNOSTICS.get(k,0))
 by={}
 for typ in ("TREND","RANGE","OTHER"):by[typ]=summ([t for t in trades if cls(t)==typ],[t for t in opens if cls(t)==typ])
 with open(os.path.join(OUT,label+"_trades.csv"),"w",newline="") as f:
  if trades:w=csv.DictWriter(f,fieldnames=list(trades[0]));w.writeheader();w.writerows(trades)
 return {"entries":len(trades)+len(opens),"closed_entries":len(trades),"open_at_end":len(opens),"combined":runner.summarize(trades),"by_symbol":symbols,"by_setup_class":by,"swing_filter":totals,"diagnostics":diagnostics}
def main():
 data,manifest=market();base=load(os.path.join(ROOT,"backtest-input","strategy_iteration_3.py"),"iter3_snapshot");variant=__import__("strategy")
 results={"iteration_3_baseline":run("iteration_3_baseline",base,data),"trend_expansion_h1_m15_swing_filter":run("trend_expansion_h1_m15_swing_filter",variant,data)}
 out={"status":"COMPLETED","period_start_utc":runner.iso(runner.START),"period_end_utc_exclusive":runner.iso(runner.END),"data_source":"Archived identical M1 candles from run 49246064987","data_manifest_candle_counts":manifest,"baseline_commit":"dfa127737915ac64dafdfd982cb5efbe0aeba591","variant_branch":"research/trend-swing-h1-m15-iter3","shared_rules":{"BTC_ETH":"identical","LONG_SHORT":"mirrored HH/HL and LH/LL","swing_pivots":"2 left + 2 right fully closed candles","micro_swing_filter":"each consecutive high/low swing delta >= 0.15 * ATR(14), same ratio H1 and M15","pivot_freshness":"latest pivot no older than 12 closed candles","R":"abs(entry - initial_sl)","MIN_RR":1.0,"minimum_SL_distance":"0.5%","taker_fee_per_side":"0.08%","slippage_per_side":"5 bps model assumption","position_management":"unchanged"},"results":results}
 with open(os.path.join(OUT,"trend_swing_h1_m15_comparison.json"),"w") as f:json.dump(out,f,indent=2)
 print(json.dumps(out,indent=2))
if __name__=="__main__":main()

# November replay uses the archived 2026-11-01 through 2026-11-18 09:24 UTC M1 window.
