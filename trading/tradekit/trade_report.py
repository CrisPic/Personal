"""Every backtest trade, step by step, for Cristian to audit the whole process.

    python -m tradekit.trade_report US30 --start 2024-01 --end 2025-10 --preset phantom_m5

For each trade the page shows the timeline the code followed (zone, touch,
CoC leg, order, fill, exit) in Italian time, an M15 chart of what it saw when
it placed the order, and an M5 chart of how the trade then unfolded. The top of
the page has the funnel (setups found -> orders -> fills) and the results.
"""
from __future__ import annotations

import argparse
import html
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from . import stats
from .backtest import RESULTS, _end_exclusive, costs_for
from .data.instruments import get_instrument
from .data.resample import resample
from .data.store import load_m1
from .engine import simulate
from .review import PAD, H, W, htf_svg
from .strategies import smc

PRESETS = {"phantom_m5": smc.phantom_m5, "phantom": smc.phantom, "cristian_v2": smc.cristian_v2}
rome = lambda ts: pd.Timestamp(ts).tz_convert("Europe/Rome")


def fate(m1: pd.DataFrame, orders, costs) -> list[str]:
    """What happened to each order: traded, never filled, target before fill, or skipped (a trade was open)."""
    out, busy = [], None
    for o in sorted(orders, key=lambda o: o.placed):
        if busy is not None and o.placed < busy:
            out.append("skipped: a trade was already open")
            continue
        tr = simulate(m1, [o], costs)
        if tr.empty:
            w = m1[(m1.index >= o.placed) & (m1.index < o.expires)]
            L = o.direction == 1
            hit_t = (w.high >= o.target) if L else (w.low <= o.target)
            out.append("cancelled: price reached the target before the entry" if hit_t.any()
                       else "not filled before it expired (60 min or 14:00)")
        else:
            out.append("traded")
            busy = tr.exit_time.iloc[0]
    return out


def unfold_svg(m5: pd.DataFrame, r) -> str:
    """M5 candles from before the CoC leg to after the exit, with the plan and the events."""
    a = min(pd.Timestamp(r.origin_time), pd.Timestamp(r.touch_time)) - pd.Timedelta(minutes=30)
    b = pd.Timestamp(r.exit_time) + pd.Timedelta(minutes=30)
    bars = m5[(m5.index >= a) & (m5.index <= b)]
    if len(bars) > 220:  # long trade: keep the start and the end readable
        bars = m5[(m5.index >= pd.Timestamp(r.origin_time) - pd.Timedelta(minutes=30)) & (m5.index <= b)]
        if len(bars) > 220:
            bars = resample_view(bars)
    if bars.empty:
        return "<p>no data</p>"
    lv = [r.entry, r.stop, r.target, r.level, r.zone_low, r.zone_high]
    top, bot = max(bars.high.max(), r.entry, r.stop, r.target), min(bars.low.min(), r.entry, r.stop, r.target)
    span = (top - bot) or 1
    y = lambda v: PAD / 2 + (top - v) / span * (H - PAD)
    n, cw = len(bars), (W - 70) / max(len(bars), 1)
    xi = lambda ts: int(bars.index.searchsorted(pd.Timestamp(ts))) * cw + cw / 2
    p = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img">']
    z1, z2 = max(min(y(r.zone_high), H - PAD / 2), PAD / 2), max(min(y(r.zone_low), H - PAD / 2), PAD / 2)
    if z2 - z1 > 1:
        p.append(f'<rect x="0" y="{z1:.1f}" width="{W-70}" height="{z2-z1:.1f}" class="zone"/>')
    for i, (t, c) in enumerate(bars.iterrows()):
        x = i * cw + cw / 2
        p.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{y(c.high):.1f}" y2="{y(c.low):.1f}" class="wick"/>')
        b1, b2 = y(max(c.open, c.close)), y(min(c.open, c.close))
        p.append(f'<rect x="{x-cw*0.35:.1f}" y="{b1:.1f}" width="{cw*0.7:.1f}" height="{max(b2-b1,0.8):.1f}" class="{"up" if c.close >= c.open else "dn"}"/>')
    xc = xi(r.break_time)
    p.append(f'<line x1="{xi(r.origin_time):.1f}" x2="{xc:.1f}" y1="{y(r.level):.1f}" y2="{y(r.level):.1f}" class="lvl"/>'
             f'<text x="{xi(r.origin_time):.1f}" y="{y(r.level)-3:.1f}">CoC level</text>')
    p.append(f'<circle cx="{xi(r.origin_time):.1f}" cy="{y(r.origin):.1f}" r="3.5" class="org"/>')
    x0 = xi(r.placed)
    for v, cls, lab in ((r.entry, "ent", "entry"), (r.stop, "stp", "stop"), (r.target, "tgt", "target")):
        p.append(f'<line x1="{x0:.1f}" x2="{W-70}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="{cls}"/>'
                 f'<text x="{W-66}" y="{y(v)+4:.1f}" class="{cls}t">{lab}</text>')
    for ts, lab in ((r.placed, "order"), (r.entry_time, "fill"), (r.exit_time, "exit")):
        x = xi(ts)
        p.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{PAD/2}" y2="{H-PAD/2}" class="ev"/><text x="{x+2:.1f}" y="{PAD/2+8}" class="evt">{lab}</text>')
    tf = "M5" if (bars.index[1] - bars.index[0]) <= pd.Timedelta(minutes=5) else "M15"
    p.append(f'<text x="2" y="{H-4}" class="ax">{tf} · {rome(bars.index[0]):%a %d %b %H:%M}</text>'
             f'<text x="{W-160}" y="{H-4}" class="ax">{rome(bars.index[-1]):%a %d %b %H:%M}</text></svg>')
    return "".join(p)


