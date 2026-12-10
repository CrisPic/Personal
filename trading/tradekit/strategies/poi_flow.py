"""Strategy A, POI flow: Cristian's top-down sequence (agreed 8 Dec 2026).

    HTF order block -> refined M15 order block -> current M15 structure ->
    price arrives -> LTF: BOS into the zone, CHoCH out of it -> limit on the CHoCH order block

1. HTF POI: an order block left by a BOS / CHoCH on H4, H1 or M45. It must be
   fresh: the setup comes from the first time price comes back to it.
2. Refinement: M15 order blocks in the same direction that overlap the HTF
   zone (they may stick out of it). All of them are candidates; the first one
   price reaches is traded. A refinement made by an M15 CHoCH is marked "flip".
3. Structure: the M15 trend when price reaches the refined zone. Trading
   against it (counter-trend) needs an M5 CHoCH in the trade direction first,
   and the target is capped at the next M15 order block.
4. The refined zone dies when an M5 candle closes through its far side.
5. LTF (M1 or M3): after the touch, price breaks structure further into the
   zone (BOS, the "lower lows into demand"), then a CHoCH out of it within
   `choch_within` minutes. The order goes on that CHoCH's order block (whole
   candle including wicks), stop beyond the leg's extreme, target at the
   -0.5 extension of the CHoCH leg.
6. Orders are placed only inside the sessions (Italian time) and are cancelled
   after `expiry_min` minutes or at the end of the session.

Everything uses only what is known at that moment: a break exists from the
close of the candle that made it, and higher-timeframe candles are used only
after they close.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..data.instruments import Instrument
from ..data.resample import resample
from ..engine import Order
from ..structure import find_breaks

TF_MIN = {"M1": 1, "M3": 3, "M5": 5, "M15": 15, "M45": 45, "H1": 60, "H4": 240}


@dataclass
class POIFlowParams:
    htf: tuple = ("H4", "H1", "M45")
    htf_swing: int = 3
    refine_tf: str = "M15"
    refine_swing: int = 2
    confirm_tf: str = "M5"  # counter-trend needs a CHoCH here first
    confirm_within: int = 240  # minutes after the touch to see it
    ltf: str = "M1"
    ltf_swing: int = 2
    require_bos_into: bool = True
    choch_within: int = 60  # minutes from the touch (or the M5 CHoCH) to the LTF CHoCH
    refine_within: int = 24 * 60  # minutes after reaching the HTF zone to reach the refined zone
    max_age_days: int = 30  # HTF zones older than this when first revisited are ignored
    sessions: tuple = ((7, 0, 12, 45),)  # Italian time, when orders may be placed
    expiry_min: int = 60
    tp_ext: float = 0.5
    stop_pad_pips: float = 0.0
    min_rr: float = 1.0
    counter_trend: bool = True
    origin_tol: float = 0.15  # the CHoCH leg must start in the refined zone, +/- this fraction of its height
    tp_full_leg: bool = True  # -0.5 of the whole leg: its extreme up to the fill, not just up to the CHoCH candle
    spread_adjust: bool = True  # levels trigger on the chart (bid) price: longs' entry + spread, shorts' stop and target + spread
    spread_pts: float | None = None  # spread used for the adjustment; None = the data's spread at the order


def with_ny(**kw) -> POIFlowParams:
    """Morning plus the New York open (15:30-17:30 Italian time)."""
    return POIFlowParams(sessions=((7, 0, 12, 45), (15, 30, 17, 30)), **kw)


# ---------------------------------------------------------------- helpers

def _bars(m1: pd.DataFrame, tf: str, clock: str) -> pd.DataFrame:
    if tf == "M1":
        return m1
    return resample(m1, tf, clock)


def _ns(ts) -> np.int64:
    return pd.Timestamp(ts).value


def _zones(bars: pd.DataFrame, tf: str, n: int) -> list[dict]:
    """Every order block left by a break on `tf`, once per OB candle and direction."""
    out, seen = [], set()
    for e in find_breaks(bars, n=n):
        key = (e.ob_bar, e.direction)
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(tf=tf, dir=e.direction, lo=e.ob_low, hi=e.ob_high, start=bars.index[e.ob_bar],
                        known=e.known_at, kind=e.kind))
    return out


class _Events:
    """Breaks on one timeframe, searchable by the time they became known."""

    def __init__(self, bars: pd.DataFrame, n: int):
        self.ev = find_breaks(bars, n=n)
        self.known = np.array([_ns(e.known_at) for e in self.ev], dtype=np.int64)
        self.bars = bars

    def between(self, a, b):
        i, j = np.searchsorted(self.known, [_ns(a), _ns(b)], side="left")
        return self.ev[i:j]

    def last_before(self, t):
        i = np.searchsorted(self.known, _ns(t), side="right") - 1
        return self.ev[i] if i >= 0 else None


def _in_session(t: pd.Timestamp, sessions) -> pd.Timestamp | None:
    """End of the session that contains `t` (UTC), or None."""
    loc = t.tz_convert("Europe/Rome")
    m = loc.hour * 60 + loc.minute
    for h0, m0, h1, m1_ in sessions:
        if h0 * 60 + m0 <= m < h1 * 60 + m1_:
            return loc.normalize().replace(hour=h1, minute=m1_).tz_convert("UTC")
    return None


# ---------------------------------------------------------------- generator

def generate(m1: pd.DataFrame, inst: Instrument, p: POIFlowParams = POIFlowParams(), funnel: dict | None = None) -> list[Order]:
    """Orders for every setup. Pass a dict as `funnel` to get how many zones survive each step."""
    f = funnel if funnel is not None else {}
    step = lambda k: f.__setitem__(k, f.get(k, 0) + 1)
    if m1.empty:
        return []
    clock = inst.chart_clock
    t1 = m1.index.as_unit("ns").asi8
    lo1, hi1 = m1["low"].to_numpy(float), m1["high"].to_numpy(float)
    sp1 = m1["spread"].fillna(0).to_numpy(float) if "spread" in m1 else np.zeros(len(m1))

    htf = [z for tf in p.htf for z in _zones(_bars(m1, tf, clock), tf, p.htf_swing)]
    ref_bars = _bars(m1, p.refine_tf, clock)
    refine = _zones(ref_bars, p.refine_tf, p.refine_swing)
    ref_known = np.array([_ns(z["known"]) for z in refine], dtype=np.int64)
    trend = _Events(ref_bars, p.refine_swing)
    conf = _Events(_bars(m1, p.confirm_tf, clock), 2)
    ltf = _Events(_bars(m1, p.ltf, clock), p.ltf_swing)
    m5 = _bars(m1, "M5", clock)
    t5, c5 = m5.index.as_unit("ns").asi8, m5["close"].to_numpy(float)
    pad = p.stop_pad_pips * inst.pip
    age_ns = p.max_age_days * 86400 * 10**9

    def first_touch(z, after_ns, limit_ns):
        i, j = np.searchsorted(t1, [after_ns, limit_ns])
        hit = (lo1[i:j] <= z["hi"]) if z["dir"] == 1 else (hi1[i:j] >= z["lo"])
        k = np.flatnonzero(hit)
        return (i + k[0]) if len(k) else None

    def dies(z, a, b):  # an M5 close through the far side between a and b (M5 candles closed by b)
        i = np.searchsorted(t5, _ns(a))
        j = np.searchsorted(t5, _ns(b) - 5 * 60 * 10**9, side="right")
        c = c5[i:j]
        return bool(((c < z["lo"]) if z["dir"] == 1 else (c > z["hi"])).any())

    def from_zone(z, origin):  # the leg that breaks out starts inside the zone (its "true" low / high)
        tol = p.origin_tol * (z["hi"] - z["lo"])
        return (origin <= z["hi"] + tol) if z["dir"] == 1 else (origin >= z["lo"] - tol)

    orders, used = [], set()
    for H in htf:
        d = H["dir"]
        k = first_touch(H, _ns(H["known"]), _ns(H["known"]) + age_ns)
        step("1 HTF zones")
        if k is None:
            continue
        step("2 revisited")
        T = pd.Timestamp(t1[k], tz="UTC")
        # refined zones known by now, same direction, overlapping the HTF zone, not already spent
        cand = [z for z in refine[:np.searchsorted(ref_known, t1[k], side="right")]
                if z["dir"] == d and z["lo"] <= H["hi"] and z["hi"] >= H["lo"] and z["known"] >= H["start"]
                and not dies(z, z["known"], T)]
        best = None
        for z in cand:
            kk = first_touch(z, t1[k], t1[k] + p.refine_within * 60 * 10**9)
            if kk is not None and (best is None or kk < best[1]):
                best = (z, kk)
        if best is None:
            continue
        step("3 refined zone reached")
        R, kr = best
        Tr = pd.Timestamp(t1[kr], tz="UTC")
        last = trend.last_before(Tr)
        tr_dir = last.direction if last is not None else 0
        counter = tr_dir == -d
        if counter and not p.counter_trend:
            continue
        start = Tr
        conf_time = None
        if counter:  # wait for at least an M5 sign of reversal
            ok = [e for e in conf.between(Tr, Tr + pd.Timedelta(minutes=p.confirm_within))
                  if e.direction == d and e.kind == "CHoCH" and from_zone(R, e.origin_price)]
            if not ok:
                continue
            step("4b counter: M5 CHoCH")
            conf_time = ok[0].known_at
            start = conf_time
        # LTF: BOS into the zone, then CHoCH out of it
        window = ltf.between(Tr, start + pd.Timedelta(minutes=p.choch_within) + pd.Timedelta(seconds=1))
        bos = None
        choch = None
        for e in window:
            if e.direction == -d:
                bos = bos or e
            elif e.known_at >= start and (bos is not None or not p.require_bos_into) and from_zone(R, e.origin_price):
                choch = e
                break
        step("4 trend ok" if not counter else "4 counter-trend")
        if bos is not None:
            step("5 LTF BOS into zone")
        if choch is None or dies(R, Tr, choch.known_at):
            continue
        step("6 LTF CHoCH")
        placed = choch.known_at
        end = _in_session(placed, p.sessions)
        if end is None:
            continue
        step("7 in session")
        # order on the CHoCH order block: the whole candle, wicks included
        entry = choch.ob_high if d == 1 else choch.ob_low
        stop = choch.origin_price - d * pad
        ip = np.searchsorted(t1, _ns(placed))
        spread = p.spread_pts if p.spread_pts is not None else (sp1[ip - 1] if ip > 0 else 0.0)
        if p.spread_adjust:  # what the bid chart shows: a buy limit filled when the bid touches the OB, a short stopped only if the bid goes past it
            if d == 1:
                entry += spread
            else:
                stop += spread
        risk = (entry - stop) * d
        if risk <= 0:
            continue
        lb = ltf.bars
        seg = lb.iloc[choch.origin_bar:choch.bar + 1]
        ext_from = seg["high"].max() if d == 1 else seg["low"].min()
        cap = None
        if counter:  # next opposite M15 order block in the way
            opp = [z for z in refine[:np.searchsorted(ref_known, _ns(placed), side="right")]
                   if z["dir"] == -d and not dies(z, z["known"], placed)
                   and ((z["lo"] > entry) if d == 1 else (z["hi"] < entry))]
            if opp:
                cap = min(z["lo"] for z in opp) if d == 1 else max(z["hi"] for z in opp)

        def tgt(ext):
            t_ = ext + d * p.tp_ext * abs(ext - choch.origin_price)
            if cap is not None:
                t_ = min(t_, cap) if d == 1 else max(t_, cap)
            if p.spread_adjust and d == -1:  # a short is bought back at the ask: close when the bid reaches the level
                t_ += spread
            return t_

        target = tgt(ext_from)
        rr = (target - entry) * d / risk  # decided when the order is placed
        if rr < p.min_rr:
            continue
        if p.tp_full_leg:  # the leg keeps running after the CHoCH; it ends where the pullback to our entry starts
            exp_ns = _ns(min(placed + pd.Timedelta(minutes=p.expiry_min), end))
            je = np.searchsorted(t1, exp_ns, side="right")
            fill = np.flatnonzero((lo1[ip:je] + sp1[ip:je] <= entry) if d == 1 else (hi1[ip:je] >= entry))
            jf = ip + (fill[0] if len(fill) else je - ip)
            if jf > ip:  # target moved at the fill, from what was known then
                more = hi1[ip:jf].max() if d == 1 else lo1[ip:jf].min()
                ext_from = max(ext_from, more) if d == 1 else min(ext_from, more)
                target = tgt(ext_from)
        step("8 order")
        key = (placed, d)
        if key in used:
            continue
        used.add(key)
        orders.append(Order(
            placed=placed, expires=min(placed + pd.Timedelta(minutes=p.expiry_min), end), direction=d,
            entry=float(entry), stop=float(stop), target=float(target), tag="A",
            meta=dict(
                kind="CHoCH", ltf=p.ltf, planned_rr=rr, spread=spread, leg_extreme=ext_from,
                htf_tf=H["tf"], zone_kind=H["kind"], zone_low=H["lo"], zone_high=H["hi"],
                zone_time=H["start"], zone_ob_time=H["start"], zone_known=H["known"], htf_touch_time=T,
                refine_tf=p.refine_tf, refine_low=R["lo"], refine_high=R["hi"], refine_time=R["start"],
                flip=R["kind"] == "CHoCH", touch_time=Tr,
                trend=tr_dir, counter=counter, confirm_time=conf_time, target_cap=cap,
                bos_time=bos.time if bos is not None else None, break_time=choch.time,
                origin=choch.origin_price, origin_time=lb.index[choch.origin_bar],
                level=choch.level, ltf_ob_low=choch.ob_low, ltf_ob_high=choch.ob_high,
            ),
        ))
    return sorted(orders, key=lambda o: o.placed)
