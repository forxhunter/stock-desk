"""Overnight gap (隔夜跳空): the open of a session against the previous close, set against the stock's own history.

Notation for session t: O, H, L, C. Everything is causal: the history uses sessions before t only.

  gap(t)   = O(t) / C(t-1) - 1      everything between two regular sessions: after-hours, the night session, pre-market
  day(t)   = C(t) / O(t) - 1        what the regular session did after the open (so far, while it is still open)
  rank     = share of the earlier |gap| (the last ``years`` years) that were smaller than |gap(t)|
  notable  = rank >= ``rank`` (default 0.8: larger than four in five of this stock's own gaps) and |gap(t)| >= ``min_pct`` %
             (default 1 %, so that a cash-like fund that never moves does not count)
  alike    = earlier sessions with a gap on the same side and |gap| >= ``alike`` x |gap(t)| (default 0.75)
  reversed = day(s) has the opposite sign of gap(s)
  filled   = the session traded back to the previous close: L(s) <= C(s-1) after a gap up, H(s) >= C(s-1) after a gap down

What the count is for: a large gap says how unusual the overnight move is for this stock; it does not say which
way the session goes. On 104 liquid US stocks, 2015-2026 (289,628 stock-days), the session moved against the gap
in 51-53 % of the cases in every size bucket, with an average of a few tenths of a percent against a daily
spread of 3.5-4.6 %: a coin toss. The same data put 39 % of a stock's total variance between the close and the
next open. Prices are adjusted daily bars, so a dividend does not show as a gap.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

DEFAULTS: dict = {"years": 5, "rank": 0.8, "min_pct": 1.0, "alike": 0.75, "min_cases": 8, "min_history": 120}
STUDY = {"against": (0.51, 0.53), "variance_overnight": 0.39, "days": 289628}


@dataclass
class Gap:
    ok: bool = False
    date: pd.Timestamp | None = None
    prev_close: float = float("nan")
    open: float = float("nan")
    gap: float = 0.0                 # O / previous C - 1
    day: float = 0.0                 # C / O - 1 on the same session (so far, when it is still open)
    rank: float = float("nan")       # share of the stock's earlier |gap| that were smaller
    n_hist: int = 0
    typical: float = float("nan")    # median |gap| of the history
    notable: bool = False
    filled: bool = False             # this session already traded back to the previous close
    n: int = 0                       # earlier gaps alike
    day_median: float | None = None  # their median session move
    reversed: float | None = None    # share whose session moved against the gap
    fill: float | None = None        # share that traded back to the previous close within the session
    worst: float | None = None       # the session that went furthest in the direction of the gap


def params(over: dict | None = None) -> dict:
    p = dict(DEFAULTS)
    p.update({k: v for k, v in (over or {}).items() if k in DEFAULTS and v is not None})
    return p


def state(bars: pd.DataFrame | None, over: dict | None = None) -> Gap:
    """The gap of the last session in ``bars`` against the gaps of the sessions before it."""
    p = params(over)
    if bars is None or len(bars) < int(p["min_history"]) + 2:
        return Gap()
    cut = bars.index[-1] - pd.DateOffset(years=int(p["years"]))
    b = bars[bars.index >= cut]
    o, h, lo, c = (b[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    prev = np.r_[np.nan, c[:-1]]
    with np.errstate(divide="ignore", invalid="ignore"):
        gap = o / prev - 1
        day = c / o - 1
    ok = np.isfinite(gap) & np.isfinite(day) & (prev > 0) & (o > 0)
    if not ok[-1] or ok[:-1].sum() < int(p["min_history"]):
        return Gap()
    g = float(gap[-1])
    hist = ok.copy()
    hist[-1] = False
    past = np.abs(gap[hist])
    out = Gap(ok=True, date=b.index[-1], prev_close=float(prev[-1]), open=float(o[-1]), gap=g, day=float(day[-1]),
              rank=float((past < abs(g)).mean()), n_hist=int(hist.sum()), typical=float(np.median(past)))
    out.notable = bool(out.rank >= float(p["rank"]) and abs(g) * 100 >= float(p["min_pct"]))
    up = g > 0
    out.filled = bool(lo[-1] <= prev[-1]) if up else bool(h[-1] >= prev[-1])
    if g != 0:
        alike = hist & (np.sign(gap) == np.sign(g)) & (np.abs(gap) >= float(p["alike"]) * abs(g))
        out.n = int(alike.sum())
        if out.n >= int(p["min_cases"]):
            d = day[alike]
            out.day_median = float(np.median(d))
            out.reversed = float((np.sign(d) == -np.sign(g)).mean())
            out.fill = float((lo[alike] <= prev[alike]).mean() if up else (h[alike] >= prev[alike]).mean())
            out.worst = float(d.max() if up else d.min())
    return out
