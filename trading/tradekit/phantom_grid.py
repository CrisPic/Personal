"""Compare CoC variants (M5 vs M1, hard close, Fib confluence) on the labels and in a backtest.

    python -m tradekit.phantom_grid labels/*.csv --instrument US30 --start 2024-01 --end 2025-10

For each variant: how it scores on Cristian's Take / Skip labels (see labels.py),
and what it does over the backtest period (trades, win rate, average R).
"""
from __future__ import annotations

import argparse
import sys

import pandas as pd

from . import stats
from .backtest import run_one
from .labels import read_labels, score
from .strategies import smc

VARIANTS: dict[str, smc.SMCParams] = {
    "M5 as labelled (07-15, any zone, M1 entry)": smc.phantom(ltf="M5", hard_close=False, fib_band=None,
                                                              origin_in_zone=None, session=(7, 15)),
    "+ whole M5 candle entry": smc.phantom_m5(max_leg_minutes=None, max_leg_atr=None, cancel_hour=None),
    "+ leg <= 60 min": smc.phantom_m5(max_leg_atr=None, cancel_hour=None),
    "+ leg <= 6 ATR": smc.phantom_m5(cancel_hour=None),
    "+ cancel at 14:00 (phantom_m5)": smc.phantom_m5(),
    "phantom_m5 + 4H bias": smc.phantom_m5(use_bias=True),
    "phantom_m5 + hard close": smc.phantom_m5(hard_close=True),
    "phantom_m5, M1 entry": smc.phantom_m5(entry_tf="M1"),
}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tradekit.phantom_grid")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--instrument", default="US30")
    ap.add_argument("--start", default="2024-01")
    ap.add_argument("--end", default="2025-10")
    ap.add_argument("--window", type=int, default=15)
    ap.add_argument("--out", default=None, help="write the table as CSV")
    a = ap.parse_args(argv)
    labels = pd.concat([read_labels(f) for f in a.files], ignore_index=True)
    rows = []
    for name, p in VARIANTS.items():
        print(name)
        _, s = score(labels, a.instrument, p, a.window)
        _, s30 = score(labels, a.instrument, p, 30)
        tr = run_one("A", a.instrument, a.start, a.end, p)
        b = stats.summary(tr) if not tr.empty else {"trades": 0}
        rows.append({
            "variant": name,
            "takes_kept": s["takes_kept"], "takes_kept_30m": s30["takes_kept"],
            "skips_dropped": s["skips_dropped"], "takes_filled": s["takes_filled"],
            "takes_R": s["takes_R"], "skips_kept_R": s["skips_kept_R"],
            "label_weeks_orders": s["orders_total"],
            "bt_trades": b["trades"],
            "bt_per_week": round(b.get("trades_per_week", 0.0), 1),
            "bt_win": round(b.get("win_rate", 0.0), 3),
            "bt_avg_R": round(b.get("avg_R", 0.0), 3),
            "bt_total_R": round(b.get("total_R", 0.0), 1),
        })
    res = pd.DataFrame(rows)
    with pd.option_context("display.width", 250, "display.max_columns", 30):
        print(res.to_string(index=False))
    if a.out:
        res.to_csv(a.out, index=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
