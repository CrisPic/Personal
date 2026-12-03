"""Make a review page of every setup the code finds, for Cristian to label.

    python -m tradekit.review US30 --start 2026-11-16 --end 2026-11-20
    python -m tradekit.review EURUSD --start 2025-03-03 --end 2025-03-07 --poi M15,H1

Each setup lists why the code took it (H4/H1 trend, the zone, premium/discount,
sweep, the CoC and the order) and shows H1, M15 and M1 charts.

For each candidate the page shows the M1 chart up to the moment the order
would be placed (nothing after it, so no hindsight), the zone it reacted
from, the broken level and the planned entry / stop / target. Mark each one
Take or Skip and press "Download labels": that saves a CSV to send back.
The outcome of each candidate is in the CSV next to the page, not on the page.
Times on the page are Italian time.
"""
from __future__ import annotations

import argparse
import html
import json
import sys
from dataclasses import replace
from pathlib import Path

import pandas as pd

from .backtest import RESULTS, costs_for
from .data.instruments import get_instrument
from .data.resample import TIMEFRAMES, resample
from .data.store import load_m1
from .engine import simulate
from .strategies import smc
from .structure import breaks_frame, find_breaks

W, H, PAD = 760, 300, 40


def candidates(name: str, start: str, end: str, pois: list[str], p: smc.SMCParams):
    inst = get_instrument(name)
    lo = (pd.Timestamp(start) - pd.Timedelta(days=12)).strftime("%Y-%m-%d")
    hi = (pd.Timestamp(end) + pd.Timedelta(days=2)).strftime("%Y-%m-%d")
    m1 = load_m1(name, lo, hi)
    s, e = pd.Timestamp(start, tz="Europe/Rome"), pd.Timestamp(end, tz="Europe/Rome") + pd.Timedelta(days=1)
    orders = []
    for tf in pois:
        for o in smc.generate(m1, inst, replace(p, poi_tf=tf)):
            if s <= o.placed < e:
                o.meta["poi_tf"] = tf
                orders.append(o)
    # same setup found from two zone timeframes: keep one
    seen, uniq = set(), []
    for o in sorted(orders, key=lambda o: o.placed):
        k = (o.placed, o.direction, round(o.entry, 5))
        if k not in seen:
            seen.add(k)
            uniq.append(o)
    outcome = {}
    for o in uniq:
        tr = simulate(m1, [o], costs_for(inst))
        outcome[id(o)] = (tr.reason.iloc[0], round(float(tr.R.iloc[0]), 2)) if not tr.empty else ("not filled", 0.0)
    return m1, uniq, outcome


def svg(m1: pd.DataFrame, o, minutes: int = 120) -> str:
    end = o.placed
    bars = m1[(m1.index >= end - pd.Timedelta(minutes=minutes)) & (m1.index < end)]
    if bars.empty:
        return "<p>no data</p>"
    levels = [o.entry, o.stop, o.target, o.meta["level"]]
    top = max(bars.high.max(), *levels)
    bot = min(bars.low.min(), *levels)
    span = (top - bot) or 1
    y = lambda v: PAD / 2 + (top - v) / span * (H - PAD)
    n = len(bars)
    cw = (W - 70) / max(n, 1)
    parts = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img">']
    zl, zh = o.meta["zone_low"], o.meta["zone_high"]
    z1, z2 = max(min(y(zh), H - PAD / 2), PAD / 2), max(min(y(zl), H - PAD / 2), PAD / 2)
    if z2 - z1 > 1:  # the zone, clipped to the chart; it may sit off-screen
        parts.append(f'<rect x="0" y="{z1:.1f}" width="{W-70}" height="{z2-z1:.1f}" class="zone"/>')
    for i, (t, r) in enumerate(bars.iterrows()):
        x = i * cw + cw / 2
        up = r.close >= r.open
        parts.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{y(r.high):.1f}" y2="{y(r.low):.1f}" class="wick"/>')
        b1, b2 = y(max(r.open, r.close)), y(min(r.open, r.close))
        parts.append(f'<rect x="{x-cw*0.35:.1f}" y="{b1:.1f}" width="{cw*0.7:.1f}" height="{max(b2-b1,0.8):.1f}" class="{"up" if up else "dn"}"/>')
    for v, cls, lab in ((o.meta["level"], "lvl", "CoC"), (o.entry, "ent", "entry"), (o.stop, "stp", "stop"), (o.target, "tgt", "target")):
        parts.append(f'<line x1="0" x2="{W-70}" y1="{y(v):.1f}" y2="{y(v):.1f}" class="{cls}"/>')
        parts.append(f'<text x="{W-66}" y="{y(v)+4:.1f}" class="{cls}t">{lab} {v:.5g}</text>')
    t0 = bars.index[0].tz_convert("Europe/Rome").strftime("%H:%M")
    parts.append(f'<text x="2" y="{H-4}" class="ax">{t0}</text><text x="{W-110}" y="{H-4}" class="ax">order {end.tz_convert("Europe/Rome"):%H:%M}</text>')
    parts.append("</svg>")
    return "".join(parts)


