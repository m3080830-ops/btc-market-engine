#!/usr/bin/env python3
"""Read-only BTC replay: EXP baseline vs H1 EMA9/18 structure + M15 quality gate. No production changes."""
from __future__ import annotations
import argparse, csv, importlib.util, json, os, statistics, sys
from datetime import datetime, timezone

ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0,ROOT)
import strategy
RUNNER_PATH=os.path.join(ROOT,"tools","full_week_m1_production_backtest.py")
spec=importlib.util.spec_from_file_location("h1_structure_runner",RUNNER_PATH)
runner=importlib.util.module_from_spec(spec);sys.modules[spec.name]=runner;spec.loader.exec_module(runner)

START="2026-11-15T07:45:00+00:00"
END="2026-12-14T07:45:00+00:00"
L=2
R=2
WICK_SHARE=0.45
WICK_BODY=1.5
BREAKOUT_RANGE_MULT=1.5
BREAKOUT_BODY_SHARE=0.70

def ts(s): return int(datetime.fromisoformat(s).timestamp())
def iso(t): return datetime.fromtimestamp(int(t),timezone.utc).isoformat()
def read_csv(path):
    with open(path,newline="") as f:
        return [{"time":int(float(x["time"])),**{k:float(v) for k,v in x.items() if k!="time"}} for x in csv.DictReader(f)]
def ema(values,period):
    if not values:return []
    alpha=2/(period+1); out=[values[0]]
    for x in values[1:]:out.append(alpha*x+(1-alpha)*out[-1])
    return out
def pivots(rows,kind):
    out=[]
    for i in range(L,len(rows)-R):
        p=rows[i][kind]
        neighbours=[x[kind] for x in rows[i-L:i]+rows[i+1:i+R+1]]
        if (all(p>x for x in neighbours) if kind=="high" else all(p<x for x in neighbours)):
            out.append({"index":i,"confirmed_index":i+R,"price":p})
    return out
def h1_structure_ok(rows,direction):
    if len(rows)<25:return False,"insufficient_h1"
    closes=[x["close"] for x in rows]
    e9,e18=ema(closes,9),ema(closes,18)
    i=len(rows)-1;c=rows[i];p=rows[i-1]
    zone=max(e9[i],e18[i]) if direction=="SHORT" else min(e9[i],e18[i])
    prev_zone=max(e9[i-1],e18[i-1]) if direction=="SHORT" else min(e9[i-1],e18[i-1])
    if direction=="SHORT":
        if not (c["close"]<zone and p["close"]>=prev_zone):return False,"no_confirmed_down_cross"
        ps=pivots(rows,"high")
        if len(ps)<2:return False,"not_enough_confirmed_highs"
        a,b=ps[-2],ps[-1]
        if b["confirmed_index"]>i or a["confirmed_index"]>i:return False,"unconfirmed_swing"
        if b["price"]>=a["price"]:return False,"no_lower_high"
        if b["index"]<=a["index"]:return False,"invalid_swing_order"
        return True,"passed"
    else:
        if not (c["close"]>zone and p["close"]<=prev_zone):return False,"no_confirmed_up_cross"
        ps=pivots(rows,"low")
        if len(ps)<2:return False,"not_enough_confirmed_lows"
        a,b=ps[-2],ps[-1]
        if b["confirmed_index"]>i or a["confirmed_index"]>i:return False,"unconfirmed_swing"
        if b["price"]<=a["price"]:return False,"no_higher_low"
        if b["index"]<=a["index"]:return False,"invalid_swing_order"
        return True,"passed"
