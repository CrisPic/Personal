"""Structural-range market structure, as the Phantom Trading slides define it.

The older `structure.find_breaks` flags a CHoCH whenever price closes through
the latest swing of any size. That fires on every pullback inside a trend. Here
the market is always inside one structural range and only its edges count:

* Bull range = [protected low, range high]. The range high is the top of the
  current impulse. It becomes a real (locked) high only once a valid pullback
  forms off it: at least `min_pullback` candles that do not make a new high,
  not counting the swing candle. Before that, new highs just extend the impulse.
* BOS: a close above the locked range high. The new protected low (the higher
  low) is the lowest low of the pullback. A close above an unlocked high is not
  a BOS; the impulse just continues.
* CHoCH: a close below the protected low. Highs and lows inside the range are
  internal and never trigger anything.
* Hard close (`hard_close=True`): after the close beyond the level, a candle in
  the break direction must open beyond it (it can be the same candle). If a
  candle closes back inside first, the break is cancelled (a fakeout).
* Wicks set the levels; only closes break them.

Bear ranges are the mirror image. Everything is computed bar by bar with no
lookahead: an event is known at the close of its confirming candle.

Events are `structure.Break` objects, so strategies can use either module.
The first break that sets a trend is returned with kind "INIT" (not a CHoCH:
there was no range to change).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .structure import Break


def find_range_breaks(df: pd.DataFrame, min_pullback: int = 2, hard_close: bool = True,
                      ob_lookback: int = 5, warmup: int = 5) -> list[Break]:
    o, h, l, c = (df[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    idx = df.index
    m = min(len(idx), 200)
    step = pd.Series(idx[1:m] - idx[:m - 1]).mode().iloc[0] if m > 1 else pd.Timedelta(minutes=1)
    n = len(c)
    events: list[Break] = []
    if n <= warmup:
        return events

    # Work in "signed" prices so one code path handles both trends:
    # for a bear range every price is negated and highs/lows swap.
    def sp(i, d):  # signed (open, high, low, close) of bar i
        if d == 1:
            return o[i], h[i], l[i], c[i]
        return -o[i], -l[i], -h[i], -c[i]

    trend = 0
    # bootstrap: the range of the first `warmup` candles
    top, top_bar = float(h[:warmup].max()), int(np.argmax(h[:warmup]))
    bot, bot_bar = float(l[:warmup].min()), int(np.argmin(l[:warmup]))
    # state in signed space of the current trend
    prot = prot_bar = None  # protected low (signed)
    ext = ext_bar = None  # impulse extreme / range high (signed)
    locked = False
    pb = pb_bar = None  # lowest signed low since ext (the pullback)
    pending = None  # (direction, kind, level signed for that direction, origin_bar, new_prot, new_prot_bar)

    def emit(i, d, kind, level, origin_bar):
        # level/origin in real prices; order block = last opposite candle at or before the origin
        ob = origin_bar
        for k in range(origin_bar, max(origin_bar - ob_lookback, 0) - 1, -1):
            if (d == 1 and c[k] < o[k]) or (d == -1 and c[k] > o[k]):
                ob = k
                break
        if d == 1:
            lo, hi = min(l[ob], l[origin_bar]), h[ob]
            origin_price = l[origin_bar]
        else:
            lo, hi = l[ob], max(h[ob], h[origin_bar])
            origin_price = h[origin_bar]
        events.append(Break(bar=i, time=idx[i], known_at=idx[i] + step, direction=d, kind=kind,
                            level=float(level), origin_bar=int(origin_bar), origin_price=float(origin_price),
                            ob_bar=int(ob), ob_low=float(lo), ob_high=float(hi)))

    def real(x, d):
        return x if d == 1 else -x

    def reset(new_d, new_prot, new_prot_bar, i):
        """Start a fresh impulse after a break: protected level set, extreme = best high since it."""
        nonlocal prot, prot_bar, ext, ext_bar, locked, pb, pb_bar
        prot, prot_bar = new_prot, new_prot_bar
        highs = [sp(k, new_d)[1] for k in range(new_prot_bar, i + 1)]
        j = new_prot_bar + int(np.argmax(highs))
        ext, ext_bar = highs[j - new_prot_bar], j
        locked, pb, pb_bar = False, None, None

    def hard_ok(i, d, lvl):
        """Candle i, seen from direction d, opens beyond lvl and closes in direction d."""
        so, _, _, sc = sp(i, d)
        return so > lvl and sc > so

    for i in range(warmup, n):
        if trend == 0:
            if c[i] > top:
                d, lvl = 1, top
                origin = bot_bar + int(np.argmin(l[bot_bar:i + 1]))
            elif c[i] < bot:
                d, lvl = -1, bot
                origin = top_bar + int(np.argmax(h[top_bar:i + 1]))
            else:
                if h[i] > top:
                    top, top_bar = h[i], i
                if l[i] < bot:
                    bot, bot_bar = l[i], i
                continue
            emit(i, d, "INIT", lvl, origin)
            trend = d
            reset(d, sp(origin, d)[2], origin, i)
            continue

        d = trend
        so, sh_, sl_, sc = sp(i, d)

        if pending is not None:
            bd, kind, lvl, origin, nprot, nprot_bar = pending
            bo, _, _, bc = sp(i, bd)
            if bc < lvl:  # closed back inside: a fakeout, the break is cancelled
                pending = None
            elif hard_ok(i, bd, lvl):
                pending = None
                emit(i, bd, kind, real(lvl, bd), origin)
                trend = bd
                reset(bd, nprot, nprot_bar, i)
                continue
            else:
                continue  # still waiting for the hard-close candle

        # CHoCH: a close through the protected level
        if sc < prot:
            nd = -d
            lvl = -prot  # the protected level, signed for the new direction
            origin = ext_bar  # the new leg starts at the range extreme
            nprot, nprot_bar = -ext, ext_bar  # the range extreme becomes the new protected level
            if not hard_close or hard_ok(i, nd, lvl):
                emit(i, nd, "CHoCH", real(lvl, nd), origin)
                trend = nd
                reset(nd, nprot, nprot_bar, i)
            else:
                pending = (nd, "CHoCH", lvl, origin, nprot, nprot_bar)
            continue

        # BOS: a close beyond a locked range high
        if locked and sc > ext:
            origin = pb_bar  # the higher low becomes the new protected level
            if not hard_close or hard_ok(i, d, ext):
                emit(i, d, "BOS", real(ext, d), origin)
                reset(d, pb, pb_bar, i)
            else:
                pending = (d, "BOS", ext, origin, pb, pb_bar)
            continue

        # no event: track the impulse and the pullback
        if sh_ > ext and not locked:
            ext, ext_bar = sh_, i
            pb, pb_bar = None, None
            continue
        if pb is None or sl_ < pb:
            pb, pb_bar = sl_, i
        if not locked and i - ext_bar >= min_pullback:
            locked = True
    return events
