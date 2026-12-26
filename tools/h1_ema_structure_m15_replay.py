#!/usr/bin/env python3
"""Standalone H1 EMA9/18 + LH/HL + M15-quality replay. No legacy entry filters."""
from __future__ import annotations
import argparse,csv,json,os,statistics,sys
from datetime import datetime,timezone
ROOT=os.path.dirname(os.path.dirname(os.path.abspath(__file__)));sys.path.insert(0,ROOT)
import strategy
RUNNER_PATH=os.path.join(ROOT,"tools","full_week_m1_production_backtest.py")
import importlib.util
spec=importlib.util.spec_from_file_location("h1_standalone_runner",RUNNER_PATH)
runner=importlib.util.module_from_spec(spec);sys.modules[spec.name]=runner;spec.loader.exec_module(runner)
START="2026-11-15T07:45:00+00:00";END="2026-12-14T07:45:00+00:00"
PIVOT=2;WICK_SHARE=.45;WICK_BODY=1.5;EXT_RANGE=1.5;EXT_BODY=.70;TIMEOUT=12
def ts(s):return int(datetime.fromisoformat(s).timestamp())
def iso(t):return datetime.fromtimestamp(int(t),timezone.utc).isoformat()
def read_csv(p):
 with open(p,newline="") as f:return [{"time":int(float(x["time"])),**{k:float(v) for k,v in x.items() if k!="time"}} for x in csv.DictReader(f)]
def ema(v,n):
 a=2/(n+1);o=[]
 for x in v:o.append(x if not o else a*x+(1-a)*o[-1])
 return o
def atr(rows,n=14):
 out=[];tr=[]
 for i,x in enumerate(rows):
  tr.append(x["high"]-x["low"] if i==0 else max(x["high"]-x["low"],abs(x["high"]-rows[i-1]["close"]),abs(x["low"]-rows[i-1]["close"])))
  out.append(sum(tr[-n:])/min(len(tr),n))
 return out
def pivot_at(rows,i,kind):
 if i<PIVOT or i+PIVOT>=len(rows):return False
 p=rows[i][kind];nb=[x[kind] for x in rows[i-PIVOT:i]+rows[i+1:i+PIVOT+1]]
 return all(p>x for x in nb) if kind=="high" else all(p<x for x in nb)
def m15_ok(q,history,d):
 for j,c in enumerate(q):
  rng=max(c["high"]-c["low"],1e-12);body=abs(c["close"]-c["open"])
  wick=(min(c["open"],c["close"])-c["low"]) if d=="SHORT" else (c["high"]-max(c["open"],c["close"]))
  if wick>=WICK_SHARE*rng and wick>=WICK_BODY*body:return False,"opposing_wick_"+str(j+1)
  prev=history[max(0,len(history)-24+j):len(history)-4+j]
  rr=[x["high"]-x["low"] for x in prev]
  med=statistics.median(rr) if rr else 0
  if med>0 and rng>EXT_RANGE*med and body>=EXT_BODY*rng:return False,"extended_breakout_"+str(j+1)
 return True,"passed"
