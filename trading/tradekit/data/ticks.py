"""Dukascopy tick data (every bid/ask quote), one LZMA file per hour:

    https://datafeed.dukascopy.com/datafeed/{SYMBOL}/{YYYY}/{MM0}/{DD}/{HH}h_ticks.bi5

MM0 is the month counted from 00. Each record is 20 bytes, big-endian:
milliseconds from the start of the hour (uint32), ask and bid (uint32, price *
divisor), ask and bid volume (float32).

Stored one parquet per day: data/market/{INSTRUMENT}/ticks/{YYYY-MM-DD}.parquet,
UTC index, columns bid, ask, bid_vol, ask_vol. Days are large (US30 is often
100k+ ticks a day), so fetch only the days you test on.
"""
from __future__ import annotations

import lzma
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .dukascopy import BASE_URL
from .http import FetchError, fetch
from .instruments import Instrument
from .store import DATA_DIR

TICK = np.dtype([("ms", ">u4"), ("ask", ">u4"), ("bid", ">u4"), ("av", ">f4"), ("bv", ">f4")])
COLUMNS = ["bid", "ask", "bid_vol", "ask_vol"]


def hour_url(symbol: str, day: date, hour: int) -> str:
    return f"{BASE_URL}/{symbol}/{day.year:04d}/{day.month - 1:02d}/{day.day:02d}/{hour:02d}h_ticks.bi5"


def decode_ticks(blob: bytes, day: date, hour: int, divisor: int) -> pd.DataFrame:
    if not blob:
        return _empty()
    raw = lzma.decompress(blob)
    if len(raw) % TICK.itemsize:
        raise ValueError(f"{day} {hour:02d}h: payload of {len(raw)} bytes is not a multiple of {TICK.itemsize}")
    arr = np.frombuffer(raw, dtype=TICK)
    start = pd.Timestamp(day, tz="UTC") + pd.Timedelta(hours=hour)
    idx = start + pd.to_timedelta(arr["ms"].astype("int64"), unit="ms")
    return pd.DataFrame({"bid": arr["bid"] / divisor, "ask": arr["ask"] / divisor,
                         "bid_vol": arr["bv"].astype("float64"), "ask_vol": arr["av"].astype("float64")},
                        index=pd.DatetimeIndex(idx, name="time"))


def download_day(inst: Instrument, day: date, workers: int = 4, hours=range(24)) -> pd.DataFrame:
    def one(h):
        return decode_ticks(fetch(hour_url(inst.symbol, day, h)), day, h, inst.divisor)
    with ThreadPoolExecutor(workers) as pool:
        frames = [f for f in pool.map(one, hours) if not f.empty]
    return pd.concat(frames).sort_index() if frames else _empty()


def day_path(instrument: str, day: date, root: Path = DATA_DIR) -> Path:
    return root / instrument / "ticks" / f"{day:%Y-%m-%d}.parquet"


def download_range(inst: Instrument, start: date, end: date, workers: int = 4, force: bool = False,
                   root: Path = DATA_DIR) -> list[date]:
    """Store [start, end] day by day; return the days that failed (rerun to fill them)."""
    failed = []
    d = start
    while d <= end:
        path = day_path(inst.name, d, root)
        if d.weekday() != 5 and (force or not path.exists()):
            try:
                df = download_day(inst, d, workers)
            except FetchError as exc:
                print(f"{inst.name} {d}: failed ({exc}); rerun later")
                failed.append(d)
            else:
                if df.empty:
                    print(f"{inst.name} {d}: no ticks")
                else:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    df.to_parquet(path)
                    print(f"{inst.name} {d}: {len(df):,} ticks")
        d += timedelta(1)
    return failed


def load_ticks(instrument: str, start: str, end: str, root: Path = DATA_DIR) -> pd.DataFrame:
    """Stored ticks in [start, end) (UTC timestamps or dates)."""
    a, b = pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC")
    files = [day_path(instrument, d.date(), root) for d in pd.date_range(a.normalize(), b, freq="D")]
    frames = [pd.read_parquet(f) for f in files if f.exists()]
    if not frames:
        raise FileNotFoundError(f"No ticks for {instrument} between {start} and {end} in {root}. Run the tick download first.")
    df = pd.concat(frames).sort_index()
    return df[(df.index >= a) & (df.index < b)]


def to_candles(ticks: pd.DataFrame, rule: str = "15s") -> pd.DataFrame:
    """Bid candles of any size below a minute (e.g. 5s, 15s, 30s), with the spread at the open."""
    g = ticks.resample(rule, label="left", closed="left")
    out = g["bid"].ohlc()
    out["volume"] = g["bid"].count().astype("float64")
    out["spread"] = (g["ask"].first() - g["bid"].first()).clip(lower=0)
    return out[out["volume"] > 0]


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=COLUMNS, index=pd.DatetimeIndex([], tz="UTC", name="time"), dtype="float64")
