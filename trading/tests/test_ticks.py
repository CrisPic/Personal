import lzma
from datetime import date

import numpy as np
import pandas as pd

from tradekit.data import ticks


def blob(rows):
    arr = np.array(rows, dtype=ticks.TICK)
    return lzma.compress(arr.tobytes(), format=lzma.FORMAT_ALONE)


def test_decode_and_candles(tmp_path):
    rows = [(0, 4400200, 4400000, 1.0, 2.0), (1500, 4400500, 4400300, 1.0, 1.0), (16000, 4399900, 4399700, 1.0, 1.0)]
    df = ticks.decode_ticks(blob(rows), date(2026, 11, 2), 9, 100)
    assert list(df.columns) == ticks.COLUMNS
    assert df.index[0] == pd.Timestamp("2026-11-02 09:00:00", tz="UTC")
    assert df.index[1] == pd.Timestamp("2026-11-02 09:00:01.5", tz="UTC")
    assert df.bid.iloc[0] == 44000.0 and df.ask.iloc[0] == 44002.0
    c = ticks.to_candles(df, "15s")
    assert len(c) == 2
    assert c.iloc[0][["open", "high", "low", "close"]].tolist() == [44000.0, 44003.0, 44000.0, 44003.0]
    assert c.spread.iloc[0] == 2.0
    p = ticks.day_path("US30", date(2026, 11, 2), tmp_path)
    p.parent.mkdir(parents=True)
    df.to_parquet(p)
    got = ticks.load_ticks("US30", "2026-11-02 09:00:01", "2026-11-03", tmp_path)
    assert len(got) == 2


def test_empty():
    assert ticks.decode_ticks(b"", date(2026, 11, 2), 0, 100).empty
