from __future__ import annotations
import argparse
from pathlib import Path
import pandas as pd

COLUMNS = ["timestamp_utc", "open", "high", "low", "close", "volume"]

def normalize_ohlcv(frame: pd.DataFrame) -> pd.DataFrame:
    """Normalize yfinance or vendor OHLCV data to the simulator's CSV contract."""
    df = frame.copy()
    required = ["open", "high", "low", "close", "volume"]
    if isinstance(df.columns, pd.MultiIndex):
        # yfinance may return either (field, ticker) or (ticker, field).
        flattened = {}
        for column in df.columns:
            parts = [str(part).strip().lower() for part in column]
            field = next((part for part in parts if part in required), None)
            if field is not None:
                flattened[field] = df[column]
        df = pd.DataFrame(flattened, index=df.index)
    else:
        df.columns = [str(c).strip().lower() for c in df.columns]
    missing = [c for c in required if c not in df.columns]
    if missing:
        raise ValueError(f"Missing OHLCV columns: {missing}")
    idx = pd.to_datetime(df.index, utc=True)
    out = df[required].copy()
    out.insert(0, "timestamp_utc", idx)
    for col in required:
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out = out.dropna(subset=required).sort_values("timestamp_utc")
    out = out.drop_duplicates("timestamp_utc", keep="last")
    return out[COLUMNS].reset_index(drop=True)

def load_csv(path: str | Path) -> pd.DataFrame:
    """Load any vendor CSV implementing timestamp_utc + OHLCV; no vendor logic downstream."""
    df = pd.read_csv(path)
    missing = set(COLUMNS) - set(df.columns)
    if missing:
        raise ValueError(f"CSV missing columns: {sorted(missing)}")
    df["timestamp_utc"] = pd.to_datetime(df["timestamp_utc"], utc=True, errors="raise")
    for col in COLUMNS[1:]:
        df[col] = pd.to_numeric(df[col], errors="raise")
    return df[COLUMNS].dropna().sort_values("timestamp_utc").drop_duplicates("timestamp_utc").reset_index(drop=True)

def download_last_7_days(symbol: str = "NQ=F", output: str | Path = "research/futures_hedge/data/nq_1m_7d.csv") -> pd.DataFrame:
    try:
        import yfinance as yf
    except ImportError as exc:
        raise RuntimeError("Install requirements: yfinance") from exc
    raw = yf.download(symbol, period="7d", interval="1m", auto_adjust=False, progress=False, prepost=True)
    if raw.empty:
        raise RuntimeError(f"yfinance returned no 1m data for {symbol}")
    df = normalize_ohlcv(raw)
    if df.empty:
        raise RuntimeError("No valid OHLCV rows after normalization")
    target = Path(output)
    target.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(target, index=False, date_format="%Y-%m-%dT%H:%M:%SZ")
    return df

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbol", default="NQ=F")
    parser.add_argument("--output", default="research/futures_hedge/data/nq_1m_7d.csv")
    args = parser.parse_args()
    data = download_last_7_days(args.symbol, args.output)
    print(f"Saved {len(data)} bars to {args.output}; {data.timestamp_utc.min()} .. {data.timestamp_utc.max()}")