class Standalone:
 def __init__(self):self.diag={"h1_boundaries":0,"first_crosses":0,"reclaims":0,"confirmed_lh":0,"confirmed_hl":0,"second_crosses":0,"m15_rejects":0,"signals":0,"reasons":{}}
 def reject(self,r):self.diag["reasons"][r]=self.diag["reasons"].get(r,0)+1
 def find_latest_setup(self,h4,h1,m15,d1=None,as_of_ts=None,**kw):
  if as_of_ts is None or as_of_ts%3600:return None
  hc=[x for x in h1 if x["time"]+3600<=as_of_ts];mc=[x for x in m15 if x["time"]+900<=as_of_ts]
  if len(hc)<30 or len(mc)<24:return None
  if hc[-1]["time"]+3600!=as_of_ts:return None
  self.diag["h1_boundaries"]+=1
  c=[x["close"] for x in hc];e9,e18=ema(c,9),ema(c,18);av=atr(hc)
  # Reconstruct the finite-state sequence from closed bars only; only emit on the current H1.
  for direction in ("SHORT","LONG"):
   state="WAIT_FIRST";impulse_ext=None;first_i=None;reclaim_i=None;prior_ext=None;lh=None;hl=None
   for i in range(25,len(hc)):
    x=hc[i];zone_hi=max(e9[i],e18[i]);zone_lo=min(e9[i],e18[i]);prev_hi=max(e9[i-1],e18[i-1]);prev_lo=min(e9[i-1],e18[i-1])
    if direction=="SHORT":
     if state=="WAIT_FIRST":
      # Upward impulse: EMA9 above EMA18 and >=1 ATR net advance over preceding 3 closed H1 bars.
      if e9[i-1]>e18[i-1] and hc[i-1]["close"]-hc[max(0,i-4)]["close"]>=av[i-1] and x["close"]<zone_lo and hc[i-1]["close"]>=prev_lo:
       state="WAIT_RECLAIM";first_i=i;impulse_ext=max(z["high"] for z in hc[max(0,i-8):i+1]);self.diag["first_crosses"]+=1
     elif state=="WAIT_RECLAIM":
      if i-first_i>TIMEOUT or x["close"]>impulse_ext:state="WAIT_FIRST";continue
      if x["close"]>zone_hi:state="WAIT_LH";reclaim_i=i;self.diag["reclaims"]+=1
     elif state=="WAIT_LH":
      if i-reclaim_i>TIMEOUT or x["close"]>impulse_ext:state="WAIT_FIRST";continue
      # confirmed pivot only after right-hand candles have closed
      piv=[k for k in range(max(first_i+1,PIVOT),i-PIVOT+1) if pivot_at(hc,k,"high")]
      if len(piv)>=2 and hc[piv[-1]]["high"]<hc[piv[-2]]["high"] and piv[-1]>reclaim_i:
       lh=piv[-1];prior_ext=hc[lh]["high"];state="WAIT_SECOND";self.diag["confirmed_lh"]+=1
     elif state=="WAIT_SECOND":
      if i-lh>TIMEOUT or x["close"]>impulse_ext:state="WAIT_FIRST";continue
      if x["close"]<zone_lo and hc[i-1]["close"]>=min(e9[i-1],e18[i-1]):
       if i!=len(hc)-1:state="WAIT_FIRST";continue
       q=mc[-4:]
       if q[0]["time"]+3600!=as_of_ts or q[-1]["time"]+900!=as_of_ts:return None
       ok,reason=m15_ok(q,mc,"SHORT")
       if not ok:self.diag["m15_rejects"]+=1;self.reject(reason);return None
       self.diag["second_crosses"]+=1;self.diag["signals"]+=1
       return {"direction":"SHORT","model":"H1_EMA_LH_M15","signal_time":as_of_ts-900,"h1_signal_time":hc[-1]["time"],"price":x["close"],"level":prior_ext,"h1_level":prior_ext,"structure_extreme":prior_ext}
    else: # LONG mirror
     if state=="WAIT_FIRST":
      if e9[i-1]<e18[i-1] and hc[max(0,i-4)]["close"]-hc[i-1]["close"]>=av[i-1] and x["close"]>zone_hi and hc[i-1]["close"]<=prev_hi:
       state="WAIT_RECLAIM";first_i=i;impulse_ext=min(z["low"] for z in hc[max(0,i-8):i+1]);self.diag["first_crosses"]+=1
     elif state=="WAIT_RECLAIM":
      if i-first_i>TIMEOUT or x["close"]<impulse_ext:state="WAIT_FIRST";continue
      if x["close"]<zone_lo:state="WAIT_LH";reclaim_i=i;self.diag["reclaims"]+=1
     elif state=="WAIT_LH":
      if i-reclaim_i>TIMEOUT or x["close"]<impulse_ext:state="WAIT_FIRST";continue
      piv=[k for k in range(max(first_i+1,PIVOT),i-PIVOT+1) if pivot_at(hc,k,"low")]
      if len(piv)>=2 and hc[piv[-1]]["low"]>hc[piv[-2]]["low"] and piv[-1]>reclaim_i:
       hl=piv[-1];prior_ext=hc[hl]["low"];state="WAIT_SECOND";self.diag["confirmed_hl"]+=1
     elif state=="WAIT_SECOND":
      if i-hl>TIMEOUT or x["close"]<impulse_ext:state="WAIT_FIRST";continue
      if x["close"]>zone_hi and hc[i-1]["close"]<=max(e9[i-1],e18[i-1]):
       if i!=len(hc)-1:state="WAIT_FIRST";continue
       q=mc[-4:]
       if q[0]["time"]+3600!=as_of_ts or q[-1]["time"]+900!=as_of_ts:return None
       ok,reason=m15_ok(q,mc,"LONG")
       if not ok:self.diag["m15_rejects"]+=1;self.reject(reason);return None
       self.diag["second_crosses"]+=1;self.diag["signals"]+=1
       return {"direction":"LONG","model":"H1_EMA_HL_M15","signal_time":as_of_ts-900,"h1_signal_time":hc[-1]["time"],"price":x["close"],"level":prior_ext,"h1_level":prior_ext,"structure_extreme":prior_ext}
  return None
def sl_for(setup,entry):
 d=setup["direction"];level=float(setup["structure_extreme"]);buf=max(entry*.0005,abs(entry-level)*.05)
 return level+buf if d=="SHORT" else level-buf