def htf_svg(bars: pd.DataFrame, o, label: str, breaks: pd.DataFrame | None = None) -> str:
    """Higher-timeframe candles closed by the order time, with the zone from the candle that made it.

    A candle still forming at the order time is left out: its high and low would show the future."""
    step = pd.Timedelta(TIMEFRAMES[label])
    bars = bars[bars.index + step <= o.placed]
    if bars.empty:
        return "<p>no data</p>"
    zl, zh = o.meta["zone_low"], o.meta["zone_high"]
    top, bot = max(bars.high.max(), zh, o.entry), min(bars.low.min(), zl, o.entry)
    span = (top - bot) or 1
    y = lambda v: PAD / 2 + (top - v) / span * (H - PAD)
    n = len(bars)
    cw = (W - 70) / max(n, 1)
    xi = lambda ts: int(bars.index.searchsorted(ts)) * cw
    parts = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img">']
    zx = max(xi(o.meta.get("zone_ob_time", o.meta["zone_time"])), 0)
    parts.append(f'<rect x="{zx:.1f}" y="{y(zh):.1f}" width="{W-70-zx:.1f}" height="{max(y(zl)-y(zh),1):.1f}" class="zone"/>')
    if breaks is not None and not breaks.empty:  # structure breaks known before the order
        for b in breaks[(breaks.known_at <= o.placed) & (breaks.time >= bars.index[0])].itertuples():
            x = xi(b.time) + cw / 2
            cls = "bup" if b.direction == 1 else "bdn"
            parts.append(f'<line x1="{max(x-6*cw,0):.1f}" x2="{x:.1f}" y1="{y(b.level):.1f}" y2="{y(b.level):.1f}" class="{cls}"/>')
            parts.append(f'<text x="{max(x-6*cw,0):.1f}" y="{y(b.level)-2:.1f}" class="{cls}t">{"CHoCH" if b.kind == "CHoCH" else "BOS"}</text>')
    for i, (t, r) in enumerate(bars.iterrows()):
        x = i * cw + cw / 2
        up = r.close >= r.open
        parts.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{y(r.high):.1f}" y2="{y(r.low):.1f}" class="wick"/>')
        b1, b2 = y(max(r.open, r.close)), y(min(r.open, r.close))
        parts.append(f'<rect x="{x-cw*0.35:.1f}" y="{b1:.1f}" width="{cw*0.7:.1f}" height="{max(b2-b1,0.8):.1f}" class="{"up" if up else "dn"}"/>')
    tx = xi(o.meta["touch_time"]) if "touch_time" in o.meta else None
    if tx is not None:
        parts.append(f'<line x1="{tx:.1f}" x2="{tx:.1f}" y1="{PAD/2}" y2="{H-PAD/2}" class="lvl"/><text x="{tx+2:.1f}" y="{PAD/2+8}">touch</text>')
    parts.append(f'<line x1="0" x2="{W-70}" y1="{y(o.entry):.1f}" y2="{y(o.entry):.1f}" class="ent"/><text x="{W-66}" y="{y(o.entry)+4:.1f}" class="entt">entry</text>')
    rome = lambda ts: ts.tz_convert("Europe/Rome")
    parts.append(f'<text x="2" y="{H-4}" class="ax">{label} · {rome(bars.index[0]):%a %H:%M}</text>'
                 f'<text x="{W-130}" y="{H-4}" class="ax">order {rome(o.placed):%a %H:%M}</text></svg>')
    return "".join(parts)


