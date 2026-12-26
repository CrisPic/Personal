"""Score a rule set against Cristian's Take / Skip labels.

    python -m tradekit.labels labels.csv --instrument US30 --preset v2
    python -m tradekit.labels a.csv b.csv --preset v2 --set entry_mode=fib --set origin_in_zone=0.5

A label matches an order of the rule set when the direction is the same and
the order time is within --window minutes. Good rules keep the takes, drop the
skips, and fill the takes they keep.
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import fields, replace

import pandas as pd

from .backtest import costs_for
from .data.instruments import get_instrument
from .data.store import load_m1
from .engine import simulate
from .strategies import smc


def read_labels(path: str) -> pd.DataFrame:
    with open(path, encoding="utf-8") as f:
        sep = ";" if f.readline().count(";") > 0 else ","
    t = pd.read_csv(path, sep=sep)
    t["placed"] = pd.to_datetime(t["placed"], utc=True)
    t["label"] = t["label"].astype(str).str.strip().str.lower()
    return t[t.label.isin(["take", "skip"])]


def score(labels: pd.DataFrame, instrument: str, p: smc.SMCParams, window: int = 15):
    inst = get_instrument(instrument)
    lo = (labels.placed.min() - pd.Timedelta(days=12)).strftime("%Y-%m-%d")
    hi = (labels.placed.max() + pd.Timedelta(days=2)).strftime("%Y-%m-%d")
    m1 = load_m1(instrument, lo, hi)
    orders = smc.generate(m1, inst, p)
    rows = []
    for r in labels.itertuples():
        near = [o for o in orders if o.direction == r.direction and abs(o.placed - r.placed) <= pd.Timedelta(minutes=window)]
        row = {"id": r.id, "label": r.label, "kept": bool(near)}
        if near:
            o = min(near, key=lambda o: abs(o.placed - r.placed))
            tr = simulate(m1, [o], costs_for(inst))
            row.update(outcome=tr.reason.iloc[0] if not tr.empty else "not filled", R=float(tr.R.iloc[0]) if not tr.empty else 0.0)
        rows.append(row)
    res = pd.DataFrame(rows)
    take, skip = res[res.label == "take"], res[res.label == "skip"]
    kept_take = take[take.kept]
    filled = kept_take[kept_take.outcome != "not filled"] if "outcome" in kept_take else kept_take
    summary = {
        "takes_kept": f"{len(kept_take)}/{len(take)}",
        "skips_dropped": f"{int((~skip.kept).sum())}/{len(skip)}",
        "takes_filled": len(filled),
        "takes_R": round(float(filled["R"].sum()), 2) if len(filled) else 0.0,
        "skips_kept_R": round(float(skip[skip.kept].get("R", pd.Series(dtype=float)).sum()), 2),
        "orders_total": sum(labels.placed.min() - pd.Timedelta(hours=1) <= o.placed <= labels.placed.max() + pd.Timedelta(hours=1) for o in orders),
    }
    return res, summary


def _set(p, kv: str):
    k, _, v = kv.partition("=")
    cur = getattr(p, k)
    if v.lower() == "none":
        v = None
    elif isinstance(cur, bool):
        v = v.lower() in ("1", "true", "yes")
    elif cur is None and k != "fib_band":
        v = v if k == "entry_tf" else float(v)
    elif isinstance(cur, tuple) or k == "fib_band":
        v = tuple((float if "." in x else int)(x) for x in v.split(","))
    else:
        v = type(cur)(v)
    return replace(p, **{k: v})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tradekit.labels")
    ap.add_argument("files", nargs="+")
    ap.add_argument("--instrument", default="US30")
    ap.add_argument("--preset", choices=["v1", "v2", "phantom", "phantom_m5"], default="v2")
    ap.add_argument("--set", action="append", default=[], help="param=value, repeatable")
    ap.add_argument("--window", type=int, default=15)
    a = ap.parse_args(argv)
    if a.preset == "phantom":
        p = smc.phantom()
    elif a.preset == "phantom_m5":
        p = smc.phantom_m5()
    elif a.preset == "v2":
        p = smc.cristian_v2()
    else:
        p = smc.cristian(require_sweep=False, swing_n_ltf=3)
    names = {f.name for f in fields(p)}
    for kv in a.set:
        if kv.partition("=")[0] not in names:
            raise SystemExit(f"unknown parameter in --set {kv}")
        p = _set(p, kv)
    labels = pd.concat([read_labels(f) for f in a.files], ignore_index=True)
    res, s = score(labels, a.instrument, p, a.window)
    with pd.option_context("display.width", 200):
        print(res.to_string(index=False))
    print("\n" + "  ".join(f"{k}: {v}" for k, v in s.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
