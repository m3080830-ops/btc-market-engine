import json, time, urllib.request, urllib.parse, importlib.util
from datetime import datetime, timezone

spec = importlib.util.spec_from_file_location("strategy", "strategy.py")
s = importlib.util.module_from_spec(spec); spec.loader.exec_module(s)

STEP={"Min15":900,"Min60":3600,"Hour4":14400,"Day1":86400}
BASE="https://contract.mexc.com/api/v1/contract/kline/"

def ts(dt): return int(datetime.strptime(dt,"%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp())
def fetch(symbol, interval, start, end):
    q=urllib.parse.urlencode({"interval":interval,"start":start,"end":end})
    req=urllib.request.Request(BASE+symbol+"?"+q,headers={"User-Agent":"BTC-Market-Engine-ReadOnly-Replay/1.0"})
    last=None
    for attempt in range(7):
        try:
            with urllib.request.urlopen(req,timeout=45) as response:
                payload=json.loads(response.read())
            break
        except Exception as exc:
            last=exc
            if attempt == 6: raise
            time.sleep(min(2 ** attempt, 30))
    else:
        raise RuntimeError(f"MEXC request failed: {last}")
    d=payload.get("data",{})
    if not isinstance(d,dict) or not all(k in d for k in ("time","open","high","low","close")):
        raise RuntimeError(f"Bad MEXC response {symbol} {interval}: {str(payload)[:300]}")
    rows=[]
    for i,t in enumerate(d["time"]):
        rows.append({"time":int(t),"open":float(d["open"][i]),"high":float(d["high"][i]),"low":float(d["low"][i]),"close":float(d["close"][i]),"vol":float(d.get("vol",[0]*len(d["time"]))[i])})
    return sorted({x["time"]:x for x in rows}.values(),key=lambda x:x["time"])

def report(symbol, when, timeframe):
    target=ts(when); decision=target+STEP[timeframe]
    d1=fetch(symbol,"Day1",target-75*86400,decision)
    h4=fetch(symbol,"Hour4",target-24*86400,decision)
    h1=fetch(symbol,"Min60",target-6*86400,decision)
    m15=fetch(symbol,"Min15",target-3*86400,decision)
    d1c=s._closed_at(d1,86400,decision); h4c=s._closed_at(h4,14400,decision)
    h1c=s._closed_at(h1,3600,decision); m15c=s._closed_at(m15,900,decision)
    print("\\n"+"="*88)
    print(f"CASE {symbol} {timeframe} {when} UTC | decision={datetime.fromtimestamp(decision,timezone.utc).isoformat()}")
    candle_rows={"Min15":m15,"Min60":h1}
    candle=next((x for x in candle_rows[timeframe] if x["time"]==target),None)
    print("TARGET CANDLE:", {k:candle[k] for k in ("time","open","high","low","close")} if candle else "MISSING")
    print(f"Closed history D1={len(d1c)} H4={len(h4c)} H1={len(h1c)} M15={len(m15c)}")
    if len(m15c)<120:
        print("RESULT: insufficient M15 lookback"); return
    h4ctx=s._h4_context(h4c,rows_are_closed=True)
    direction=h4ctx.get("bias")
    print("H4 bias:",h4ctx)
    if not direction:
        print("H1 reaction: NOT EVALUATED (H4 neutral); M15 trigger: BLOCKED at H4 context"); return
    # Evaluate the exact target H1 candle independently, only after its close.
    if timeframe=="Min60":
        h1_idx=next((i for i,x in enumerate(h1c) if x["time"]==target),None)
        print("Target H1 included in closed H1:",h1_idx is not None)
        if h1_idx is not None:
            prefix=h1c[:h1_idx+1]
            rx=s._h1_reaction(prefix,direction)
            print("TARGET H1 REACTION:",rx)
            print("TARGET H1 VETO:",s._h1_counter_reaction_veto(prefix,direction))
            if rx:
                lv=rx["level"]; tol=s._atr(prefix,14)[-1]*s.H1_REACTION_ATR_TOLERANCE
                print(f"H1 zone touch: candle_range=[{candle['low']:.8f},{candle['high']:.8f}] level={lv:.8f} tolerance={tol:.8f}; close_side_ok={candle['close']>lv if direction=='LONG' else candle['close']<lv}")
        else:
            print("TARGET H1 REACTION: not closed/available at decision")
    # Use exact live strategy chain as-of target decision.
    trend=s._trend_signal(h4c,h1c,m15c,d1c,rows_are_closed=True)
    print("STRATEGY _trend_signal:",trend)
    if trend is None:
        print("TREND ENTRY: NO")
        # Show primary H1 veto and setup resolution separately.
        veto=s._h1_counter_reaction_veto(h1c,direction)
        setup=s._find_h1_setup_before(h1c,m15c[-1]["time"],direction,rows_are_closed=True)
        print("H1 counter-reaction veto:",veto)
        print("Selected closed H1 reaction:",setup)
        if setup:
            if setup.get("level_type")=="EMA9_18": al,ah=min(setup["ema9"],setup["ema18"]),max(setup["ema9"],setup["ema18"])
            elif setup.get("level_type")=="EMA50": al=ah=setup["ema50"]
            else: al=ah=setup.get("level")
            h1close=setup["signal_time"]+3600
            win=[c for c in m15c if h1close<=c["time"]+900<=h1close+4*900]
            print(f"H1 anchor zone [{al:.8f},{ah:.8f}] from {datetime.fromtimestamp(setup['signal_time'],timezone.utc).isoformat()}; M15 window size={len(win)}")
            e9,e18,_,_,av=s._ema_state(m15c)
            for c in win:
                i=next(i for i,x in enumerate(m15c) if x["time"]==c["time"])
                tol=max(av[i]*.60,s._range(c)*.25)
                zone=c["low"]<=ah+tol and c["high"]>=al-tol
                ema=s._m15_fast_ema_confirms(c,direction,e9[i],e18[i])
                cons=s._m15_trend_consolidation_block(m15c,i,direction)
                state=s._m15_consolidation_state(m15c,i-1)
                pa=s.price_action(c,m15c[:i],direction)
                opp=s.price_action(c,m15c[:i],"SHORT" if direction=="LONG" else "LONG")
                ext=abs(c["close"]-e18[i]); structure=s._m15_trend_structure_opposes(m15c[:i+1],direction)
                d1v=s._d1_ema50_conflict(d1c,direction,c["close"],c["time"]+900,rows_are_closed=True)
                print("M15 CANDIDATE",datetime.fromtimestamp(c["time"],timezone.utc).strftime("%H:%M"),
                      f"O/H/L/C={c['open']:.8f}/{c['high']:.8f}/{c['low']:.8f}/{c['close']:.8f}",
                      f"zone={zone} tol={tol:.8f}",f"EMA9={e9[i]:.8f} EMA18={e18[i]:.8f} EMA_confirm={ema}",
                      f"compression_strict={state['strict']} consolidation_block={cons}",
                      f"PA={pa['signals']} opposite_PA={opp['signals']}",
                      f"structure_veto={structure}",f"D1_EMA50_veto={d1v}",
                      f"distance_from_EMA18={ext:.8f} ({ext/av[i]:.3f} ATR)")
        else:
            print("M15 chain not reached: H1 reaction missing/invalidated or H1 veto.")
        return
    print("M15 trigger generated:",trend)
    structure_veto=not s._variant_c_allows(trend,m15c)
    d1_veto=s._d1_ema50_conflict(d1c,direction,trend["price"],trend["signal_time"],rows_are_closed=True)
    print("M15 structure veto:",structure_veto,"D1 EMA50 veto:",d1_veto)
    print("RESULT:", "ENTRY" if not structure_veto and not d1_veto else "BLOCKED AFTER TRIGGER")

for sym,when,tf in [
 ("BTC_USDT","2026-11-25 00:00","Min60"),
 ("BTC_USDT","2026-11-25 00:30","Min15"),
 ("BTC_USDT","2026-12-03 05:00","Min60"),
 ("ETH_USDT","2026-12-03 05:30","Min15"),
]:
    try: report(sym,when,tf)
    except Exception as e: print(f"ERROR {sym} {when} {tf}: {type(e).__name__}: {e}")

# Detailed replay diagnostics include per-candidate filter decisions.
