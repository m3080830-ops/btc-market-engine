from __future__ import annotations
import json
from pathlib import Path
import pandas as pd

POINT_VALUE=2.0; TICK_SIZE=0.25; COMMISSION_PER_SIDE=0.62; SLIPPAGE_TICKS=1.0; MIN_RANGE_PCT=0.003

def confirmed_pivots(df,left=3,right=3):
    out={}
    for c in range(left,len(df)-right):
        w=df.iloc[c-left:c+right+1]
        if float(df.low.iloc[c])==float(w.low.min()) and (w.low==w.low.min()).sum()==1: out.setdefault(c+right,[]).append(('L',float(df.low.iloc[c])))
        if float(df.high.iloc[c])==float(w.high.max()) and (w.high==w.high.max()).sum()==1: out.setdefault(c+right,[]).append(('H',float(df.high.iloc[c])))
    return out

def valid_range(w):
    lo,hi=float(w.low.min()),float(w.high.max()); mid=(lo+hi)/2; closes=w.close.astype(float)
    if mid<=0 or hi-lo<mid*MIN_RANGE_PCT: return None
    if min(int((closes>=mid).sum()),int((closes<=mid).sum()))<max(3,int(len(w)*0.10)): return None
    if abs(float(closes.iloc[-1])-float(closes.iloc[0]))/(hi-lo)>0.65: return None
    return lo,hi

def run_variant(df,lookback,adaptive=False):
    piv=confirmed_pivots(df,3,3); trades=[]; rejected={'invalid_range':0,'overlap':0}; i=240 if adaptive else lookback; active_until=-1
    while i<len(df)-1:
        chosen=None
        for lb in ([240,120,60] if adaptive else [lookback]):
            if i>=lb:
                bounds=valid_range(df.iloc[i-lb:i])
                if bounds is not None: chosen=(lb,bounds); break
        if chosen is None: rejected['invalid_range']+=1; i+=1; continue
        lb,(lo,hi)=chosen; prev=float(df.close.iloc[i-1]); close=float(df.close.iloc[i])
        side='LONG' if prev<=hi and close>hi else ('SHORT' if prev>=lo and close<lo else None)
        if side is None: i+=1; continue
        if i<=active_until: rejected['overlap']+=1; i+=1; continue
        ei=i+1; entry=float(df.open.iloc[ei]); mid=(lo+hi)/2
        if (side=='LONG' and mid>=entry) or (side=='SHORT' and mid<=entry): i+=1; continue
        stop=mid; initial_risk=abs(entry-stop); exit_i=None; exit_price=None; reason=None
        for j in range(ei,len(df)):
            bar=df.iloc[j]
            hit=float(bar.low)<=stop if side=='LONG' else float(bar.high)>=stop
            if hit: exit_i=j; exit_price=stop; reason='INITIAL_OR_TRAILING_STOP'; break
            for ps,price in piv.get(j,[]):
                if side=='LONG' and ps=='L' and price>stop and price<float(bar.close): stop=price
                elif side=='SHORT' and ps=='H' and price<stop and price>float(bar.close): stop=price
        if exit_i is None: exit_i=len(df)-1; exit_price=float(df.close.iloc[exit_i]); reason='END_OF_DATA'
        pts=exit_price-entry if side=='LONG' else entry-exit_price; gross=pts*POINT_VALUE
        costs=2*COMMISSION_PER_SIDE+2*SLIPPAGE_TICKS* TICK_SIZE*POINT_VALUE; net=gross-costs
        trades.append({'range_variant':f'R{lb}','side':side,'signal_time_utc':str(df.timestamp_utc.iloc[i]),'entry_time_utc':str(df.timestamp_utc.iloc[ei]),'exit_time_utc':str(df.timestamp_utc.iloc[exit_i]),'range_low':lo,'range_high':hi,'midpoint_initial_sl':mid,'entry':entry,'exit':exit_price,'initial_risk_points':initial_risk,'final_stop':stop,'exit_reason':reason,'bars_held':exit_i-ei,'gross_usd':gross,'costs_usd':costs,'net_usd':net,'net_R':net/(initial_risk*POINT_VALUE)})
        active_until=exit_i; i=exit_i+1
    equity=peak=dd=0.0
    for t in trades: equity+=t['net_usd']; peak=max(peak,equity); dd=max(dd,peak-equity)
    wins=sum(t['net_usd']>0 for t in trades)
    return {'trades':len(trades),'longs':sum(t['side']=='LONG' for t in trades),'shorts':sum(t['side']=='SHORT' for t in trades),'wins':wins,'losses':len(trades)-wins,'win_rate_pct':round(100*wins/len(trades),2) if trades else 0,'net_usd':round(sum(t['net_usd'] for t in trades),2),'net_R':round(sum(t['net_R'] for t in trades),3),'max_drawdown_usd':round(dd,2),'rejected':rejected,'details':trades}

def main():
    p=Path('research/futures_range_breakout/data/nq_1m_7d.csv'); df=pd.read_csv(p); df['timestamp_utc']=pd.to_datetime(df.timestamp_utc,utc=True); df=df.sort_values('timestamp_utc').drop_duplicates('timestamp_utc').reset_index(drop=True)
    required={'timestamp_utc','open','high','low','close','volume'}
    if not required.issubset(df.columns): raise ValueError(f'Missing columns: {sorted(required-set(df.columns))}')
    report={'strategy':'single-position range breakout; midpoint initial SL; 3+3 confirmed M1 swing trailing; no TP','data':{'bars':len(df),'from_utc':str(df.timestamp_utc.min()),'to_utc':str(df.timestamp_utc.max())},'rules':{'lookbacks':[60,120,240],'adaptive':'longest valid range: R240 then R120 then R60','entry':'closed M1 breakout; next M1 open','initial_stop':'range midpoint','trailing':'M1 swing low/high with 3 closed candles left and 3 right; confirmed at third right close; stop tightens only in favorable direction and applies next bar','take_profit':'none','hours':'all hours; no time filters','position_limit':'one position at a time','costs':'MNQ approximation: $2/point, $0.62 per side, one tick slippage per side','lookahead':'range excludes breakout candle; entry next open; pivots confirmed 3+3','feed_caveat':'NQ=F feed with MNQ multiplier/cost approximation, not actual MNQ fills'},'results':{}}
    for lb in (60,120,240): report['results'][f'R{lb}']=run_variant(df,lb)
    report['results']['ADAPTIVE_LONGEST_VALID']=run_variant(df,240,True)
    out=Path('research/futures_range_breakout/report.json'); out.parent.mkdir(parents=True,exist_ok=True); out.write_text(json.dumps(report,indent=2,default=str))
    for k,v in report['results'].items(): print(f"{k}: trades={v['trades']} win={v['win_rate_pct']}% net=${v['net_usd']:.2f} netR={v['net_R']} DD=${v['max_drawdown_usd']:.2f}")
if __name__=='__main__': main()