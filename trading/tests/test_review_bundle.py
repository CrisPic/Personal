import json

import numpy as np
import pandas as pd

from tradekit import review_bundle as rb


def m1(start="2024-03-04 00:00", days=6):
    idx = pd.date_range(start, periods=days * 1440, freq="1min", tz="UTC")
    c = 39000 + np.cumsum(np.random.default_rng(0).normal(0, 3, len(idx)))
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"open": o, "high": np.maximum(o, c) + 1, "low": np.minimum(o, c) - 1, "close": c,
                         "volume": 1.0, "spread": 1.0}, index=idx.rename("time"))


def trades_csv(tmp_path):
    p = tmp_path / "A_phantom_m5_US30_trades.csv"
    pd.DataFrame({
        "direction": [1, -1],
        "placed": ["2024-03-07 08:05:00+00:00", "2024-03-07 09:00:00+00:00"],
        "entry_time": ["2024-03-07 08:20:00+00:00", ""],
        "exit_time": ["2024-03-07 09:10:00+00:00", ""],
        "entry": [39010.5, 39050.0], "stop": [39000.0, 39060.0], "target": [39050.0, 39000.0],
        "exit": [39050.0, np.nan], "reason": ["target", "not filled"], "R": [3.8, np.nan],
        "zone_kind": ["CHoCH", "BOS"],
    }).to_csv(p, index=False)
    return p


def test_build_packs_candles_around_each_trade(tmp_path):
    b = rb.build(str(trades_csv(tmp_path)), m1=m1())
    assert b["instrument"] == "US30" and len(b["trades"]) == 2
    for tf in ("M1", "M5", "M15", "H1"):
        rows = b["candles"][tf]
        assert rows, tf
        secs = [r[0] for r in rows]
        assert secs == sorted(secs) and len(set(secs)) == len(secs)
        assert all(len(r) == 5 for r in rows)
    placed = pd.Timestamp("2024-03-07 08:05", tz="UTC").timestamp()
    m1s = [r[0] for r in b["candles"]["M1"]]
    # M1 window: 3 h before the order, 1 h after the exit (or 4 h after an unfilled order)
    assert min(m1s) == placed - 3 * 3600
    assert max(m1s) == pd.Timestamp("2024-03-07 14:00", tz="UTC").timestamp()
    assert 1_600_000_000 < m1s[0] < 2_000_000_000  # epoch seconds, not ms or ns
    t0 = b["trades"][0]
    assert t0["placed"].startswith("2024-03-07T08:05") and t0["R"] == 3.8
    assert b["trades"][1]["R"] is None  # NaN -> null for JSON
    json.dumps(b, allow_nan=False)


def test_html_embeds_bundle_and_labels(tmp_path):
    lab = tmp_path / "labels.csv"
    lab.write_text("id;placed;direction;entry;stop;label;note\n1;2024-03-07T08:06:00+00:00;1;39010;39000;take;nice, clean\n")
    b = rb.build(str(trades_csv(tmp_path)), m1=m1(), labels_path=str(lab))
    assert b["labels"][0]["label"] == "take"
    html = rb.to_html(b)
    assert html.startswith("<!doctype html>")
    assert rb.MARKER not in html and '"instrument":"US30"' in html


def test_missing_market_data_still_builds(tmp_path, monkeypatch):
    def nodata(*a, **k):
        raise FileNotFoundError("No M1 data")
    monkeypatch.setattr(rb, "load_m1", nodata)
    b = rb.build(str(trades_csv(tmp_path)))
    assert b["candles"] == {} and len(b["trades"]) == 2