def context(m1: pd.DataFrame, clock: str, swing: int = 3) -> dict:
    """H4 / H1 / M15 candles and their structure breaks, for the HTF view."""
    ctx = {}
    for tf in ("H4", "H1", "M15"):
        bars = resample(m1, tf, clock)
        br = breaks_frame(find_breaks(bars, swing))
        if not br.empty:
            br["known_at"] = br["time"] + pd.Timedelta(TIMEFRAMES[tf])
        ctx[tf] = (bars, br)
    return ctx


def _trend(br: pd.DataFrame, at) -> tuple[int, str] | None:
    if br is None or br.empty:
        return None
    k = br[br.known_at <= at]
    if k.empty:
        return None
    last = k.iloc[-1]
    return int(last.direction), f"{last.kind} {'up' if last.direction == 1 else 'down'} at {last.level:.5g} ({last.time.tz_convert('Europe/Rome'):%a %H:%M})"


def explain(o, ctx: dict) -> tuple[list[str], int]:
    """Plain-language reasons for the setup, and how many confluences line up."""
    m, d = o.meta, o.direction
    side, word = ("buy", "long") if d == 1 else ("sell", "short")
    rome = lambda ts: pd.Timestamp(ts).tz_convert("Europe/Rome")
    out, score = [], 0
    for tf in ("H4", "H1"):
        tr = _trend(ctx[tf][1], o.placed) if tf in ctx else None
        if tr is None:
            out.append(f"{tf} trend: unknown")
            continue
        ok = tr[0] == d
        score += ok
        out.append(f"{'✓' if ok else '✗'} {tf} trend {'agrees' if ok else 'against'}: last break {tr[1]}")
    zt = m.get("zone_ob_time", m["zone_time"])
    age = (o.placed - pd.Timestamp(zt)).total_seconds() / 3600
    out.append(f"· Zone: {m['poi_tf']} {side} order block {m['zone_low']:.5g}–{m['zone_high']:.5g}, from the candle at "
               f"{rome(zt):%a %H:%M} ({age:.0f} h before the order), left by a {m.get('zone_kind', '?')} "
               f"through {m.get('zone_level', float('nan')):.5g}")
    if "touch_time" in m:
        out.append(f"· Price first came back into the zone {rome(m['touch_time']):%a %H:%M}")
    h1 = ctx.get("H1", (None, None))[0]
    if h1 is not None:
        day = h1[(h1.index + pd.Timedelta(hours=1) <= o.placed) & (h1.index >= o.placed - pd.Timedelta(hours=24))]
        if not day.empty:
            hi, lo = day.high.max(), day.low.min()
            pos = (o.entry - lo) / ((hi - lo) or 1)
            ok = pos < 0.5 if d == 1 else pos > 0.5
            score += ok
            out.append(f"{'✓' if ok else '✗'} Entry sits at {pos:.0%} of the last 24 h range "
                       f"({'discount' if pos < 0.5 else 'premium'}; a {word} wants {'discount' if d == 1 else 'premium'})")
    if m["sweep"]:
        score += 1
        out.append(f"✓ Liquidity sweep: the leg's {'low' if d == 1 else 'high'} {m['origin']:.5g} took out the "
                   f"{'low' if d == 1 else 'high'} of the hour before ({m['swept_level']:.5g})" if m.get("swept_level") is not None
                   else "✓ Liquidity sweep before the leg")
    else:
        out.append("✗ No liquidity sweep before the leg")
    ltf = m.get("ltf", "M1")
    bt = f" at {rome(m['break_time']):%H:%M}" if "break_time" in m else ""
    ot = f" (made at {rome(m['origin_time']):%H:%M})" if "origin_time" in m else ""
    leg = abs(m.get("ext", o.entry) - m["origin"])
    out.append(f"· CoC: a {ltf} candle closed {'above' if d == 1 else 'below'} the swing at {m['level']:.5g}{bt}. "
               f"The leg runs from {m['origin']:.5g}{ot} to {m.get('ext', float('nan')):.5g}, {leg:.4g} long")
    risk, rr = abs(o.entry - o.stop), abs(o.target - o.entry) / abs(o.entry - o.stop)
    out.append(f"· Order: {side} limit {o.entry:.5g} (fib {m.get('fib', float('nan')):.5g}, {ltf} OB "
               f"{m.get('ltf_ob_low', float('nan')):.5g}–{m.get('ltf_ob_high', float('nan')):.5g}), stop {o.stop:.5g} "
               f"(risk {risk:.4g}), target {o.target:.5g} (−0.5 extension), RR {rr:.1f}")
    return out, score


