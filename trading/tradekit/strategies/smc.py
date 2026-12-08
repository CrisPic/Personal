"""Strategy A: top-down SMC (spec rules 1-10).

1. H4 structure sets the bias.
2. H1 breaks in the bias direction leave order blocks: the points of interest (POI).
3. When M1 price reaches an active POI, wait for a CHoCH on the confirming
   timeframe (`ltf`, M1 by default) in the POI's direction, then a BOS in the
   same direction (both on candle closes).
4. Entry: limit at the overlap of the M1 order block and the 0.618-0.786
   retracement of the BOS leg, or at the order block's midpoint if they do not overlap.
5. Stop beyond the leg origin plus a buffer; target at a fixed RR.
6. Only orders placed inside the session window (Italian time).
7. A POI dies when an M1 candle closes through it or after `zone_days`;
   it allows 1 + `reentries` setups.

A liquidity sweep is recorded on each trade (the leg origin took out the lows
of the hour before the touch) but is not required.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from ..data.instruments import Instrument
from ..data.resample import TIMEFRAMES, resample
from ..engine import Order
from ..structure import breaks_frame, find_breaks
from ..structure_range import find_range_breaks


@dataclass
class SMCParams:
    bias_tf: str = "H4"
    poi_tf: str = "H1"
    swing_n_htf: int = 3
    swing_n_ltf: int = 2
    ltf: str = "M1"  # timeframe of the confirming CHoCH/BOS (M1, M3 or M5)
    zone_days: int = 10
    fib_lo: float = 0.618
    fib_hi: float = 0.786
    rr: float = 3.0
    buffer_pips: float = 1.0
    order_minutes: int = 60
    session: tuple[int, int] = (7, 12)  # Italian time, [start, end)
    reentries: int = 1
    use_bias: bool = True
    # How Cristian marks his setups (Nov 2026 US30 markups):
    trigger: str = "choch_bos"  # "choch": enter after the CoC alone; "choch_bos": wait for a BOS too
    entry_mode: str = "ob_fib"  # "fib": limit at entry_fib of the leg; "ob_fib": OB / fib-zone overlap;
    # "ob_near": the near edge of the leg's order block; "shallow": the shallower of fib and ob_near (fills more)
    entry_fib: float = 0.705
    target_mode: str = "rr"  # "rr": fixed RR; "fib_ext": the -tp_ext extension of the leg
    tp_ext: float = 0.5
    stop_pad: float = 0.0  # widen the stop by this fraction of the risk
    origin_in_zone: float | None = None  # leg origin must sit inside the zone, +/- this fraction of its width
    require_sweep: bool = False  # the leg origin must take out the lows/highs of sweep_minutes before it
    sweep_minutes: int = 60
    # Structural-range structure (Phantom Trading slides, see structure_range.py):
    structure: str = "swing"  # "swing": any swing break (structure.py); "range": only the range's edges count
    min_pullback: int = 2  # "range": candles after the swing candle before a high/low is real
    hard_close: bool = False  # "range": a candle must also open beyond the level
    entry_tf: str | None = None  # refine the entry zone on this lower timeframe (e.g. M1 under an M5 CoC)
    fib_band: tuple[float, float] | None = None  # the entry zone must overlap this retracement band of the leg
    # from Cristian's M5 labels of 3 Dec 2026 ("too late", "too big of a setup")
    max_leg_minutes: int | None = None  # CoC leg: from its origin to the confirmation, at most this long
    max_leg_atr: float | None = None  # CoC leg size at most this many ATR(50) of the CoC timeframe
    cancel_hour: int | None = None  # Italian time: an unfilled order is cancelled at this hour


def cristian(**kw) -> "SMCParams":
    """The rules as drawn in Cristian's Nov 2026 markups: POI -> sweep -> M1 CoC ->
    fib on the CoC leg, entry 0.705, stop at the 1.0 anchor, target at the -0.5 extension."""
    base = dict(trigger="choch", entry_mode="fib", entry_fib=0.705, target_mode="fib_ext",
                tp_ext=0.5, require_sweep=True, buffer_pips=0.0, session=(7, 15),
                use_bias=False)  # he also takes counter-trend setups (target capped at the next POI)
    base.update(kw)
    return SMCParams(**base)


def cristian_v2(**kw) -> "SMCParams":
    """After his labels of 23-27 Nov 2026: M15 zones, the CoC leg must start at the
    zone (not mid-move), entry at the shallower of 0.705 and the order block's near
    edge (his takes mostly never filled at 0.705), no new setups after 12:00 Rome."""
    base = dict(trigger="choch", entry_mode="shallow", entry_fib=0.705, target_mode="fib_ext",
                tp_ext=0.5, require_sweep=False, buffer_pips=0.0, session=(7, 12), use_bias=False,
                poi_tf="M15", swing_n_ltf=3, origin_in_zone=0.25)
    base.update(kw)
    return SMCParams(**base)


def phantom(**kw) -> "SMCParams":
    """Cristian's answers of 2 Dec 2026 on the Phantom Trading rules: the CoC is a
    close through the range's protected level (internal swings ignored, optional hard
    close), confirmed on M5 (or M1, to compare), entry in the zone (refined on M1),
    the Fib only as a confluence check. Zones, session and target as in v2."""
    base = dict(trigger="choch", entry_mode="ob_near", target_mode="fib_ext", tp_ext=0.5,
                buffer_pips=0.0, session=(7, 12), use_bias=False, poi_tf="M15", origin_in_zone=0.25,
                structure="range", min_pullback=2, hard_close=True, ltf="M5", entry_tf="M1",
                fib_band=(0.5, 0.79))
    base.update(kw)
    if base.get("ltf") == "M1":
        base["entry_tf"] = None
    return SMCParams(**base)


def phantom_m5(**kw) -> "SMCParams":
    """After Cristian's M5 labels of 3 Dec 2026: M5 CoC, entry on the whole M5 order block
    candle (wicks included, no M1 refinement), any zone, a quick and not oversized CoC leg,
    orders cancelled at 14:00."""
    base = dict(ltf="M5", entry_tf=None, hard_close=False, fib_band=None, origin_in_zone=None,
                session=(7, 15), max_leg_minutes=60, max_leg_atr=6.0, cancel_hour=14)
    base.update(kw)
    return phantom(**base)


def ltf_breaks(df: pd.DataFrame, p: "SMCParams") -> pd.DataFrame:
    if p.structure == "range":
        return breaks_frame(find_range_breaks(df, p.min_pullback, p.hard_close))
    return breaks_frame(find_breaks(df, p.swing_n_ltf))


def generate(m1: pd.DataFrame, inst: Instrument, p: SMCParams = SMCParams()) -> list[Order]:
    clock = inst.chart_clock
    poi = resample(m1, p.poi_tf, clock)
    poi_step = pd.Timedelta(TIMEFRAMES[p.poi_tf])
    zones = breaks_frame(find_breaks(poi, p.swing_n_htf))
    if zones.empty:
        return []
    zones["known_at"] = zones["time"] + poi_step

    bias = None
    if p.use_bias:
        htf = resample(m1, p.bias_tf, clock)
        if p.structure == "range":  # the 4H anchor: direction of the structural range
            b = breaks_frame(find_range_breaks(htf, p.min_pullback, p.hard_close))
        else:
            b = breaks_frame(find_breaks(htf, p.swing_n_htf))
        if not b.empty:
            b["known_at"] = b["time"] + pd.Timedelta(TIMEFRAMES[p.bias_tf])
            bias = b.set_index("known_at")["direction"].sort_index()

    ltf_df = m1 if p.ltf == "M1" else resample(m1, p.ltf, clock)
    ltf = ltf_breaks(ltf_df, p)
    if ltf.empty:
        return []
    ltf_known = ltf["known_at"].dt.tz_convert("UTC").dt.tz_localize(None).to_numpy()

    t = m1.index
    tn = t.tz_convert("UTC").tz_localize(None).to_numpy()
    lo, hi, cl, op = (m1[k].to_numpy(float) for k in ("low", "high", "close", "open"))
    llo, lhi = ltf_df["low"].to_numpy(float), ltf_df["high"].to_numpy(float)
    ltf_atr = pd.Series(lhi - llo).rolling(50, min_periods=10).mean().to_numpy()
    buffer = p.buffer_pips * inst.pip
    orders: list[Order] = []

    for z in zones.itertuples():
        d = z.direction
        start = _idx(tn, z.known_at)
        end = _idx(tn, z.known_at + pd.Timedelta(days=p.zone_days))
        if start >= end:
            continue
        zl, zh = z.ob_low, z.ob_high
        # first touch, and the first close through the zone (it dies there)
        touch = _first((lo[start:end] <= zh) if d == 1 else (hi[start:end] >= zl))
        if touch is None:
            continue
        touch += start
        dead = _first((cl[touch:end] < zl) if d == 1 else (cl[touch:end] > zh))
        stop_i = end if dead is None else touch + dead

        if bias is not None:
            bias_now = bias.asof(t[touch])
            if pd.isna(bias_now) or bias_now != d:
                continue

        # LTF events inside the live window
        a = np.searchsorted(ltf_known, _np(t[touch]))
        b_ = np.searchsorted(ltf_known, _np(t[min(stop_i, len(t) - 1)]))
        window = ltf.iloc[a:b_]
        setups = 0
        seen_choch = False
        for ev in window.itertuples():
            if ev.direction != d:
                seen_choch = False
                continue
            if p.trigger == "choch":
                if ev.kind != "CHoCH":
                    continue
            else:
                if ev.kind == "CHoCH":
                    seen_choch = True
                    continue
                if not seen_choch:
                    continue
                # CHoCH then BOS in our direction: a setup
                seen_choch = False
            placed = ev.known_at
            hour = placed.tz_convert("Europe/Rome").hour
            if not (p.session[0] <= hour < p.session[1]):
                continue
            ctx = {"tn": tn, "open": op, "close": cl, "ltf_index": ltf_df.index, "atr": ltf_atr}
            od = _order(ev, d, lhi, llo, placed, buffer, p, _idx(tn, ev.time), z, lo, hi, ctx)
            if od is not None:
                od.meta.update(zone_kind=z.kind, zone_level=float(z.level), zone_ob_time=poi.index[z.ob_bar],
                               touch_time=t[touch], break_time=ev.time,
                               origin_time=ltf_df.index[ev.origin_bar], ltf=p.ltf)
                orders.append(od)
                setups += 1
            if setups >= 1 + p.reentries:
                break
    return orders


def _entry_zone(ev, d, p, low_arr, high_arr, ctx):
    """The zone to enter in: the CoC leg's order block, or (entry_tf="M1") the M1 order
    block at the exact M1 origin inside the confirming timeframe's origin candle."""
    if not p.entry_tf or p.entry_tf == p.ltf or ctx is None:
        return ev.ob_low, ev.ob_high, ev.origin_price
    tn, op, cl = ctx["tn"], ctx["open"], ctx["close"]
    t0 = ctx["ltf_index"][ev.origin_bar]
    a = _idx(tn, t0)
    e = max(_idx(tn, t0 + pd.Timedelta(TIMEFRAMES[p.ltf])), a + 1)
    if d == 1:
        org = a + int(np.argmin(low_arr[a:e]))
    else:
        org = a + int(np.argmax(high_arr[a:e]))
    ob = org
    for k in range(org, max(org - 5, 0) - 1, -1):
        if (d == 1 and cl[k] < op[k]) or (d == -1 and cl[k] > op[k]):
            ob = k
            break
    if d == 1:
        return min(low_arr[ob], low_arr[org]), high_arr[ob], low_arr[org]
    return low_arr[ob], max(high_arr[ob], high_arr[org]), high_arr[org]