def m15_quality_ok(rows,direction):
    if len(rows)<24:return False,"insufficient_m15"
    quartet=rows[-4:]
    for j,c in enumerate(quartet):
        rng=max(0.0,c["high"]-c["low"])
        if rng<=0:continue
        body=abs(c["close"]-c["open"])
        if direction=="SHORT":
            wick=min(c["open"],c["close"])-c["low"]
        else:
            wick=c["high"]-max(c["open"],c["close"])
        if wick>=WICK_SHARE*rng and wick>=WICK_BODY*body:
            return False,f"opposing_wick_m15_{j+1}"
        prev=rows[-24+j:-4+j] if j<4 else rows[-20:-4]
        ranges=[x["high"]-x["low"] for x in prev]
        med=statistics.median(ranges) if ranges else 0
        if med>0 and rng>BREAKOUT_RANGE_MULT*med and body>=BREAKOUT_BODY_SHARE*rng:
            return False,f"extended_breakout_m15_{j+1}"
    return True,"passed"
class Gate:
    def __init__(self,base):
        self.base=base
        self.counts={"h1_decisions":0,"base_candidates":0,"h1_pass":0,"m15_pass":0,"both_pass":0,"rejected_h1":0,"rejected_m15":0,"reasons":{}}
    def __getattr__(self,n):return getattr(self.base,n)
    def find_latest_setup(self,h4,h1,m15,d1=None,as_of_ts=None,**kw):
        # The requested entry is evaluated only once per completed H1.
        if as_of_ts is None or int(as_of_ts)%3600!=0:return None
        self.counts["h1_decisions"]+=1
        h1_closed=[x for x in h1 if int(x["time"])+3600<=int(as_of_ts)]
        m15_closed=[x for x in m15 if int(x["time"])+900<=int(as_of_ts)]
        if len(m15_closed)<24 or len(h1_closed)<25:
            self.counts["rejected_h1"]+=1;self._reason("insufficient_closed_history");return None
        # The last four fully closed M15 bars must be precisely the H1 under test.
        quartet=m15_closed[-4:]
        if len(quartet)!=4 or quartet[0]["time"]+3600!=as_of_ts or quartet[-1]["time"]+900!=as_of_ts:
            self.counts["rejected_m15"]+=1;self._reason("m15_quartet_not_aligned_to_h1");return None
        setup=self.base.find_latest_setup(h4,h1,m15,d1,as_of_ts=as_of_ts,**kw)
        if not setup:return None
        self.counts["base_candidates"]+=1
        direction=str(setup.get("direction","")).upper()
        ok,reason=h1_structure_ok(h1_closed,direction)
        if not ok:
            self.counts["rejected_h1"]+=1;self._reason(reason);return None
        self.counts["h1_pass"]+=1
        ok,reason=m15_quality_ok(m15_closed,direction)
        if not ok:
            self.counts["rejected_m15"]+=1;self._reason(reason);return None
        self.counts["m15_pass"]+=1;self.counts["both_pass"]+=1
        return setup
    def _reason(self,r):self.counts["reasons"][r]=self.counts["reasons"].get(r,0)+1
def trade_metrics(trades):
    out={}
    for d in ("LONG","SHORT"):
        xs=[x for x in trades if x["direction"]==d]
        sm=runner.summarize(xs)
        out[d]={"count":len(xs),"summary":sm,
                "mean_MFE_R":round(sum(float(x.get("max_R",0)) for x in xs)/len(xs),4) if xs else None,
                "mean_MAE_R":round(sum(float(x.get("min_R",0)) for x in xs)/len(xs),4) if xs else None}
    return out
