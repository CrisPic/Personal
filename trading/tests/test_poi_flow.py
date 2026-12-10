"""POI flow (HTF OB -> M15 refine -> touch -> LTF BOS/CHoCH) on real US30 data when it is on disk."""
import numpy as np
import pandas as pd
import pytest

from tradekit.data.instruments import get_instrument
from tradekit.data.resample import resample
from tradekit.data.store import load_m1
from tradekit.strategies import poi_flow


def _m1(start, end):
    try:
        m1 = load_m1("US30", start, end)
    except Exception:
        m1 = None
    if m1 is None or len(m1) < 10_000:
        pytest.skip("US30 M1 data not on disk")
    return m1


def test_m45_resample():
    idx = pd.date_range("2024-01-15 07:00", periods=180, freq="1min", tz="UTC")
    c = np.arange(180, dtype=float)
    m1 = pd.DataFrame({"open": c, "high": c + 1, "low": c - 1, "close": c, "volume": 1.0, "spread": 0.0}, index=idx)
    m45 = resample(m1, "M45", "fx")
    assert len(m45) >= 4
    assert (m45.index[1:] - m45.index[:-1] == pd.Timedelta("45min")).all()


@pytest.fixture(scope="module")
def run():
    m1 = _m1("2024-01-01", "2024-04-01")
    inst = get_instrument("US30")
    p = poi_flow.with_ny()
    funnel = {}
    return m1, inst, p, poi_flow.generate(m1, inst, p, funnel=funnel), funnel


def test_orders_follow_the_sequence(run):
    m1, inst, p, orders, funnel = run
    assert orders, "expected some setups in a quarter"
    for o in orders:
        m = o.meta
        d = o.direction
        assert d * (o.entry - o.stop) > 0 and d * (o.target - o.entry) > 0
        assert m["htf_tf"] in p.htf
        # chronology: HTF zone known -> HTF touch -> refined touch -> BOS -> CHoCH -> order
        t = lambda k: pd.Timestamp(m[k])
        assert t("zone_known") <= t("htf_touch_time") <= t("touch_time") <= t("break_time") <= o.placed
        if m.get("bos_time"):
            assert t("bos_time") <= t("break_time")
        # the refined zone overlaps the HTF zone
        assert m["refine_low"] <= m["zone_high"] and m["refine_high"] >= m["zone_low"]
        assert (o.target - o.entry) / (o.entry - o.stop) >= p.min_rr - 1e-9
        # the chart is bid: shorts' stop and longs' entry are moved by the spread at the order
        if d == 1:
            assert o.entry == pytest.approx(m["ltf_ob_high"] + m["spread"])
        else:
            assert o.stop == pytest.approx(m["origin"] + m["spread"])
        if m["counter"]:
            assert m.get("confirm_time")
    assert funnel  # the funnel counts are filled in


def test_no_lookahead(run):
    m1, inst, p, orders, _ = run
    cut = pd.Timestamp("2024-03-01", tz="UTC")
    early = poi_flow.generate(m1[m1.index < cut], inst, p)
    full = {(o.placed, o.direction, round(o.entry, 2), round(o.stop, 2)) for o in orders if o.placed < cut - pd.Timedelta("1D")}
    part = {(o.placed, o.direction, round(o.entry, 2), round(o.stop, 2)) for o in early if o.placed < cut - pd.Timedelta("1D")}
    assert full == part