def _order(ev, d, hi, lo, placed, buffer, p, at, z, low_arr, high_arr, ctx=None):
    """`hi`/`lo` are on the confirming timeframe; `low_arr`/`high_arr` are M1, `at` is the M1 index of the break."""
    o, b = ev.origin_bar, ev.bar
    ob_low, ob_high, _ = _entry_zone(ev, d, p, low_arr, high_arr, ctx)
    o_m1 = at - (b - o) * _ratio(p.ltf)  # M1 index of the leg origin, approx.
    look = slice(max(o_m1 - p.sweep_minutes, 0), max(o_m1 - 2, 0))
    if d == 1:
        ext = hi[o:b + 1].max()
        rng = ext - ev.origin_price
        if rng <= 0:
            return None
        fib = ext - p.entry_fib * rng
        if p.entry_mode == "fib":
            entry = fib
        elif p.entry_mode == "ob_near":
            entry = ob_high
        elif p.entry_mode == "shallow":
            entry = max(fib, ob_high)
        else:
            f_hi, f_lo = ext - p.fib_lo * rng, ext - p.fib_hi * rng
            top, bot = min(f_hi, ob_high), max(f_lo, ob_low)
            entry = top if top > bot else (ob_low + ob_high) / 2
        ob_stop = p.entry_mode in ("ob_near", "shallow")  # stop beyond the whole order block
        stop = (min(ev.origin_price, ob_low) if ob_stop else ev.origin_price) - buffer
        stop -= p.stop_pad * max(entry - stop, 0)
        if entry <= stop:
            return None
        target = ext + p.tp_ext * rng if p.target_mode == "fib_ext" else entry + p.rr * (entry - stop)
        prior = low_arr[look]
        sweep = bool(prior.size) and ev.origin_price < prior.min()
        swept = float(prior.min()) if prior.size else None
    else:
        ext = lo[o:b + 1].min()
        rng = ev.origin_price - ext
        if rng <= 0:
            return None
        fib = ext + p.entry_fib * rng
        if p.entry_mode == "fib":
            entry = fib
        elif p.entry_mode == "ob_near":
            entry = ob_low
        elif p.entry_mode == "shallow":
            entry = min(fib, ob_low)
        else:
            f_lo, f_hi = ext + p.fib_lo * rng, ext + p.fib_hi * rng
            bot, top = max(f_lo, ob_low), min(f_hi, ob_high)
            entry = bot if top > bot else (ob_low + ob_high) / 2
        ob_stop = p.entry_mode in ("ob_near", "shallow")
        stop = (max(ev.origin_price, ob_high) if ob_stop else ev.origin_price) + buffer
        stop += p.stop_pad * max(stop - entry, 0)
        if entry >= stop:
            return None
        target = ext - p.tp_ext * rng if p.target_mode == "fib_ext" else entry - p.rr * (stop - entry)
        prior = high_arr[look]
        sweep = bool(prior.size) and ev.origin_price > prior.max()
        swept = float(prior.max()) if prior.size else None
    if p.require_sweep and not sweep:
        return None
    fib_ok = None
    if p.fib_band is not None:
        # the band of retracement [fib_band[0], fib_band[1]] of the leg, as prices
        if d == 1:
            b_hi, b_lo = ext - p.fib_band[0] * rng, ext - p.fib_band[1] * rng
        else:
            b_lo, b_hi = ext + p.fib_band[0] * rng, ext + p.fib_band[1] * rng
        fib_ok = bool(ob_low <= b_hi and ob_high >= b_lo)
        if not fib_ok:
            return None
    if ctx is not None:
        if p.max_leg_minutes is not None:
            if placed - ctx["ltf_index"][o] > pd.Timedelta(minutes=p.max_leg_minutes):
                return None
        if p.max_leg_atr is not None:
            a = ctx["atr"][b]
            if np.isfinite(a) and a > 0 and rng / a > p.max_leg_atr:
                return None
    if p.origin_in_zone is not None:
        tol = p.origin_in_zone * (z.ob_high - z.ob_low)
        if not (z.ob_low - tol <= ev.origin_price <= z.ob_high + tol):
            return None
    return Order(
        placed=placed,
        expires=_expiry(placed, p),
        direction=d,
        entry=float(entry),
        stop=float(stop),
        target=float(target),
        tag="A",
        meta={"zone_time": z.time, "zone_low": float(z.ob_low), "zone_high": float(z.ob_high),
              "sweep": bool(sweep), "kind": ev.kind, "level": float(ev.level), "origin": float(ev.origin_price),
              "ext": float(ext), "fib": float(fib), "swept_level": swept,
              "ltf_ob_low": float(ob_low), "ltf_ob_high": float(ob_high), "fib_ok": fib_ok},
    )


def _expiry(placed, p) -> pd.Timestamp:
    exp = placed + pd.Timedelta(minutes=p.order_minutes)
    if p.cancel_hour is not None:
        local = placed.tz_convert("Europe/Rome")
        cut = local.normalize() + pd.Timedelta(hours=p.cancel_hour)
        if local < cut:
            exp = min(exp, cut.tz_convert(placed.tz))
    return exp


def _ratio(tf: str) -> int:
    return int(pd.Timedelta(TIMEFRAMES[tf]) / pd.Timedelta(minutes=1))


def _np(ts):
    ts = pd.Timestamp(ts)
    return np.datetime64(ts.tz_convert("UTC").tz_localize(None) if ts.tzinfo else ts, "ns")


def _idx(tn, ts):
    return int(np.searchsorted(tn, _np(ts)))


def _first(mask):
    return int(mask.argmax()) if mask.any() else None
