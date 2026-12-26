# Trading toolkit: handoff

Status as of 1 Dec 2026. This is everything needed to pick the project up,
analyse it, and extend it to new instruments. Code lives in `trading/` of
`CrisPic/Personal`; the export zip (`trading_handoff_2026-12-01.zip`) adds the
data files, labels, review pages and old results that are not in git.

**Where it stands in one paragraph.** The data pipeline and backtester work.
No mechanical rule set has shown an edge yet: every Strategy A and B variant
loses after costs on 2023-01 to 2025-10 M1 data. The current work is
reverse-engineering Cristian's discretionary SMC entries on US30 by having him
label code-found setups (Take / Skip) and tuning the rules (`cristian_v2`
preset) against those labels. The open blocker is how the code defines a
change of character (CoC) and how often its entries fill.

---

## 1. Goals and constraints

| Topic | Decision |
| --- | --- |
| Scope | Research/backtesting, then alerts/screener, trade journal, finally automated execution |
| Account | Prop firm, **FTMO 2-Step** (phase 1 +10%, phase 2 +5%, 5% max daily loss, 10% max loss, 4 min trading days) |
| Instruments | EURUSD, GBPUSD, US30, BTCUSD, ETHUSD (+ GBPJPY for Strategy B) |
| Sessions | Pre-London + London, 07:00–12:00 Italian time (Europe/Rome) |
| Timeframes | H4, H1, M15, M5, M3, M2, M1; backtest on M1 |
| Platforms | cTrader (execution), TradingView (charting). His US30 markups use TradingView **FXCM** feed, chart clock UTC+2 |
| Fundamentals | None beyond a high-impact news filter (not built yet, no historical source) |
| Risk | 0.5% per trade, 1 open trade per instrument, own daily stop at −2% |
| Real money | Later, on a fresh prop account once confident |

Rules spec v0.1 (Claude Doc, agreed 21 Nov): https://claude.ai/artifact/MTa1getrSuKVK41Egq7Qmw

## 2. Strategy specs

### Strategy A: top-down SMC (the main strategy)

What Cristian actually does (from his 16–20 Nov 2026 US30 markups and ~40 labels):

1. **HTF context.** H4/H1 structure and order blocks (OB) mark points of interest (POI). Best setups come from price reaching an HTF OB, then responding on M5/M15.
2. **Liquidity sweep** into the POI is a bonus, not required.
3. **LTF change of character (CoC / CHoCH)** on M1 (sometimes M3). He enters after the CoC alone; he does **not** wait for a following BOS.
4. **Entry:** Fib drawn on the CoC leg, limit at 0.618–0.705, or at the CoC order block's body. He sometimes widens the stop.
5. **Stop** at the leg origin (fib 1.0). **Target** at the −0.5 extension (~4R). Counter-trend trades: target capped at the next M5/M15 POI.
6. **Time:** nothing new after ~12:45 Rome unless HTF-driven.

Rejections he gave (what the code still gets wrong):
- "CoC" too liberal: a pullback inside an M5 trend is not a CoC; wants Wyckoff-style structure. Code often flags the impulse candle itself, or a CoC after the real one.
- No HTF OB behind the setup, "middle of nowhere", middle of a move (wants the extreme of an M5–M15 OB).
- Lateral accumulation zones; end-of-night range into London open against a sell OB.
- Setup too large to be a CoC.

Wicks vs closes: spec says BOS/CHoCH needs a candle close. On 29 Nov he wrote "we take into consideration also the wicks". **Unanswered:** do wicks define the swing to break, or does a wick through count as the break?

Code presets (`tradekit/strategies/smc.py`):

| Preset | Zones | Trigger | Entry | Stop / target | Session (Rome) |
| --- | --- | --- | --- | --- | --- |
| `SMCParams()` default | H1 OBs, H4 bias | CHoCH then BOS | OB ∩ fib 0.618–0.786 | leg origin + 1 pip / 3R | 07–12 |
| `cristian()` | H1, no bias | CHoCH only, sweep required | fib 0.705 | leg origin / −0.5 ext | 07–15 |
| `cristian_v2()` (current) | **M15**, no bias, leg origin must sit in zone (±25%) | CHoCH only, swing n=3 | shallower of fib 0.705 and OB near edge | beyond OB / −0.5 ext | 07–12 |

### Strategy B: EMA 9/14 + Fib (FibsDontLie-based)