def trade_metrics(trades):
 out={}
 for d in ("LONG","SHORT"):
  xs=[x for x in trades if x["direction"]==d]
  out[d]={"count":len(xs),"summary":runner.summarize(xs),"mean_MFE_R":round(sum(x["max_R"] for x in xs)/len(xs),4) if xs else None,"mean_MAE_R":round(sum(x["min_R"] for x in xs)/len(xs),4) if xs else None}
 return out
def run():
 ap=argparse.ArgumentParser();ap.add_argument("--data",required=True);ap.add_argument("--out",required=True);a=ap.parse_args()
 data={"Min1":read_csv(os.path.join(a.data,"BTC_USDT_Min1.csv")),"Min15":read_csv(os.path.join(a.data,"BTC_USDT_Min15.csv")),"Min60":read_csv(os.path.join(a.data,"BTC_USDT_Min60.csv")),"Hour4":read_csv(os.path.join(a.data,"BTC_USDT_Hour4.csv")),"Day1":read_csv(os.path.join(a.data,"BTC_USDT_Day1.csv"))}
 runner.SYMBOLS=("BTC_USDT",);runner.START=ts(START);runner.END=ts(END);runner.PERIOD_SECONDS=runner.END-runner.START
 gen=Standalone()
 # Replace only entry-generation/SL/target eligibility; retain runner's exact M1 execution, costs and trailing manager.
 strategy.find_latest_setup=gen.find_latest_setup
 strategy.choose_structural_sl=lambda h1,m15,setup,symbol=None:sl_for(setup,float(setup["price"]))
 strategy.planned_trade=lambda h1,m15,setup,entry,sl:{"target":None,"rr":1.0,"target_tf":"NONE_NOT_USED"}
 result=runner.process_symbol("BTC_USDT",data,"H1_EMA_LH_HL_M15_STANDALONE",0.0,0.0)
 trades=result["closed_trades"]
 report={"status":"COMPLETED","strategy":"standalone H1 EMA9/18 first-failed-cross -> reclaim -> confirmed LH/HL -> second cross; M15 quartet quality","period_start_utc":START,"period_end_utc_exclusive":END,"data_manifest":{k:{"rows":len(v),"first_utc":iso(v[0]["time"]),"last_utc":iso(v[-1]["time"])} for k,v in data.items()},"closed_trades":len(trades),"open_at_end":result.get("open_at_end"),"by_direction":trade_metrics(trades),"trades":trades,"signal_diagnostics":gen.diag,"execution":{"entry":"next M1 open at completed H1 boundary","initial_sl":"confirmed LH/HL +/- max(0.05% entry, 5% structure distance)","legacy_entry_filters":"NONE","legacy_structural_TP_RR_gate":"REMOVED","min_sl_percent_gate":"REMOVED","trailing":"unchanged runner: protection activation 0.5R lock -0.5R; trail activation 0.7R; confirmed M1 swing 2/2; monotonic SL","fees":"same runner estimate: taker 0.08% each side + 5 bps slippage each side; $100 risk-budget assumption"},"rules":{"pivot_left_right":[PIVOT,PIVOT],"impulse":"EMA9/EMA18 aligned and >=1 ATR net move over preceding 3 H1 bars","timeout_h1":TIMEOUT,"m15_opposing_wick_share":WICK_SHARE,"m15_wick_body_multiple":WICK_BODY,"m15_extended_range_multiple":EXT_RANGE,"m15_extended_body_share":EXT_BODY},"caveats":["M1 replay is complete only for the archived range stated in data_manifest.","Signals use only fully closed H1/M15 bars; pivot confirmation waits for two right-hand closed H1 bars.","The old setup generator, old trend/range filters, structural TP eligibility and minimum-SL percentage gate are bypassed."]}
 os.makedirs(a.out,exist_ok=True)
 with open(os.path.join(a.out,"standalone_report.json"),"w") as f:json.dump(report,f,indent=2)
 with open(os.path.join(a.out,"trades.csv"),"w",newline="") as f:
  if trades:w=csv.DictWriter(f,fieldnames=list(trades[0]));w.writeheader();w.writerows(trades)
 with open(os.path.join(a.out,"report.md"),"w") as f:
  f.write("# Standalone H1 EMA9/18 + LH/HL + M15 replay\n\n")
  f.write(f"Period: {START} – {END} (exclusive)\n\nClosed trades: **{len(trades)}**\n\n")
  f.write("| Direction | Trades | Net R | Mean MFE R | Mean MAE R |\n|---|---:|---:|---:|---:|\n")
  for d,v in report["by_direction"].items():f.write(f"| {d} | {v['count']} | {v['summary'].get('net_R',v['summary'].get('total_net_R','n/a'))} | {v['mean_MFE_R']} | {v['mean_MAE_R']} |\n")
  f.write("\nNo legacy entry filters or old setup generator used. Exact existing M1 trailing manager retained. See JSON for diagnostics and full trade log.\n")
if __name__=="__main__":run()
