import sys, pickle, itertools, pandas as pd, numpy as np
sys.path.insert(0, "/home/user/Personal/trading")
from tradekit.data.store import load_m1
from tradekit.data.instruments import get_instrument as get
from tradekit.strategies.daily_poi import DailyParams, generate
from tradekit.engine import Costs, simulate
from multiprocessing import Pool
inst = get("US30")
costs = Costs(commission=inst.commission_pips * inst.pip, stop_slippage=0.2 * inst.pip)
M = {}
def load():
    global M
    M = {"h": load_m1("US30", "2023-11-01", "2025-11-01"), "n": load_m1("US30", "2026-09-01", "2026-12-01")}
def job(cfg):
    ltf, fib, tp = cfg
    out = []
    for per, m1, st in [("h", M["h"], "2024-01-01"), ("n", M["n"], "2026-11-01")]:
        p = DailyParams(ltf=ltf, entry_fib=fib, tp_ext=tp, min_rr=0.0, sessions=((7, 0, 17, 30),), max_risk_frac=0.9)
        for o in generate(m1, inst, p):
            if o.placed < pd.Timestamp(st, tz="UTC"): continue
            t = simulate(m1, [o], costs)
            r = dict(per=per, ltf=ltf, fib=fib, tp=tp, placed=o.placed, dir=o.direction, entry=o.entry, stop=o.stop, target=o.target, **{k: o.meta[k] for k in ("planned_rr","htf_tf","zone_age_h","bias_m15","bias_h1","bias_h4","has_bos","leg","spread")})
            if len(t):
                x = t.iloc[0]; r.update(entry_time=x.entry_time, exit_time=x.exit_time, reason=x.reason, R=x.R)
            else:
                r.update(reason="nofill")
            out.append(r)
    return pd.DataFrame(out)
if __name__ == "__main__":
    cfgs = list(itertools.product(["M1","M2","M3","M5"], [None, 0.5, 0.618, 0.705], [0.0, 0.27, 0.5, 1.0]))
    with Pool(4, initializer=load) as pool:
        dfs = pool.map(job, cfgs)
    pd.concat(dfs).to_pickle("/tmp/grid/orders.pkl")
    print("done", sum(len(d) for d in dfs))