def run():
    ap=argparse.ArgumentParser();ap.add_argument("--data",required=True);ap.add_argument("--out",required=True);args=ap.parse_args()
    folder=args.data
    data={"BTC_USDT":{}}
    for tf in ("Min1","Min15","Min60","Hour4","Day1"):
        data["BTC_USDT"][tf]=read_csv(os.path.join(folder,f"BTC_USDT_{tf}.csv"))
    runner.SYMBOLS=("BTC_USDT",);runner.START=ts(START);runner.END=ts(END);runner.PERIOD_SECONDS=runner.END-runner.START
    for tf,step in (("Min1",60),("Min15",900),("Min60",3600),("Hour4",14400),("Day1",86400)):
        rows=data["BTC_USDT"][tf]
        if not rows:raise RuntimeError(f"empty {tf}")
        if tf=="Min1":
            want=list(range(runner.START,runner.END,60));got=[x["time"] for x in rows if runner.START<=x["time"]<runner.END]
            if got!=want:raise RuntimeError(f"M1 incomplete: expected {len(want)}, got {len(got)}")
    base_strategy=strategy
    runner.strategy=base_strategy
    baseline=runner.process_symbol("BTC_USDT",data["BTC_USDT"],"EXP_BASELINE",.005,.005)
    gate=Gate(base_strategy);runner.strategy=gate
    filtered=runner.process_symbol("BTC_USDT",data["BTC_USDT"],"EXP_H1_STRUCTURE_M15",.005,.005)
    bt=baseline["closed_trades"];ft=filtered["closed_trades"]
    ident=lambda x:(x["entry_time_utc"],x["direction"],x["setup_model"])
    bk={ident(x) for x in bt};fk={ident(x) for x in ft}
    result={"status":"COMPLETED","period_start_utc":START,"period_end_utc_exclusive":END,
      "data_manifest":{tf:{"rows":len(data["BTC_USDT"][tf]),"first_utc":iso(data["BTC_USDT"][tf][0]["time"]),"last_utc":iso(data["BTC_USDT"][tf][-1]["time"])} for tf in data["BTC_USDT"]},
      "baseline_EXP":{"closed":len(bt),"open_at_end":bool(baseline.get("open_at_end")),"by_direction":trade_metrics(bt)},
      "H1_structure_plus_M15":{"closed":len(ft),"open_at_end":bool(filtered.get("open_at_end")),"by_direction":trade_metrics(ft),"filter_diagnostics":gate.counts},
      "trade_identity":{"matched":len(bk&fk),"filtered_additional":len(fk-bk),"baseline_not_taken":len(bk-fk)},
      "rules":{"h1_swing_left_right":[L,R],"m15_opposing_wick_share":WICK_SHARE,"m15_wick_to_body":WICK_BODY,"m15_extended_range_vs_prior_median":BREAKOUT_RANGE_MULT,"m15_extended_body_share":BREAKOUT_BODY_SHARE,"trailing":"unchanged: EXP runner + EXP strategy"},
      "caveats":["The H1 gate is evaluated only at completed H1 boundaries; all four M15 candles in that H1 are closed.","MFE/MAE are replay max_R/min_R excursions from the unchanged runner, not tick-level execution.","The comparison uses EXP's existing setup generator; the new filter is an additional gate, not a replacement signal generator."]}
    os.makedirs(args.out,exist_ok=True)
    with open(os.path.join(args.out,"comparison.json"),"w") as f:json.dump(result,f,indent=2)
    for name,trades in (("baseline_EXP",bt),("H1_structure_M15",ft)):
        with open(os.path.join(args.out,name+"_trades.csv"),"w",newline="") as f:
            if trades:
                w=csv.DictWriter(f,fieldnames=list(trades[0]));w.writeheader();w.writerows(trades)
    with open(os.path.join(args.out,"comparison.md"),"w") as f:
        f.write("# BTC replay — EXP vs H1 EMA9/18 structure + M15 quality\n\n")
        f.write(f"Period: {START} – {END} (end exclusive)\n\n")
        f.write("| Metric | EXP baseline | H1 + M15 |\n|---|---:|---:|\n")
        f.write(f"| Closed trades | {len(bt)} | {len(ft)} |\n")
        f.write(f"| Matched entries | — | {len(bk&fk)} |\n")
        f.write(f"| Baseline entries not taken | — | {len(bk-fk)} |\n")
        f.write(f"| New entries | — | {len(fk-bk)} |\n")
        f.write("\nSee comparison.json for LONG/SHORT metrics, MFE/MAE, filter rejection reasons and data manifest.\n")
if __name__=="__main__":run()
