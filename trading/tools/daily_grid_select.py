import itertools, pandas as pd, numpy as np
O = pd.read_pickle("/tmp/grid/orders.pkl")
O["rome"] = O.placed.dt.tz_convert("Europe/Rome")
O["day"] = O.rome.dt.date
O["mins"] = O.rome.dt.hour * 60 + O.rome.dt.minute
O = O.sort_values("placed").reset_index(drop=True)
def seq(df, cap):
    R, busy, cnt, days = [], None, {}, []
    pl = df.placed.values; et = df.exit_time.values; rr = df.R.values; dd = df.day.values; rs = df.reason.values
    busy = np.datetime64("1970-01-01")
    for i in range(len(df)):
        if cnt.get(dd[i], 0) >= cap or pl[i] < busy or rs[i] == "nofill": continue
        cnt[dd[i]] = cnt.get(dd[i], 0) + 1; busy = et[i]; R.append(rr[i]); days.append(dd[i])
    return np.array(R), days
wins = {"08-12": (480, 720), "08-14": (480, 840), "08-1730": (480, 1050), "07-1730": (420, 1050)}
bias = {"none": [], "m15": ["bias_m15"], "h1": ["bias_h1"], "h4": ["bias_h4"], "h1h4": ["bias_h1", "bias_h4"], "m15h1": ["bias_m15", "bias_h1"]}
zs = {"all": None, "noM15": ("M45", "H1"), "H1": ("H1",)}
rows = []
for (ltf, fib, tp), g in O.groupby(["ltf", O.fib.fillna(-1), "tp"]):
    for (wn, (a, b)), (bn, bc), bos, (zn, zt), mrr in itertools.product(wins.items(), bias.items(), [False, True], zs.items(), [1.0, 1.5, 2.0, 3.0]):
        f = g[(g.mins >= a) & (g.mins < b) & (g.planned_rr >= mrr)]
        for c in bc: f = f[f[c] == f.dir]
        if bos: f = f[f.has_bos]
        if zt: f = f[f.htf_tf.isin(zt)]
        for cap in (1, 2, 3):
            r = dict(ltf=ltf, fib=fib, tp=tp, win=wn, bias=bn, bos=bos, zones=zn, min_rr=mrr, cap=cap)
            for per, lo, hi in [("24", "2024-01-01", "2025-01-01"), ("25", "2025-01-01", "2025-11-01"), ("nov", "2026-11-01", "2026-12-01")]:
                s = f[(f.placed >= pd.Timestamp(lo, tz="UTC")) & (f.placed < pd.Timestamp(hi, tz="UTC"))]
                x, _ = seq(s, cap)
                r[per + "_n"] = len(x); r[per + "_avg"] = x.mean() if len(x) else np.nan; r[per + "_R"] = x.sum()
                r[per + "_win"] = (x > 0).mean() if len(x) else np.nan
            rows.append(r)
G = pd.DataFrame(rows); G.to_pickle("/tmp/grid/grid.pkl")
print(len(G))