EMA 9/14 cross on M2 or M3 from ~06:00–07:00 to 09:00 Rome; leg in the cross direction; limit at 0.62 retracement; stop beyond leg start; target −0.28 extension; max 2 trades/day, stop after first win; chop filter (skip if >3 crosses in last 60 bars). Worked for him on GBPJPY. Code: `tradekit/strategies/ema_fib.py`, `EMAFibParams`.

## 3. Architecture

```
trading/
  config/instruments.yaml     instrument specs (the only file to touch for a new symbol, mostly)
  tradekit/
    data/                     download + store + resample
      dukascopy.py            FX / indices: bi5 BID+ASK M1 candles, spread = ask_open - bid_open
      binance.py              crypto: monthly spot kline zips, fixed spread from config
      http.py                 retrying fetch (503 back-off)
      store.py                data/market/{INST}/M1/YYYY-MM.parquet
      resample.py             M1 -> M2..D1 on the broker chart clock (NY close = midnight) or UTC
      validate.py             gaps, price range, OHLC sanity
      cli.py                  download / check / show
    structure.py              swing points, BOS/CHoCH on closes, leg origin, OB; no lookahead
    strategies/smc.py         Strategy A + presets
    strategies/ema_fib.py     Strategy B
    engine.py                 limit-order fills on M1 bid/ask, stop-first on same-bar, costs in R
    ftmo.py                   FTMO 2-Step replay from weekly start dates
    stats.py                  win rate, expectancy, PF, drawdown, streaks, by year
    backtest.py               CLI: run a strategy, write results/*.csv, print report
    sweep.py                  grid search with in/out-of-sample split (default split 2025-01-01)
    compare.py                match hand-marked setups (CSV) against code orders
    review.py                 HTML review page of code-found setups to label Take/Skip
    labels.py                 score a rule set against labelled CSVs
  tests/                      pytest: data decoding, resample, engine, no-lookahead
```

Engine assumptions worth knowing: fills on ask for longs / bid for shorts; stop and target in the same minute counts as a stop; the fill candle can stop but never take profit; orders cancel if unfilled by `expires` or if price hits target first; one position per instrument; stop slippage 0.2 pip; commission from config.

## 4. Running it

### Environment
```bash
cd trading
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt      # pandas, numpy, pyarrow, PyYAML, requests, pytest
python -m pytest -q
```
Network hosts: `datafeed.dukascopy.com`, `data.binance.vision`. The default Claude cloud env and the Mac's Cowork VM block them; downloads run in a plain terminal on Cristian's Mac (or the cloud env "crispic/personal (trading data)").

### Data download (on the Mac)
```bash
python -m tradekit.data.cli download all --start 2023-01 --end 2025-10 --workers 2
python -m tradekit.data.cli download US30 --start 2026-10 --end 2026-11   # recent weeks for labelling
python -m tradekit.data.cli check all
python -m tradekit.data.cli show US30 M15 --start 2026-11-23 --end 2026-11-24
```
Stored months are skipped on rerun; a month with failed days is not stored (rerun later). The current month is always re-downloaded. Binance publishes a month only after it ends.

### Backtests and research
```bash
python -m tradekit.backtest A all --start 2023-01 --end 2025-10
python -m tradekit.backtest A US30 --preset cristian_v2 --tag v2
python -m tradekit.backtest B GBPJPY EURUSD --tf M3
python -m tradekit.sweep A EURUSD GBPUSD --grid ltf=M1,M3,M5 rr=2,3 min_cost=0,5,10
python -m tradekit.review US30 --preset v2 --poi M15 --start 2026-11-23 --end 2026-11-27
python -m tradekit.labels labels/US30_2026-11-16_20_v2_labels.csv labels/US30_2026-11-23_27_labels.csv --instrument US30 --preset v2 --set swing_n_ltf=2
python -m tradekit.compare us30_setups_2026-11-16_20.csv --tz-offset 2
```

## 5. Where the data is

