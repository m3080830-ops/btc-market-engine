from __future__ import annotations
import json
from pathlib import Path
from zoneinfo import ZoneInfo
import pandas as pd

MIN_RANGE_PCT = 0.003
SL_BUFFER_PCT = 0.0005
POINT_VALUE = 2.0
TICK_SIZE = 0.25
COMMISSION_SIDE = 0.62
SLIPPAGE_TICKS_SIDE = 1.0

def pivots(df, left, right):
    out = []
    for c in range(left, len(df)-right):
        w = df.iloc[c-left:c+right+1]
        if df.low.iloc[c] == w.low.min() and (w.low == w.low.min()).sum() == 1:
            out.append((c+right, c, "L", float(df.low.iloc[c])))
        if df.high.iloc[c] == w.high.max() and (w.high == w.high.max()).sum() == 1:
            out.append((c+right, c, "H", float(df.high.iloc[c])))
    return sorted(out)

def make_ranges(m1, mode):
    # Range A: consecutive, confirmed opposite pivots define the complete impulse.
    ps = pivots(m1, 3, 3)
    result = []
    if mode == "A":
        for a,b in zip(ps, ps[1:]):
            if a[2] == b[2]: continue
            lo, hi = sorted((a[3], b[3]))
            if hi-lo >= ((a[3]+b[3])/2)*MIN_RANGE_PCT:
                result.append((b[0], lo, hi, f"impulse pivots {a[1]}->{b[1]}"))
    else:
        # Range B: after a confirmed impulse (two alternating pivots), wait for
        # eight fully closed M5 bars; their high/low form the consolidation box.
        m5 = m1.set_index("timestamp_utc").resample("5min", label="right", closed="right").agg(
            open=("open","first"), high=("high","max"), low=("low","min"),
            close=("close","last"), volume=("volume","sum")).dropna().reset_index()
        p5 = pivots(m5, 2, 2)
        for a,b in zip(p5, p5[1:]):
            if a[2] == b[2]: continue
            end_avail = b[0]
            start = end_avail
            stop = start + 8
            if stop >= len(m5): continue
            box = m5.iloc[start:stop]
            lo, hi = float(box.low.min()), float(box.high.max())
            mid = (lo+hi)/2
            if hi-lo < mid*MIN_RANGE_PCT: continue
            # Map completed consolidation end back to first M1 bar after it.
            ts = m5.timestamp_utc.iloc[stop-1]
            ix = int(m1.timestamp_utc.searchsorted(ts, side="right"))
            result.append((ix, lo, hi, f"8 closed M5 consolidation bars after impulse ending M5 pivot {b[1]}"))
    return sorted(result, key=lambda x:x[0])

def trail_pivots(m1, left, right):
    # Availability index is pivot center + right; values never appear earlier.
    return pivots(m1, left, right)

