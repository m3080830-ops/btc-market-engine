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

def diagnostic(symbol, m15_open, direction_hint=None):
    target=ts(m15_open); decision=target+900
    # History sizes cover the strategy's minimum lookbacks: D1 EMA50, H4 120, H1 60, M15 120.
    d1=fetch(symbol,"Day1",target-75*86400,decision)
    h4=fetch(symbol,"Hour4",target-24*86400,decision)
    h1=fetch(symbol,"Min60",target-6*86400,decision)
    m15=fetch(symbol,"Min15",target-3*86400,decision)
    d1c=s._closed_at(d1,86400,decision); h4c=s._closed_at(h4,14400,decision)
    h1c=s._closed_at(h1,3600,decision); m15c=s._closed_at(m15,900,decision)
    print("\n"+"="*78)
    print(f"{symbol} M15 {m15_open} UTC; decision={datetime.fromtimestamp(decision,timezone.utc).isoformat()}")
    h1_mark = target - (target % 3600)
    requested_h1 = next((x for x in h1 if x["time"] == h1_mark), None)
    if requested_h1:
        print("Requested H1 candle (not necessarily closed at M15 decision):",
              {k: requested_h1[k] for k in ("time","open","high","low","close")})
        print("Requested H1 candle closed by M15 decision:", requested_h1["time"] + 3600 <= decision)
    else:
        print("Requested H1 candle: unavailable in returned MEXC history")
    print(f"closed counts D1={len(d1c)} H4={len(h4c)} H1={len(h1c)} M15={len(m15c)}")
    if len(m15c)<120: print("BLOCK: insufficient M15 history"); return
    h4ctx=s._h4_context(h4c,rows_are_closed=True)
    print("H4 context:",h4ctx)
    if not h4ctx.get("bias"): print("BLOCK: H4 neutral/no directional bias"); return
    direction=h4ctx["bias"]
    veto=s._h1_counter_reaction_veto(h1c,direction)
    print("H1 counter-reaction veto:",veto)
    if veto: print("BLOCK: H1 veto"); return
    h1setup=s._find_h1_setup_before(h1c,m15c[-1]["time"],direction,rows_are_closed=True)
    print("H1 reaction/setup:",h1setup)
    if not h1setup: print("BLOCK: H1 reaction missing/invalidated (closed H1 only)"); return
    if h1setup.get("level_type")=="EMA9_18":
        al,ah=min(h1setup["ema9"],h1setup["ema18"]),max(h1setup["ema9"],h1setup["ema18"])
    elif h1setup.get("level_type")=="EMA50": al=ah=h1setup["ema50"]
    else:
        lv=h1setup.get("level")
        if lv is None: print("BLOCK: H1 anchor missing"); return
        al=ah=lv
    print(f"H1 anchor zone: {al:.8f} .. {ah:.8f}; H1 candle={datetime.fromtimestamp(h1setup['signal_time'],timezone.utc).isoformat()}")
    trigger=s._m15_trigger(m15c,direction,h1setup["signal_time"],anchor_low=al,anchor_high=ah,max_bars=4)
    if not trigger:
        h1close=h1setup["signal_time"]+3600
        win=[c for c in m15c if h1close<=c["time"]+900<=h1close+4*900]
        print("M15 trigger: NONE; eligible window:",[(datetime.fromtimestamp(c["time"],timezone.utc).strftime("%H:%M"),c["close"]) for c in win])
        # Diagnose latest eligible closed candle stage by stage.
        if not win: print("BLOCK: no M15 candle in H1 trigger window"); return
        c=win[-1]; i=next(i for i,x in enumerate(m15c) if x["time"]==c["time"])
        e9,e18,_,_,av=s._ema_state(m15c); atr=av[i]
        tol=max(atr*.60,s._range(c)*.25)
        zone=(c["low"]<=ah+tol and c["high"]>=al-tol)
        ema=s._m15_fast_ema_confirms(c,direction,e9[i],e18[i])
        cons=s._m15_trend_consolidation_block(m15c,i,direction)
        opp=s.price_action(c,m15c[:i],"SHORT" if direction=="LONG" else "LONG")
        print(f"latest M15 {datetime.fromtimestamp(c['time'],timezone.utc).isoformat()} zone={zone} zone_tol={tol:.8f} EMA9={e9[i]:.8f} EMA18={e18[i]:.8f} EMA_confirm={ema} consolidation_block={cons} opposite_PA={opp}")
        state0=s._m15_consolidation_state(m15c,i-1); state1=s._m15_consolidation_state(m15c,i)
        print("compression prior/current:",state0,state1)
        if not zone: print("LIKELY BLOCK: H1 zone intersection")
        elif not ema: print("LIKELY BLOCK: EMA9/18 close confirmation")
        elif cons: print("LIKELY BLOCK: M15 compression/breakout confirmation")
        elif opp["ok"] and opp["signals"]: print("LIKELY BLOCK: opposite M15 PA veto")
        else: print("BLOCK: inspect trigger window/candidate ordering")
        return
    print("M15 trigger:",trigger)
    if s._d1_ema50_conflict(d1c,direction,trigger["price"],trigger["signal_time"],rows_are_closed=True):
        print("BLOCK: D1 EMA50 conflict"); return
    if not s._variant_c_allows(trigger,m15c):
        print("BLOCK: opposing M15 structure (Variant C)"); return
    print("RESULT: ENTRY SIGNAL GENERATED")
    print("H1 reaction time:",datetime.fromtimestamp(h1setup["signal_time"],timezone.utc).isoformat())
    print("M15 signal time:",datetime.fromtimestamp(trigger["signal_time"],timezone.utc).isoformat())

for sym,when in [
 ("BTC_USDT","2026-11-25 00:30"), # M15 point from chart
 ("BTC_USDT","2026-11-25 00:45"), # evaluate H1 00:00 after it has closed
 ("BTC_USDT","2026-12-03 05:45"), # evaluate H1 05:00 after it has closed
 ("ETH_USDT","2026-12-03 05:30"), # M15 point from chart
]:
    try: diagnostic(sym,when)
    except Exception as e: print(f"ERROR {sym} {when}: {type(e).__name__}: {e}")
