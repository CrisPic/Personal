"""Daily POI reaction (10 Dec 2026): one morning trade per day, from Cristian's reviews.

Order blocks are everywhere and on every timeframe; their job is to mark where a
reversal can start. So instead of one HTF zone a week, every morning we look for:

1. A fresh zone: an order block on M15, M45 or H1 (any break left it), known
   before the reaction and not touched since (`max_age_h` old at most).
2. The reaction: on the entry timeframe (M1, M2 or M5) a CHoCH whose leg starts
   in that zone: the leg's low (demand) or high (supply) is inside the zone, give
   or take `origin_tol` of its height. That leg is the first touch of the zone.
3. Entry on the extreme order block of that leg (the last opposite candle at its
   start, wicks included): limit on its near edge, stop at the leg's extreme
   (fib 1.0), target at the -0.5 extension of the leg measured to its extreme
   before the pullback to the entry.
4. Levels trigger on the chart (bid): longs' entry and shorts' stop and target
   move by the spread, which is paid at the broker price.
5. Orders only in the morning window (Italian time), cancelled after
   `expiry_min`; the first one that fills is the day's trade.

Everything uses only what is known at the time (a break is known when its candle
closes; the target is set at the fill from the leg seen until then).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..data.instruments import Instrument
from ..engine import Costs, Order, simulate
from .poi_flow import _bars, _in_session, _ns, _zones, _Events


@dataclass
class DailyParams:
    ltf: str = "M1"
    ltf_swing: int = 2
    zone_tfs: tuple = ("M15", "M45", "H1")
    zone_swing: int = 2
    max_age_h: float = 72.0
    origin_tol: float = 0.15
    max_leg_min: int = 30  # minutes from the leg's start to the CHoCH close
    sessions: tuple = ((8, 0, 12, 0),)  # Italian time, when orders may be placed
    expiry_min: int = 60
    tp_ext: float = 0.5
    min_rr: float = 1.5
    min_risk_pts: float = 3.0
    max_risk_frac: float = 0.6  # risk at most this share of the leg (the OB is not the whole leg)
    spread_pts: float | None = None
    one_per_day: bool = True  # kept for old callers: same as max_per_day=1
    max_per_day: int = 1
    bias_tfs: tuple = ()  # e.g. ("H1",): trade only in the direction of the last break on these timeframes
    require_bos: bool = False
    rr_at_fill: bool = False  # check min_rr with the target at the fill (the leg may have stretched): the order only arms once RR >= min_rr  # an opposite LTF BOS into the zone before the CHoCH
    entry_fib: float | None = None  # e.g. 0.618: enter at that retracement of the CHoCH leg instead of its OB


def generate(m1: pd.DataFrame, inst: Instrument, p: DailyParams = DailyParams()) -> list[Order]:
    if m1.empty:
        return []
    clock = inst.chart_clock
    t1 = m1.index.as_unit("ns").asi8
    lo1, hi1 = m1["low"].to_numpy(float), m1["high"].to_numpy(float)
    sp1 = m1["spread"].fillna(0).to_numpy(float) if "spread" in m1 else np.zeros(len(m1))

    zones = sorted((z for tf in p.zone_tfs for z in _zones(_bars(m1, tf, clock), tf, p.zone_swing)),
                   key=lambda z: z["known"])
    zknown = np.array([_ns(z["known"]) for z in zones], dtype=np.int64)
    ltf = _Events(_bars(m1, p.ltf, clock), p.ltf_swing)
    trend = {tf: _Events(_bars(m1, tf, clock), 3) for tf in ("M15", "H1", "H4")}
    lb = ltf.bars
    age_ns = int(p.max_age_h * 3600 * 10**9)

    def touched(z, a_ns, b_ns):  # any M1 candle inside the zone in [a, b)
        i, j = np.searchsorted(t1, [a_ns, b_ns])
        return bool(((lo1[i:j] <= z["hi"]) & (hi1[i:j] >= z["lo"])).any())

    orders = []
    for e in ltf.ev:
        if e.kind != "CHoCH":
            continue
        placed = e.known_at
        end = _in_session(placed, p.sessions)
        if end is None:
            continue
        d = e.direction
        t0 = lb.index[e.origin_bar]
        if (placed - t0) > pd.Timedelta(minutes=p.max_leg_min):
            continue
        # the zone the leg started from: fresh until this leg came into it
        o_ns = _ns(t0)
        k = np.searchsorted(zknown, o_ns, side="right")
        best = None
        for z in zones[max(0, k - 4000):k]:
            if z["dir"] != d or o_ns - _ns(z["known"]) > age_ns:
                continue
            tol = p.origin_tol * (z["hi"] - z["lo"])
            if not (z["lo"] - tol <= e.origin_price <= z["hi"] + tol):
                continue
            # first touch: nothing came into the zone between its birth and the leg's approach
            first_in = o_ns - 30 * 60 * 10**9
            if touched(z, _ns(z["known"]), max(_ns(z["known"]), first_in)):
                continue
            if best is None or z["known"] > best["known"]:
                best = z
        if best is None:
            continue
        ip = np.searchsorted(t1, _ns(placed))
        spread = p.spread_pts if p.spread_pts is not None else (sp1[ip - 1] if ip > 0 else 0.0)
        stop = e.origin_price
        seg = lb.iloc[e.origin_bar:e.bar + 1]
        ext = seg["high"].max() if d == 1 else seg["low"].min()
        leg = abs(ext - e.origin_price)
        entry = (e.ob_high if d == 1 else e.ob_low) if p.entry_fib is None else ext - d * p.entry_fib * leg
        raw_risk = abs(entry - stop)
        if leg <= 0 or raw_risk < p.min_risk_pts or (p.entry_fib is None and raw_risk > p.max_risk_frac * leg):
            continue
        if d == 1:
            entry += spread
        else:
            stop += spread

        def tgt(x):
            t_ = x + d * p.tp_ext * abs(x - e.origin_price)
            return t_ + spread if d == -1 else t_

        target = tgt(ext)
        risk = (entry - stop) * d
        if risk <= 0 or (not p.rr_at_fill and (target - entry) * d / risk < p.min_rr):
            continue
        expires = min(placed + pd.Timedelta(minutes=p.expiry_min), end)
        je = np.searchsorted(t1, _ns(expires), side="right")
        fill = np.flatnonzero((lo1[ip:je] + sp1[ip:je] <= entry) if d == 1 else (hi1[ip:je] >= entry))
        jf = ip + (fill[0] if len(fill) else je - ip)
        if jf > ip:  # target set at the fill, from the leg seen until then
            more = hi1[ip:jf].max() if d == 1 else lo1[ip:jf].min()
            ext = max(ext, more) if d == 1 else min(ext, more)
            target = tgt(ext)
        if p.rr_at_fill and (target - entry) * d / risk < p.min_rr:
            continue
        bos = [b for b in ltf.between(t0 - pd.Timedelta(minutes=90), placed) if b.direction == -d]
        if p.require_bos and not bos:
            continue
        bias = {}
        for tf, ev in trend.items():
            last = ev.last_before(placed)
            bias[tf] = 0 if last is None else last.direction
        if any(bias[tf] != d for tf in p.bias_tfs):
            continue
        orders.append(Order(
            placed=placed, expires=expires, direction=d, entry=float(entry), stop=float(stop), target=float(target),
            tag="D", meta=dict(
                kind="CHoCH", ltf=p.ltf, planned_rr=(target - entry) * d / risk, spread=spread,
                htf_tf=best["tf"], zone_kind=best["kind"], zone_low=best["lo"], zone_high=best["hi"],
                zone_time=best["start"], zone_known=best["known"],
                refine_tf=best["tf"], refine_low=best["lo"], refine_high=best["hi"], refine_time=best["start"],
                touch_time=t0, bos_time=bos[-1].time if bos else None, break_time=e.time,
                origin=e.origin_price, origin_time=t0, leg=leg, zone_age_h=(o_ns - _ns(best["known"])) / 3.6e12,
                bias_m15=bias["M15"], bias_h1=bias["H1"], bias_h4=bias["H4"], has_bos=bool(bos), level=e.level, ltf_ob_low=e.ob_low, ltf_ob_high=e.ob_high,
            )))
    return orders


def run(m1: pd.DataFrame, inst: Instrument, p: DailyParams, start=None, costs: Costs | None = None) -> pd.DataFrame:
    """Orders in time order; with one_per_day, the first that fills is the day's trade."""
    costs = costs or Costs(commission=inst.commission_pips * inst.pip, stop_slippage=0.2 * inst.pip)
    orders = generate(m1, inst, p)
    if start is not None:
        orders = [o for o in orders if o.placed >= pd.Timestamp(start, tz="UTC")]
    cap = p.max_per_day if p.one_per_day else 10**6
    rows, per_day, busy = [], {}, pd.Timestamp(0, tz="UTC")
    for o in sorted(orders, key=lambda o: o.placed):
        day = o.placed.tz_convert("Europe/Rome").date()
        if per_day.get(day, 0) >= cap:
            continue
        if o.placed < busy:
            continue
        t = simulate(m1, [o], costs)
        base = dict(instrument=inst.name, tag=o.tag, direction=o.direction, placed=o.placed,
                    entry=o.entry, stop=o.stop, target=o.target, **o.meta)
        if len(t):
            r = t.iloc[0]
            base.update(entry_time=r.entry_time, exit_time=r.exit_time, exit=r.exit, reason=r.reason, R=r.R, R_gross=r.R_gross)
            per_day[day] = per_day.get(day, 0) + 1
            busy = pd.Timestamp(r.exit_time)
            rows.append(base)
        else:
            base.update(reason="not filled")
            rows.append(base)
    return pd.DataFrame(rows)