def page(name, m1, orders, ctx: dict | None = None) -> str:
    if ctx is None:
        ctx = context(m1, get_instrument(name).chart_clock)
    cards = []
    for i, o in enumerate(orders):
        when = o.placed.tz_convert("Europe/Rome")
        rr = abs(o.target - o.entry) / abs(o.entry - o.stop)
        why, score = explain(o, ctx)
        (h1, h1b), (m15, m15b) = ctx["H1"], ctx["M15"]
        h1_chart = htf_svg(h1[h1.index >= o.placed - pd.Timedelta(days=3)], o, "H1", h1b)
        m15_chart = htf_svg(m15[m15.index >= o.placed - pd.Timedelta(hours=16)], o, "M15", m15b)
        cards.append(f"""
<section class="card" id="c{i}">
  <h2>#{i+1} · {when:%a %d %b %H:%M} · {"LONG" if o.direction == 1 else "SHORT"}</h2>
  <p class="meta">{o.meta['poi_tf']} zone {o.meta['zone_low']:.5g}–{o.meta['zone_high']:.5g} · sweep {"yes" if o.meta['sweep'] else "no"} · risk {abs(o.entry-o.stop):.4g} · RR {rr:.1f} · confluences {score}/4</p>
  <ul class="why">{''.join(f"<li>{html.escape(x)}</li>" for x in why)}</ul>
  <details open><summary>H1 · last 3 days</summary>{h1_chart}</details>
  <details open><summary>M15 · last 16 hours</summary>{m15_chart}</details>
  <details open><summary>M1 · last 2 hours (entry)</summary>{svg(m1, o)}</details>
  <div class="pick">
    <label><input type="radio" name="c{i}" value="take"> Take</label>
    <label><input type="radio" name="c{i}" value="skip"> Skip</label>
    <input type="text" name="n{i}" placeholder="why (optional)">
  </div>
</section>""")
    rows = [{"id": i + 1, "placed": o.placed.isoformat(), "direction": o.direction, "entry": o.entry, "stop": o.stop} for i, o in enumerate(orders)]
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(name)} setup review</title>
<style>
:root{{--bg:#fafaf7;--fg:#1d1d1b;--mut:#6b6b66;--card:#fff;--line:#e3e2dc;--up:#2f8f5b;--dn:#c2453d;--zone:rgba(120,120,200,.15)}}
@media (prefers-color-scheme:dark){{:root{{--bg:#151513;--fg:#ecebe6;--mut:#9a9a93;--card:#1e1e1b;--line:#33332f;--zone:rgba(140,140,230,.18)}}}}
body{{background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif;margin:0;padding:16px;max-width:820px;margin:auto}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:14px 0}}
h1{{font-size:20px}} h2{{font-size:16px;margin:0 0 4px}} .meta{{color:var(--mut);margin:0 0 6px;font-size:13px}}
.zone{{fill:var(--zone)}} .wick{{stroke:var(--mut);stroke-width:1}} .up{{fill:var(--up)}} .dn{{fill:var(--dn)}}
.lvl{{stroke:var(--mut);stroke-dasharray:4 3}} .ent{{stroke:#2a6fdb}} .stp{{stroke:var(--dn)}} .tgt{{stroke:var(--up)}}
text{{font-size:10px;fill:var(--mut)}} .entt{{fill:#2a6fdb}} .stpt{{fill:var(--dn)}} .tgtt{{fill:var(--up)}}
.why{{margin:4px 0 8px;padding-left:0;list-style:none;font-size:13px}} .why li{{margin:2px 0}} summary{{font-size:13px;color:var(--mut);cursor:pointer}}
.bup{{stroke:var(--up);stroke-dasharray:2 2}} .bdn{{stroke:var(--dn);stroke-dasharray:2 2}} .bupt{{fill:var(--up)}} .bdnt{{fill:var(--dn)}}
.pick{{display:flex;gap:14px;align-items:center;flex-wrap:wrap}} .pick input[type=text]{{flex:1;min-width:160px;padding:4px 6px}}
button{{position:sticky;bottom:12px;padding:10px 16px;font-size:15px;border-radius:8px;border:0;background:#2a6fdb;color:#fff}}
</style></head><body>
<h1>{html.escape(name)}: {len(orders)} setups the code found</h1>
<p class="meta">For each setup: why the code took it (✓ agrees, ✗ against), then H1, M15 and M1 charts. The shaded box is the zone, dashed lines are structure breaks. Each chart stops when the order would be placed. Mark Take if you would have placed this order, Skip if not. Italian time.</p>
{''.join(cards)}
<button onclick="dl()">Download labels</button>
<script>
const rows={json.dumps(rows)};
function dl(){{let out="id,placed,direction,entry,stop,label,note\\n";
 rows.forEach((r,i)=>{{const c=document.querySelector('input[name=c'+i+']:checked');const n=document.querySelector('input[name=n'+i+']').value.replace(/[",\\n]/g,' ');
 out+=[r.id,r.placed,r.direction,r.entry,r.stop,c?c.value:"",n].join(",")+"\\n"}});
 const a=document.createElement("a");a.href=URL.createObjectURL(new Blob([out],{{type:"text/csv"}}));a.download="{name}_labels.csv";a.click()}}
</script></body></html>"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tradekit.review")
    ap.add_argument("instrument")
    ap.add_argument("--start", required=True, help="first day, YYYY-MM-DD (Italian time)")
    ap.add_argument("--end", required=True, help="last day, YYYY-MM-DD")
    ap.add_argument("--poi", default="M15,H1", help="zone timeframes, comma-separated")
    ap.add_argument("--swing", type=int, default=3, help="M1 swing size for the CoC")
    ap.add_argument("--sweep", action="store_true", help="only setups with a liquidity sweep")
    ap.add_argument("--preset", choices=["v1", "v2", "phantom", "phantom_m5"], default="v1",
                    help="v2: rules after the 23-27 Nov labels; phantom: structural-range CoC (see --ltf)")
    ap.add_argument("--ltf", default="M5", help="phantom: CoC timeframe (M5 or M1)")
    ap.add_argument("--session", default=None, help="phantom: session hours, e.g. 7-15")
    ap.add_argument("--bias", action="store_true", help="phantom: only trade with the 4H range bias")
    ap.add_argument("--hard-close", action="store_true", help="phantom: require a hard close")
    ap.add_argument("--fib", action="store_true", help="phantom: require the zone in the 0.5-0.79 Fib band")
    ap.add_argument("--any-zone", action="store_true", help="phantom: drop the leg-origin-in-zone rule")
    ap.add_argument("--out", default=str(RESULTS / "review"))
    a = ap.parse_args(argv)
    if a.preset == "phantom_m5":
        p = smc.phantom_m5(use_bias=a.bias)
    elif a.preset == "phantom":
        kw = dict(ltf=a.ltf, use_bias=a.bias, hard_close=a.hard_close,
                  fib_band=(0.5, 0.79) if a.fib else None)
        if a.session:
            kw["session"] = tuple(int(x) for x in a.session.split("-"))
        if a.any_zone:
            kw["origin_in_zone"] = None
        p = smc.phantom(**kw)
    else:
        p = (smc.cristian_v2(require_sweep=a.sweep) if a.preset == "v2"
             else smc.cristian(require_sweep=a.sweep, swing_n_ltf=a.swing))
    m1, orders, outcome = candidates(a.instrument, a.start, a.end, a.poi.split(","), p)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{a.instrument}_{a.start}_{a.end}"
    ctx = context(m1, get_instrument(a.instrument).chart_clock)
    (out / f"{stem}.html").write_text(page(a.instrument, m1, orders, ctx), encoding="utf-8")
    pd.DataFrame([{"id": i + 1, "placed": o.placed, "direction": o.direction, "entry": o.entry, "stop": o.stop,
                   "target": o.target, "poi_tf": o.meta["poi_tf"], "sweep": o.meta["sweep"],
                   "outcome": outcome[id(o)][0], "R": outcome[id(o)][1]} for i, o in enumerate(orders)]
                 ).to_csv(out / f"{stem}_outcomes.csv", index=False)
    print(f"{len(orders)} candidates -> {out / (stem + '.html')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