def resample_view(bars: pd.DataFrame) -> pd.DataFrame:
    return bars.resample("15min").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()


def timeline(r) -> list[str]:
    d = r.direction
    side = "buy" if d == 1 else "sell"
    leg = abs(r.ext - r.origin)
    risk = abs(r.entry - r.stop)
    mins = int((pd.Timestamp(r.placed) - pd.Timestamp(r.origin_time)).total_seconds() // 60)
    out = [
        f"1. Zone: M15 {'demand' if d == 1 else 'supply'} {r.zone_low:.1f}–{r.zone_high:.1f}, the order block "
        f"({rome(r.zone_ob_time):%a %H:%M}) left by a {r.zone_kind} through {r.zone_level:.1f}.",
        f"2. Price came back into the zone at {rome(r.touch_time):%a %H:%M}.",
        f"3. CoC leg: from the {'low' if d == 1 else 'high'} {r.origin:.1f} at {rome(r.origin_time):%H:%M} "
        f"to {r.ext:.1f}, {leg:.1f} points. The M5 candle of {rome(r.break_time):%H:%M} closed "
        f"{'above' if d == 1 else 'below'} the protected {'high' if d == 1 else 'low'} {r.level:.1f}"
        f"{' (after taking the liquidity of the hour before)' if r.sweep else ''}.",
        f"4. Order at {rome(r.placed):%H:%M} ({mins} min after the leg began): {side} limit {r.entry:.1f} "
        f"(near edge of the M5 order block), stop {r.stop:.1f} (risk {risk:.1f}), target {r.target:.1f} "
        f"(−0.5 extension of the leg), RR {r.planned_rr:.1f}.",
        f"5. Filled at {rome(r.entry_time):%H:%M}.",
        f"6. {'Target' if r.reason == 'target' else 'Stop' if r.reason == 'stop' else 'Still open'} at "
        f"{rome(r.exit_time):%a %H:%M}: {r.R:+.2f}R.",
    ]
    return out


def equity_svg(trades: pd.DataFrame) -> str:
    eq = trades.R.cumsum().to_numpy()
    top, bot = max(eq.max(), 0), min(eq.min(), 0)
    span = (top - bot) or 1
    y = lambda v: 10 + (top - v) / span * 140
    n = len(eq)
    pts = " ".join(f"{(i+1)/n*(W-20):.1f},{y(v):.1f}" for i, v in enumerate(eq))
    return (f'<svg viewBox="0 0 {W} 160" width="100%" role="img"><line x1="0" x2="{W-20}" y1="{y(0):.1f}" y2="{y(0):.1f}" class="lvl"/>'
            f'<polyline points="0,{y(0):.1f} {pts}" fill="none" class="eq"/>'
            f'<text x="2" y="156" class="ax">equity in R, trade by trade · end {eq[-1]:+.1f}R</text></svg>')


def build(name: str, start: str, end: str, preset: str) -> tuple[str, pd.DataFrame]:
    inst = get_instrument(name)
    p = PRESETS[preset]()
    m1 = load_m1(name, start, _end_exclusive(end))
    orders = smc.generate(m1, inst, p)
    costs = costs_for(inst)
    trades = simulate(m1, orders, costs)
    fates = pd.Series(fate(m1, orders, costs)).value_counts()
    m5 = resample(m1, "M5", inst.chart_clock)
    m15 = resample(m1, "M15", inst.chart_clock)
    s = stats.summary(trades)
    cards = []
    for i, r in enumerate(trades.itertuples()):
        o = SimpleNamespace(placed=r.placed, entry=r.entry, meta={"zone_low": r.zone_low, "zone_high": r.zone_high,
                            "zone_time": r.zone_time, "zone_ob_time": r.zone_ob_time, "touch_time": r.touch_time})
        seen = htf_svg(m15[m15.index >= r.placed - pd.Timedelta(hours=16)], o, "M15")
        res = "win" if r.R > 0 else "loss"
        cards.append(f"""
<section class="card">
  <h2>#{i+1} · {rome(r.placed):%a %d %b %Y %H:%M} · {"LONG" if r.direction == 1 else "SHORT"} · <span class="{res}">{r.R:+.2f}R</span></h2>
  <ol class="why">{''.join(f"<li>{html.escape(x[3:])}</li>" for x in timeline(r))}</ol>
  <details><summary>M15 · what the code saw when it placed the order</summary>{seen}</details>
  <details open><summary>M5 · how it unfolded (dot = leg origin, dashed = CoC level)</summary>{unfold_svg(m5, r)}</details>
</section>""")
    by_month = trades.groupby(trades.placed.dt.tz_convert("Europe/Rome").dt.strftime("%Y-%m")).R.agg(["count", "sum"])
    month_rows = "".join(f"<tr><td>{k}</td><td>{int(v['count'])}</td><td>{v['sum']:+.1f}</td></tr>" for k, v in by_month.iterrows())
    fate_rows = "".join(f"<tr><td>{html.escape(k)}</td><td>{v}</td></tr>" for k, v in fates.items())
    reasons = trades.reason.value_counts().to_dict()
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{name} backtest trades</title>
<style>
:root{{--bg:#fafaf7;--fg:#1d1d1b;--mut:#6b6b66;--card:#fff;--line:#e3e2dc;--up:#2f8f5b;--dn:#c2453d;--zone:rgba(120,120,200,.15);--ac:#2a6fdb}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151513;--fg:#ecebe6;--mut:#9a9a93;--card:#1e1e1b;--line:#33332f;--zone:rgba(140,140,230,.18);--ac:#6b9cf0}}}}
body{{background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif;margin:0 auto;padding:16px;max-width:820px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:14px 0}}
h1{{font-size:20px}} h2{{font-size:16px;margin:0 0 4px}} .meta{{color:var(--mut);font-size:13px}}
.zone{{fill:var(--zone)}} .wick{{stroke:var(--mut);stroke-width:1}} .up{{fill:var(--up)}} .dn{{fill:var(--dn)}}
.lvl{{stroke:var(--mut);stroke-dasharray:4 3}} .ent{{stroke:var(--ac)}} .stp{{stroke:var(--dn)}} .tgt{{stroke:var(--up)}}
.ev{{stroke:var(--mut);stroke-width:.6;stroke-dasharray:1 3}} .org{{fill:var(--ac)}} .eq{{stroke:var(--ac);stroke-width:1.5}}
text{{font-size:10px;fill:var(--mut)}} .entt{{fill:var(--ac)}} .stpt{{fill:var(--dn)}} .tgtt{{fill:var(--up)}}
.win{{color:var(--up)}} .loss{{color:var(--dn)}} .why{{font-size:13px;padding-left:20px;margin:6px 0}} summary{{font-size:13px;color:var(--mut);cursor:pointer}}
table{{border-collapse:collapse;font-size:13px;margin:6px 0}} td,th{{border-bottom:1px solid var(--line);padding:3px 10px 3px 0;text-align:left}}
.grid{{display:flex;gap:28px;flex-wrap:wrap}}
</style></head><body>
<h1>{name} backtest: every trade, {start} to {end}</h1>
<p class="meta">Rules: preset <b>{preset}</b>. M15 zone touched → M5 change of character (close through the range's protected level), leg formed within {p.max_leg_minutes} min and at most {p.max_leg_atr} ATR → limit order at the near edge of the M5 order block (whole candle with wicks), stop beyond it, target at the −0.5 extension of the leg. Orders between {p.session[0]}:00 and {p.session[1]}:00, cancelled at {p.cancel_hour}:00 or after {p.order_minutes} min. Fills and exits on M1 with spread and commission; stop and target in the same minute counts as a stop. Italian time.</p>
<div class="card"><h2>Results</h2>
<p>{s['trades']} trades · win rate {s['win_rate']:.0%} · average {s['avg_R']:+.2f}R · total {s['total_R']:+.1f}R · max drawdown {s['max_dd_R']:.1f}R · exits {reasons}</p>
{equity_svg(trades)}
<div class="grid"><div><h2>What happened to the {len(orders)} orders</h2><table>{fate_rows}</table></div>
<div><h2>By month</h2><table><tr><th>month</th><th>trades</th><th>R</th></tr>{month_rows}</table></div></div></div>
{''.join(cards)}
</body></html>"""
    return page, trades


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tradekit.trade_report")
    ap.add_argument("instrument")
    ap.add_argument("--start", default="2024-01")
    ap.add_argument("--end", default="2025-10")
    ap.add_argument("--preset", choices=list(PRESETS), default="phantom_m5")
    ap.add_argument("--out", default=str(RESULTS / "trades"))
    a = ap.parse_args(argv)
    page, trades = build(a.instrument, a.start, a.end, a.preset)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{a.instrument}_{a.preset}_{a.start}_{a.end}_trades"
    (out / f"{stem}.html").write_text(page, encoding="utf-8")
    trades.to_csv(out / f"{stem}.csv", index=False)
    print(f"{len(trades)} trades -> {out / (stem + '.html')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
