"""Pack backtest trades and the candles around them into the review app.

    python -m tradekit.review_bundle results/A_phantom_m5_US30_trades.csv
    python -m tradekit.review_bundle trades.csv --instrument US30 --labels labels/US30_week.csv
    python -m tradekit.review_bundle review/x_outcomes.csv --instrument US30 --out review/x.html

Writes one self-contained HTML file (the review app with the data inside):
open it in a browser, step through the trades on M1/M2/M3/M5/M15/H1/H4 charts, mark
each Take or Skip with reasons, and read the stats. `--json` writes only the
data, for dropping into the published copy of the app.

Input is any CSV with `placed`, `direction`, `entry`, `stop`: backtest trades,
review-page outcomes, or a labels file. Candles come from data/market.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from .data.instruments import get_instrument
from .data.resample import resample
from .data.store import load_m1
from .structure import find_breaks

APP = Path(__file__).with_name("review_app.html")
MARKER = "/*__BUNDLE__*/null"

# Candles kept around each trade: (before the order, after the exit).
WINDOWS = {
    "M1": (pd.Timedelta(hours=12), pd.Timedelta(hours=4)),
    "M2": (pd.Timedelta(hours=24), pd.Timedelta(hours=6)),
    "M3": (pd.Timedelta(hours=36), pd.Timedelta(hours=8)),
    "M5": (pd.Timedelta(days=4), pd.Timedelta(days=1)),
    "M15": (pd.Timedelta(days=15), pd.Timedelta(days=2)),
    "H1": (pd.Timedelta(days=45), pd.Timedelta(days=5)),
    "H4": (pd.Timedelta(days=120), pd.Timedelta(days=15)),
}
TFS = ("M1", "M2", "M3", "M5", "M15", "H1", "H4")
POI_TFS = ("M15", "H1", "H4")  # order blocks found on these timeframes are drawn as POIs
POI_SWING = 3  # swing size for the POI structure
NO_EXIT = pd.Timedelta(hours=4)  # trades that never filled: show this long after the order
MAX_SPAN = {"M1": pd.Timedelta(hours=36), "M2": pd.Timedelta(hours=48), "M3": pd.Timedelta(hours=72), "M5": pd.Timedelta(days=8)}  # cap very long trades


def read_trades(path: str) -> pd.DataFrame:
    with open(path, encoding="utf-8") as f:
        sep = ";" if f.readline().count(";") > 0 else ","
    t = pd.read_csv(path, sep=sep)
    missing = {"placed", "direction", "entry", "stop"} - set(t.columns)
    if missing:
        raise ValueError(f"{path}: missing columns {', '.join(sorted(missing))}")
    for c in ("placed", "entry_time", "exit_time"):
        if c in t.columns:
            t[c] = pd.to_datetime(t[c], utc=True, errors="coerce")
    return t.sort_values("placed").reset_index(drop=True)


def guess_instrument(path: str, t: pd.DataFrame) -> str:
    if "instrument" in t.columns and t["instrument"].notna().any():
        return str(t["instrument"].dropna().iloc[0])
    from .data.instruments import load_instruments
    names = load_instruments()
    for part in Path(path).stem.replace("-", "_").split("_"):
        if part.upper() in names:
            return part.upper()
    raise ValueError("Could not tell the instrument from the file; pass --instrument")


def spans(t: pd.DataFrame, tf: str) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    before, after = WINDOWS[tf]
    out = []
    for r in t.itertuples():
        end = getattr(r, "exit_time", pd.NaT)
        if pd.isna(end):
            end = r.placed + NO_EXIT
        a, b = r.placed - before, end + after
        if tf in MAX_SPAN and b - a > MAX_SPAN[tf]:
            b = a + MAX_SPAN[tf]
        out.append((a, b))
    return out


def merge(intervals):
    out = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def decimals_for(pip: float) -> int:
    return max(0, int(round(-math.log10(pip)))) + 2


def candle_rows(bars: pd.DataFrame, intervals, nd: int) -> list[list]:
    if bars.empty:
        return []
    keep = np.zeros(len(bars), bool)
    idx = bars.index
    for a, b in merge(intervals):
        keep |= (idx >= a) & (idx <= b)
    b = bars[keep]
    secs = ((b.index - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(seconds=1)).tolist()
    cols = [b[c].round(nd).tolist() for c in ("open", "high", "low", "close")]
    return [[s, *v] for s, *v in zip(secs, *cols)]


def order_blocks(bars: pd.DataFrame, tf: str, intervals, nd: int, n: int = POI_SWING, life: int = 1500) -> list[list]:
    """Order blocks left by every BOS / CHoCH on `tf`, as POI boxes.

    Row: [tf, start, known, end, low, high, dir, kind, touch] with times in epoch seconds.
    start = the order-block candle, known = when the break that made it closed,
    end = the first close through the far side (the zone is spent), or None
    while it still holds `life` candles later. Only boxes that overlap the
    trade windows are kept. touch = the first candle after the break that comes
    back into the zone (the zone is no longer fresh), or None.
    """
    if len(bars) < 3 * n + 2:
        return []
    ev = find_breaks(bars, n=n)
    idx = bars.index
    secs = ((idx - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(seconds=1)).to_numpy()
    close = bars["close"].to_numpy(float)
    lows, highs = bars["low"].to_numpy(float), bars["high"].to_numpy(float)
    wins = merge(intervals)
    out, seen = [], set()
    for e in ev:
        key = (e.ob_bar, e.direction)
        if key in seen:
            continue
        seen.add(key)
        after = close[e.bar + 1:e.bar + 1 + life]
        hit = np.flatnonzero(after < e.ob_low) if e.direction == 1 else np.flatnonzero(after > e.ob_high)
        end = int(secs[e.bar + 1 + hit[0]]) if len(hit) else (None if e.bar + life >= len(idx) else int(secs[e.bar + life]))
        start = int(secs[e.ob_bar])
        stop = end if end is not None else int(secs[-1])
        a, b = pd.Timestamp(start, unit="s", tz="UTC"), pd.Timestamp(stop, unit="s", tz="UTC")
        if not any(a <= wb and b >= wa for wa, wb in wins):
            continue
        known = int(e.known_at.timestamp())
        back = lows[e.bar + 1:e.bar + 1 + life] <= e.ob_high if e.direction == 1 else highs[e.bar + 1:e.bar + 1 + life] >= e.ob_low
        tk = np.flatnonzero(back)
        touch = int(secs[e.bar + 1 + tk[0]]) if len(tk) else None
        out.append([tf, start, known, end, round(e.ob_low, nd), round(e.ob_high, nd), e.direction, e.kind, touch])
    return out


def _clean(v):
    if v is None or (isinstance(v, float) and not math.isfinite(v)):
        return None
    if isinstance(v, pd.Timestamp):
        return None if pd.isna(v) else v.isoformat()
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating,)):
        return None if not np.isfinite(v) else float(v)
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if v is pd.NaT:
        return None
    return v


def build(trades_path: str, instrument: str | None = None, labels_path: str | None = None,
          m1: pd.DataFrame | None = None, tfs=TFS) -> dict:
    t = read_trades(trades_path)
    name = instrument or guess_instrument(trades_path, t)
    inst = get_instrument(name)
    candles = {}
    if m1 is None and len(t):
        lo = (t.placed.min() - WINDOWS["H4"][0] - pd.Timedelta(days=5)).strftime("%Y-%m-%d")
        end_max = t["exit_time"].max() if "exit_time" in t.columns else pd.NaT
        hi_ts = max(end_max, t.placed.max()) if pd.notna(end_max) else t.placed.max()  # unfilled orders have no exit
        hi_ts = hi_ts + pd.Timedelta(days=3)
        try:
            m1 = load_m1(name, lo, hi_ts.strftime("%Y-%m-%d"))
        except FileNotFoundError as e:
            print(f"warning: {e} The app will show levels without candles.", file=sys.stderr)
            m1 = None
    nd = decimals_for(inst.pip)
    pois = []
    if m1 is not None and len(t):
        for tf in tfs:
            bars = m1 if tf == "M1" else resample(m1, tf, inst.chart_clock)
            candles[tf] = candle_rows(bars, spans(t, tf), nd)
            if tf in POI_TFS:
                pois += order_blocks(bars, tf, spans(t, "H1"), nd)
    spread = float(m1["spread"].median()) if m1 is not None and "spread" in m1 and len(m1) else 0.0
    rows = [{k: _clean(v) for k, v in r.items()} for r in t.to_dict("records")]
    labels = []
    if labels_path:
        lt = read_trades(labels_path)
        labels = [{k: _clean(v) for k, v in r.items()} for r in lt.to_dict("records")]
    return {
        "version": 1,
        "name": Path(trades_path).stem,
        "instrument": name,
        "pip": inst.pip,
        "decimals": nd,
        "created": pd.Timestamp.now(tz="UTC").isoformat(timespec="seconds"),
        "trades": rows,
        "labels": labels,
        "candles": candles,
        "pois": pois,
        "spread": round(spread, nd),
        "windows": {tf: [int(a.total_seconds()), int(b.total_seconds())] for tf, (a, b) in WINDOWS.items()},
    }


def to_html(bundle: dict, app: Path = APP) -> str:
    page = app.read_text(encoding="utf-8")
    if MARKER not in page:
        raise RuntimeError(f"{app} has no {MARKER} marker")
    data = json.dumps(bundle, separators=(",", ":")).replace("</", "<\\/")
    head = ('<!doctype html>\n<html lang="en"><meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">\n')
    return head + page.replace(MARKER, data, 1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("trades", help="trades, outcomes or labels CSV")
    ap.add_argument("--instrument", help="e.g. US30 (default: from the file)")
    ap.add_argument("--labels", help="labels CSV to preload as verdicts")
    ap.add_argument("--tfs", default=",".join(TFS), help="chart timeframes")
    ap.add_argument("--out", help="output path (default: next to the CSV, .html or .json)")
    ap.add_argument("--json", action="store_true", help="write only the data, not the app")
    a = ap.parse_args(argv)
    bundle = build(a.trades, a.instrument, a.labels, tfs=[s.strip() for s in a.tfs.split(",") if s.strip()])
    out = Path(a.out) if a.out else Path(a.trades).with_suffix(".json" if a.json else ".review.html")
    text = json.dumps(bundle, separators=(",", ":")) if a.json else to_html(bundle)
    out.write_text(text, encoding="utf-8")
    n = sum(len(v) for v in bundle["candles"].values())
    print(f"{len(bundle['trades'])} trades, {n} candles -> {out} ({out.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