| What | Location | In zip? |
| --- | --- | --- |
| M1 market data (Parquet, ~206 MB) | Mac: `~/Desktop/Projects/personal/Personal-repo/trading/data/market/` | No. Rebuild with the download command |
| Coverage | EURUSD, GBPUSD, GBPJPY, BTCUSD, ETHUSD: 2023-01..2025-10. US30: 2023-01..2025-10 **plus** 2026-10..2026-11 (to 27 Nov 18:14 UTC). Gap Nov 2025–Sep 2026 for all | |
| First-pass backtest results (22 Nov) | Mac: `Personal-repo/trading/results/` | Yes, `results_2026-11-22/` |
| Labels (Take/Skip) | project shared folder `trading/labels/` | Yes |
| His hand-marked US30 setups | shared folder `trading/us30_setups_2026-11-16_20.csv` | Yes |
| Review pages (HTML, self-contained) | Mac: `trading_examples/review/` | Yes |
| His 16–20 Nov markups (screenshots + day notes) | Mac: `trading_examples/new/` | Yes |
| 77 older screenshots (2022, EURUSD/US30) | Mac: `trading_examples/old/` (32 MB) | No |

Note on the Mac: `Personal-repo` is an old clone (stops at PR #5). Recent runs used a fresh worktree of `origin/main` with `trading/data` symlinked to `Personal-repo/trading/data` and its venv.

## 6. File formats

**M1 Parquet** (`data/market/{INST}/M1/YYYY-MM.parquet`): index `time` (UTC, candle open), columns `open, high, low, close` (bid), `volume` (float), `spread` (price units; ask−bid at open for Dukascopy, fixed for Binance). Zero-volume filler minutes are dropped.

**Trades CSV** (`results/{A|B}[_{tag}]_{INST}_trades.csv`): `instrument, tag, direction (+1/−1), placed, entry_time, exit_time, entry, stop, target, exit, reason (stop|target|open_at_end), R (net), R_gross, planned_rr` + strategy meta (A: `zone_time, zone_low, zone_high, sweep, kind, level, origin, ext, fib, swept_level, ltf_ob_low, ltf_ob_high, zone_kind, touch_time, break_time, origin_time, ltf`; B: `leg_pips`). The 22 Nov files predate some columns.

**Sweep CSV**: `instrument, <grid params...>, sample (in|out), n, avg_R, win, pf, total_R, avg_R_gross`.

**Labels CSV** (from review pages; comma or semicolon): `id, placed (UTC ISO), direction (+1/−1), entry, stop, label (take|skip), note`. Matched to code orders by direction and time within 15 min.

**Hand-marked setups CSV** (`compare` input): `date, time_utc+2, direction, entry, stop, target, result, confirmations, file`. Prices are FXCM; Dukascopy US30 runs ~5–25 pts lower, so compare on time and structure, not price.

**Trade journal template** (`my_trades_template.csv`): `instrument, date, time_rome, direction, entry, stop, target, result, htf_poi, notes`. Not filled yet.

## 7. Results so far

| Run | Result |
| --- | --- |
| A default, 6 instruments, 2023-01..2025-10 | All negative: win 4–18%, avg −0.63R (EURUSD) to −2.5R (BTC). Costs eat 0.25–1.8R/trade on tight stops |
| B default, 4 instruments | All negative: win 8–27%, avg −0.56R (EURUSD) to −0.78R (US30) |
| Sweep (ltf M1/M3/M5, rr, min_cost) | No combo positive in and out of sample at min_cost=0. Only B ETHUSD M3 min_cost 5 positive both halves (+0.22R, 23/28 trades): too few to trust |
| `cristian` preset vs his 6 marked setups | Matched 0 of 6; backtest win 8–15%, −0.6 to −1.6R |
| `cristian_v2` on 23–27 Nov labels | Keeps 9/10 takes, drops 10/15 skips, kept takes +4.6R |
| `cristian_v2` backtest 2023-01..2025-10 | All instruments lose: win 17.9%, −0.96R (−0.49R before commission), ~30 trades/week, FTMO pass 0% |
| `cristian_v2` on both labelled weeks (16 takes / 22 skips) | Takes filled 6/16, takes +2.6R, skips kept −4.4R. `swing_n_ltf=2`: takes +5.7R, skips −3.4R, drops 12/22 skips. `stop_pad=0.3`: takes +3.4R, skips −1.5R |
| 16–20 Nov takes, outcome | Only 2 of 6 filled, both stopped (−2R). Skips: 5/7 filled, −2.4R |

Takeaway: rules that copy his drawings exist on a few weeks, but they overtrade and lose over three years. The gap is in CoC quality, HTF location, and entry fill.

## 8. Open issues and next steps

1. **CoC definition** (blocker). Get his answer on wicks; rebuild CoC as a break of the swing that created the last LL/HH on the next-higher TF (Wyckoff-style), not any M1 swing break.
2. **Entry fill rate**: 10 of 16 takes never fill. Try OB body / "whole 2 candles" entry he described, and widen stop (`stop_pad`).
3. **HTF location filter**: require the CoC to start at the extreme of an M5–M15 OB that sits inside an H1/H4 POI.
4. **Label more weeks**: pages ready for 2–6 Nov, 9–13 Nov (dossier), 16–20 Nov redo (HTF), 23–27 Nov (dossier), plus 2025 weeks (Mar/Jun/Sep). Only two weeks labelled so far.
5. **H4 trend "unknown"** on 2 review cards (no H4 break in 12-day lookback).
6. **Data**: fill the Nov 2025–Sep 2026 gap; US30 feed differs from FXCM by 5–25 pts.
7. **News filter**: no historical high-impact calendar source yet (ForexFactory feed is current week only).
8. **Later stages** (not started): alerts, risk guard + journal, cTrader execution (check FTMO's EA rules first).

## 9. Adding a new instrument

What is instrument-specific, and where:

| Item | Where | Notes |
| --- | --- | --- |
| Data source + symbol | `config/instruments.yaml` `source`, `symbol` | `dukascopy` (FX, indices, metals) or `binance` (crypto). Other sources need a new module in `tradekit/data/` returning the same frame |
| Price divisor | `divisor` | Dukascopy stores ints: 100000 for 5-digit FX, 1000 for JPY pairs and indices. Check with `show` against a broker chart |
| Pip / point size | `pip` | Drives buffers, slippage (0.2 pip), commission and the cost filter. 0.0001 FX, 0.01 JPY, 1.0 indices, 0.1 ETH, 1.0 BTC |
| Chart clock | `chart_clock` | `fx` (NY close midnight, like FTMO MT5/cTrader) for FX, indices, metals; `utc` for crypto. Wrong value shifts H4/D1 candles |
| Sanity range | `price_range` | Catches a wrong divisor |
| Spread | from ask data (Dukascopy) or `spread_pips` (Binance / no ask) | Use your broker's typical spread if the source has none |
| Commission | `commission_pips` (round trip, in pips) | Convert FTMO's per-lot fee: round-trip fee per lot / (contract size × pip); e.g. $5 on EURUSD = 5 / (100000 × 0.0001) = 0.5. FX ≈0.6–0.7, indices 0, crypto set high |
| Sessions | `SMCParams.session`, `EMAFibParams.window` (Rome hours) | Same for all instruments today; US indices may want NY open, crypto 24/7 |
| Structure sizes | `swing_n_htf`, `swing_n_ltf`, `zone_days`, `buffer_pips`, `tp_ext` | Tune per instrument with `sweep` |
| Contract specs for execution | not in code yet | Lot size, tick value, min stop, FTMO leverage, trading hours: needed for the position sizer / cTrader stage |

Steps:

1. Find the source symbol (e.g. Dukascopy `XAUUSD`, `USA500IDXUSD`, `DEUIDXEUR`; Binance `SOLUSDT`).
2. Add a block to `config/instruments.yaml`:
   ```yaml
   XAUUSD:
     source: dukascopy
     symbol: XAUUSD
     divisor: 1000
     pip: 0.1
     chart_clock: fx
     price_range: [1000, 5000]
     commission_pips: 0.5
   ```
   (Values are examples; verify divisor and range with step 4.)
3. Download one month: `python -m tradekit.data.cli download XAUUSD --start 2025-01 --end 2025-01`.
4. `check XAUUSD` and `show XAUUSD H4 ...`; compare candles and spread with your broker's chart. Fix divisor / pip / clock if off.
5. Download the full range, then `backtest A XAUUSD` and `B XAUUSD` with defaults, then `sweep` with `min_cost` to see whether costs dominate.
6. Generate review pages (`review XAUUSD --preset v2`) and label a week to see whether the rules find your setups on that market.
7. Add a test case in `tests/test_data.py` if the source format differs.

## 10. Contents of the zip

```
trading_handoff_2026-12-01/
  HANDOFF.md                         this file
  code/trading/                      snapshot of trading/ at origin/main (git archive)
  shared/                            project shared folder: labels/, us30_setups_2026-11-16_20.csv, my_trades_template.csv
  results_2026-11-22/                first-pass A/B trades + sweep_A_v1 / sweep_B_v1 (Mac)
  review_pages/                      HTML review pages + labels CSVs (Mac trading_examples/review)
  markups_2026-11-16_20/             his screenshots + day analysis notes (Mac trading_examples/new)
```