def run_one(m1, ranges, trail_tf):
    if trail_tf == "M1":
        tp = trail_pivots(m1,3,3)
        avail = [(x[0],x[2],x[3]) for x in tp]
    else:
        m5 = m1.set_index("timestamp_utc").resample("5min", label="right", closed="right").agg(
            open=("open","first"), high=("high","max"), low=("low","min"),
            close=("close","last"), volume=("volume","sum")).dropna().reset_index()
        p5 = trail_pivots(m5,2,2)
        avail=[]
        for ai,ci,side,price in p5:
            ts=m5.timestamp_utc.iloc[ai]
            mi=int(m1.timestamp_utc.searchsorted(ts,side="left"))
            if mi < len(m1): avail.append((mi,side,price))
    trades=[]; next_free=0; dead_hour_rejections=0
    for start,lo,hi,why in ranges:
        if start < next_free or start >= len(m1): continue
        mid=(lo+hi)/2
        # First M1 bar from availability onward whose range touches midpoint.
        ent=None
        blocked_dead_hours=0
        warsaw=ZoneInfo("Europe/Warsaw")
        for i in range(start,len(m1)):
            bar=m1.iloc[i]
            if bar.low <= mid <= bar.high:
                local_time=m1.timestamp_utc.iloc[i].tz_convert(warsaw)
                minute_of_day=local_time.hour*60+local_time.minute
                if 0 <= minute_of_day < 450:
                    blocked_dead_hours += 1
                    break
                ent=i
                break
        if ent is None:
            if blocked_dead_hours:
                dead_hour_rejections += 1
            continue
        entry=mid
        buffer=entry*SL_BUFFER_PCT
        sl_long=lo-buffer; sl_short=hi+buffer
        r=entry-sl_long
        if r <= 0: continue
        legs={
          "LONG":{"side":"LONG","sl":sl_long,"active":True,"be":False,"trail":False,"exit":None,"reason":None},
          "SHORT":{"side":"SHORT","sl":sl_short,"active":True,"be":False,"trail":False,"exit":None,"reason":None}}
        piv_by_i={}
        for ai,side,price in avail:
            if ai not in piv_by_i: piv_by_i[ai]=[]
            piv_by_i[ai].append((side,price))
        end=ent
        for j in range(ent,len(m1)):
            bar=m1.iloc[j]; end=j
            # conservative ordering: if stop and +1R/BE are both possible in one
            # OHLC bar, existing stop is evaluated first; new stop activates next bar.
            for name,L in legs.items():
                if not L["active"]: continue
                hit=(bar.low <= L["sl"]) if name=="LONG" else (bar.high >= L["sl"])
                if hit:
                    L["active"]=False; L["exit"]=L["sl"]; L["reason"]="SL/BE/TRAIL"
            if not any(x["active"] for x in legs.values()): break
            for name,L in legs.items():
                if not L["active"]: continue
                favorable=(bar.high >= entry+r) if name=="LONG" else (bar.low <= entry-r)
                if favorable and not L["be"]:
                    L["sl"]=entry; L["be"]=True
            # Stops updated at the close become effective on the next bar.
            if j+1 < len(m1):
                for side,price in piv_by_i.get(j,[]):
                    L=legs["LONG" if side=="L" else "SHORT"]
                    if not L["active"] or not L["be"]: continue
                    if side=="L" and L["side"]=="LONG" and price>L["sl"] and price<float(bar.close):
                        L["sl"]=price; L["trail"]=True
                    if side=="H" and L["side"]=="SHORT" and price<L["sl"] and price>float(bar.close):
                        L["sl"]=price; L["trail"]=True
        for L in legs.values():
            if L["active"]:
                L["exit"]=float(m1.close.iloc[end]); L["reason"]="END_OF_DATA"; L["active"]=False
        net=0.0
        for L in legs.values():
            pts=(L["exit"]-entry) if L["side"]=="LONG" else (entry-L["exit"])
            # two fills per leg (entry + exit), one MNQ contract
            L["gross_dollars"]=pts*POINT_VALUE
            L["net_dollars"]=L["gross_dollars"]-4*COMMISSION_SIDE/2-2*SLIPPAGE_TICKS_SIDE*TICK_SIZE*POINT_VALUE
            net+=L["net_dollars"]
        cost=4*COMMISSION_SIDE+4*SLIPPAGE_TICKS_SIDE*TICK_SIZE*POINT_VALUE
        net-=0 # costs already deducted per leg
        trades.append({"variant":trail_tf,"range_type":why,"entry_time":str(m1.timestamp_utc.iloc[ent]),
          "entry":entry,"range_low":lo,"range_high":hi,"midpoint":mid,"initial_R_points":r,
          "exit_time":str(m1.timestamp_utc.iloc[end]),"net_dollars":net,"net_R":net/(r*POINT_VALUE),
          "legs":legs,"bars_held":end-ent})
        next_free=end+1
    eq=peak=dd=0.0
    for t in trades:
        eq+=t["net_dollars"]; peak=max(peak,eq); dd=max(dd,peak-eq)
    return {"trades":len(trades),"dead_hour_rejections":dead_hour_rejections,
      "net_dollars":sum(t["net_dollars"] for t in trades),
      "net_R":sum(t["net_R"] for t in trades),"max_drawdown_dollars":dd,"details":trades}

def main():
    path=Path("research/futures_range_midpoint/data/nq_1m_7d.csv")
    df=pd.read_csv(path); df["timestamp_utc"]=pd.to_datetime(df.timestamp_utc,utc=True)
    df=df.sort_values("timestamp_utc").drop_duplicates("timestamp_utc").reset_index(drop=True)
    report={"model":"range midpoint L+S hedge; no EMA inputs","bars":len(df),
      "from_utc":str(df.timestamp_utc.min()),"to_utc":str(df.timestamp_utc.max()),
      "assumptions":{"min_range_pct":MIN_RANGE_PCT,"sl_buffer_pct":SL_BUFFER_PCT,
       "dead_hours":"00:00-07:30 Europe/Warsaw; midpoint touches in this window are rejected; no deferred entry",
       "range_A":"consecutive alternating confirmed M1 pivots, 3 left + 3 right",
       "range_B":"8 fully closed M5 bars after confirmed alternating M5 impulse pivots (2+2)",
       "entry":"midpoint touch, filled at midpoint; M1 OHLC ambiguity resolved against the position",
       "trailing":"M1 swings 3+3 vs M5 swings 2+2; only after leg reaches +1R and BE is set",
       "costs":"MNQ $2/point, $0.62 per side, 1 tick slippage per side",
       "note":"NQ=F price feed; MNQ P&L approximation, not exchange fills"},
      "results":{}}
    for mode in ("A","B"):
        ranges=make_ranges(df,mode)
        report["results"][mode]={}
        for tf in ("M1","M5"):
            report["results"][mode][tf]=run_one(df,ranges,tf)
    out=Path("research/futures_range_midpoint/report.json"); out.parent.mkdir(parents=True,exist_ok=True)
    out.write_text(json.dumps(report,indent=2,default=str))
    print(json.dumps({k:{tf:{x:v[x] for x in ("trades","net_dollars","net_R","max_drawdown_dollars")} for tf,v in z.items()} for k,z in report["results"].items()},indent=2))
if __name__=="__main__": main()
