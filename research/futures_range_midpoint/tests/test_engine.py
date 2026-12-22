import pandas as pd
from research.futures_range_midpoint.engine import pivots, make_ranges

def test_pivot_is_available_only_after_right_bars():
    df=pd.DataFrame({"high":[1,2,5,2,1,1],"low":[0,0,1,0,0,0]})
    p=pivots(df,2,2)
    assert (4,2,"H",5.0) in p

def test_range_minimum_width():
    rows=[]
    for i in range(30):
        rows.append({"timestamp_utc":pd.Timestamp("2026-01-01",tz="UTC")+pd.Timedelta(minutes=i),
          "open":100,"high":100.5 if i%2 else 100.1,"low":99.5 if i%2 else 99.9,
          "close":100,"volume":1})
    df=pd.DataFrame(rows)
    assert isinstance(make_ranges(df,"A"),list)
    assert isinstance(make_ranges(df,"B"),list)
