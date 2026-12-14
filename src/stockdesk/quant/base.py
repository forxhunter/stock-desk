"""Base tracker (筑底跟踪): where a stock is between a decline and a recovery, by explicit formulas.

Notation for bar t: O, H, L, C, V; ATR = Wilder ATR(14); SMAn = n-bar average of C; V50 = 50-bar average of V.
Everything is causal (bars up to t only). Defaults are in ``DEFAULTS``.

The low of the decline    t* = the last bar in (t-60, t] with L(t*) = min L over that window          ("B")
The peak before it        P  = max H over [t*-120, t*)
The decline               drop = 1 - L(t*) / P ;  a base is only tracked when drop >= 15 % and P - L(t*) >= 4 x ATR(t*)

The structure after the low (searched bar by bar from t*+1):
  first rally     R  = the running highest H, once R - L(t*) >= 1.5 x ATR(t*)
  pull-back       the first bar whose L <= R - 1 x ATR(t*); from then on R is the NECKLINE N (颈线)
  retest low      Q  = the lowest L from that bar on, until a close above N                         ("higher low" if Q > L(t*))
  breakout        the first bar s with C(s) > N                                                      (右侧突破)

Stage on bar t:
  none      no qualifying decline
  falling   左侧·仍在下跌     t - t* < 5: a new 60-bar low within the last five bars
  stopped   止跌观察          the low has held five bars or more, but no rally-and-pull-back structure yet
  basing    筑底中            a neckline exists and has not been closed above
  right     右侧·突破颈线     a close above N has happened and no later close was at or under Q. After such a
                              close the breakout is lost (back to "basing") until a new close above N
A close under L(t*) moves t* to the new low: everything starts again, and a base that had reached
"basing" or "right" is then a FAILED base (假筑底).

True-or-false tests (真假检验). A rebound inside a downtrend looks like a base for a while. Ten measurable
differences were counted over history (``scripts/study_base.py``: 104 liquid US stocks, 2015-2026, 2,114 breakouts
from a base; "failed" = a close under L(t*) within 42 bars, which happened after 30 % of all of them).

Four of them separated the bases that failed from those that held, in both halves of the sample and in every
year. These are the CORE tests and the only ones that count towards the grade:
  time      t - t* >= 10                                   failed 24 % when true, 39 % when not (a V-shaped bounce
                                                           of a few days is a rebound, not a base)
  retrace   (C - L(t*)) / (P - L(t*)) >= 0.382             20 % / 37 %   the rebound took back more than a dead-cat
                                                           share of the decline; the strongest single test, and it
                                                           still holds among bases equally far above their low
  supply    share of the last 120 bars' volume traded above C <= 50 %     (typical price (H+L+C)/3 per bar)
                                                           23 % / 34 %   holders above the price are under water and
                                                           sell into a rally
  trend     C > SMA200, or SMA50 higher than 10 bars ago   24 % / 34 %   a base inside a rising long trend
Grade (评级) of a base from the number of core tests that hold (figures: see ``STUDY``):
  solid  3 or 4        "较可靠"
  weak   0, 1 or 2     "证据不足"
Bases with exactly 2 were a grade of their own ("证据一半") until 2026-12-11; they failed 27 % of the time (n = 312),
between the two, and were folded into weak, which moved its failure rate from 38 % to 35 %.
The weak grade is not a verdict: 65 % of the weak breakouts held their low, and of the breakouts that held and
were up 20 % or more 63 bars later, 55 % had been graded weak (62 % of all breakouts are). The grade shifts the
odds of the low being broken again; it must not be used to skip a breakout, and every breakout is alerted
whatever its grade. Re-check of 2026-12 with the thresholds unchanged, on the 424 breakouts from 2024-12 on:
solid failed 22 %, weak 38 % (before that: 20 % / 35 %); "time" and "retrace" kept a clear gap (15 and 20
points), "supply" and "trend" kept their 10 points but two years are too few to tell that from chance.
"risk" in ``STUDY`` is C - L(t*) on the breakout bar. One solid base in five still failed, and the solid
grade failed less often than the weak one in each of the twelve years. Two cautions: part of the gap is
mechanical (a base that has already risen far is further from its low), and the thresholds were chosen on
this same sample, which holds today's large companies only (those that went under are missing). The grade
is a count of the past, not a forecast, and it says nothing about how far a base that holds will rise: the
median 63-bar change was +6 % for solid bases against +3 % for weak ones.

Six more are textbook confirmations. In the same count they did NOT separate failures from successes (the
failure rate was within 3 points either way, except "market"), so they are shown for reference only and
never decide the grade:
  retest    Q > L(t*) and the 3 bars around Q traded less than 0.9 x the 3 bars around t*        30 % / 29 %
  volume    V(s) >= 1.3 x V50(s) on the breakout bar s                                           29 % / 30 %
  accum     sum of V on up days / sum on down days since t* >= 1.2                               30 % / 28 %
  diverge   RSI14(Q bar) > RSI14(t*)                                                             30 % / 30 %
  rs        C / benchmark higher than at t*                                                      30 % / 27 %
  market    benchmark C > its SMA50, or its 20-bar closing low at least 5 bars old               29 % / 38 % (n = 205;
            the difference disappears among bases equally far above their low)
  tline     C above the short downtrend line: the line through the last two swing highs (a high that is the
            highest of the 3 bars on each side, confirmed before the bar judged) when the later one is lower;
            "true" as well when the last two swing highs are rising (no downtrend line left). Added 2026-12 and
            counted on its own (scripts/study_base.py sample, 2,993 first closes above such a line while a base was
            tracked): low broken again within 42 bars 26 % when that close came on >= 1.3 x the 50-bar volume,
            33 % otherwise, but the gap disappears among breaks equally far above the low (in ATR: under 2,
            57 % / 57 %; 2 to 3.5, 41 % / 38 %; 3.5 to 5, 22 % / 26 %; over 5, 9 % / 10 %), and among bases
            with 0 or 1 core tests it was lower in 5 of 12 years only. A break on volume travels further from
            the low, which is why it looks better; it does not tell a real base from a false one.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ..i18n import L
from . import indicators as ind

DEFAULTS: dict = {"lookback": 60, "leg": 120, "min_drop_pct": 15.0, "min_drop_atr": 4.0, "hold": 5,
                  "rally_atr": 1.5, "pull_atr": 1.0, "min_base": 10, "retest_vol": 0.9, "retrace": 0.382,
                  "breakout_vol": 1.3, "accum": 1.2, "supply_window": 120, "supply_max": 0.5, "trend_slope": 10,
                  "pivot": 3, "pivot_window": 80}

CORE = ("time", "retrace", "supply", "trend")
AUX = ("retest", "volume", "accum", "diverge", "rs", "market", "tline")
TESTS = CORE + AUX
# what followed the breakouts in the study, by grade: (share that failed within 42 bars, share that reached +1.5 x risk first, n)
STUDY = {"all": (0.30, 0.51, 2114), "solid": (0.20, 0.56, 799), "weak": (0.35, 0.49, 1315)}
GRADES = {"solid": L("较可靠", "solid"), "weak": L("证据不足", "weak: little evidence")}
WEAK_AMONG_WINNERS = 0.55      # share graded weak among the breakouts that held and were up 20 % or more 63 bars later
LABELS = {"time": L("时间够长", "Enough time"), "retest": L("缩量回踩不破", "Light-volume retest holds"),
          "retrace": L("反弹幅度够", "Rebound large enough"), "trend": L("长期趋势向上", "Long trend up"),
          "volume": L("放量突破", "Breakout on volume"), "accum": L("涨时量大于跌时量", "More volume on up days"),
          "diverge": L("RSI 底背离", "RSI higher low"), "market": L("大盘没有破位", "Market not breaking down"),
          "rs": L("强于大盘", "Stronger than the market"), "supply": L("上方套牢盘不重", "Light overhead supply"),
          "tline": L("站上下降趋势线", "Above the downtrend line")}
STAGES = {"none": L("不在筑底观察", "Not in a base"), "falling": L("左侧·仍在下跌", "Left side: still falling"),
          "stopped": L("止跌观察", "Stopped, no structure yet"), "basing": L("筑底中", "Basing"),
          "right": L("右侧·已突破颈线", "Right side: neckline broken")}


def params(over: dict | None = None) -> dict:
    p = dict(DEFAULTS)
    for k, v in (over or {}).items():
        if k in p and v is not None:
            p[k] = list(v) if isinstance(DEFAULTS[k], list) else type(DEFAULTS[k])(v)
    return p


@dataclass
class Base:
    ok: bool = False
    stage: str = "none"
    asof: pd.Timestamp | None = None
    close: float = float("nan")
    low: float = float("nan")            # L(t*)
    low_date: pd.Timestamp | None = None
    age: int = 0
    peak: float = float("nan")
    peak_date: pd.Timestamp | None = None
    drop_pct: float = float("nan")
    atr: float = float("nan")
    neck: float = float("nan")           # N
    neck_date: pd.Timestamp | None = None
    retest: float = float("nan")         # Q
    retest_date: pd.Timestamp | None = None
    breakout_date: pd.Timestamp | None = None
    breakout_today: bool = False
    tests: list[tuple[str, bool | None, str]] = field(default_factory=list)   # (key, passed / None = cannot judge, detail)
    core: int = 0                        # core tests that hold (of 4)
    grade: str = "weak"                  # solid | weak
    overhead: float = float("nan")       # share of recent volume traded above the close

    @property
    def label(self) -> str:
        return STAGES[self.stage]

    def test(self, key: str) -> bool | None:
        return next((ok for k, ok, _ in self.tests if k == key), None)

    @property
    def failing(self) -> list[str]:
        return [LABELS[k] for k, ok, _ in self.tests if ok is False and k in CORE]

    @property
    def grade_text(self) -> str:
        return GRADES[self.grade]

    def memo(self) -> dict:
        """What is kept between runs to tell one stage from the next."""
        return {"low_date": f"{self.low_date:%Y-%m-%d}", "low": self.low, "stage": self.stage, "grade": self.grade,
                "neck": None if self.neck != self.neck else self.neck, "asof": f"{self.asof:%Y-%m-%d}"}


def arrays(bars: pd.DataFrame, bench: pd.Series | None = None) -> dict:
    c = bars["close"].astype(float)
    v = bars["volume"].astype(float) if "volume" in bars else pd.Series(0.0, index=bars.index)
    a = {k: bars[k].to_numpy(float) for k in ("open", "high", "low", "close")}
    a["v"] = v.to_numpy(float)
    a["atr"] = ind.atr(bars["high"], bars["low"], bars["close"]).to_numpy(float)
    a["sma50"] = ind.sma(c, 50).to_numpy(float)
    a["sma200"] = ind.sma(c, 200).to_numpy(float)
    a["rsi"] = ind.rsi(c).to_numpy(float)
    a["v50"] = v.rolling(50, min_periods=30).mean().to_numpy(float)
    a["tp"] = ((bars["high"] + bars["low"] + bars["close"]) / 3).to_numpy(float)
    a["chg"] = c.diff().to_numpy(float)
    if bench is not None and len(bench):
        b = bench.astype(float).reindex(bars.index, method="ffill")
        a["b"] = b.to_numpy(float)
        a["b50"] = ind.sma(b, 50).to_numpy(float)
    return a


def evaluate(a: dict, t: int, p: dict) -> dict | None:
    """Stage, structure and tests on the bars up to ``t``; ``None`` when there is not enough data."""
    h, lo, c, v = a["high"], a["low"], a["close"], a["v"]
    n = int(p["lookback"])
    if t < n + 30:
        return None
    w = lo[t - n + 1:t + 1]
    i = t - n + 1 + int(np.flatnonzero(w == w.min())[-1])
    A = a["atr"][i]
    if not (A == A and A > 0):
        return None
    low = lo[i]
    j0 = max(0, i - int(p["leg"]))
    if i <= j0:
        return None
    j = j0 + int(np.argmax(h[j0:i]))
    peak = h[j]
    out = {"i": i, "low": low, "age": t - i, "atr": A, "peak": peak, "peak_i": j, "drop": 1 - low / peak if peak else 0.0,
           "neck": math.nan, "neck_i": -1, "q": math.nan, "q_i": -1, "brk": -1}
    out["eligible"] = bool(out["drop"] >= p["min_drop_pct"] / 100.0 and peak - low >= p["min_drop_atr"] * A)

    R, r_i, phase = -math.inf, -1, 0
    for s in range(i + 1, t + 1):
        if phase == 0:
            if h[s] > R:
                R, r_i = h[s], s
            elif R - low >= p["rally_atr"] * A and lo[s] <= R - p["pull_atr"] * A:
                phase = 1
                out.update(neck=R, neck_i=r_i, q=lo[s], q_i=s)
                if c[s] > R:
                    out["brk"] = s
        elif out["brk"] < 0:
            if lo[s] < out["q"]:
                out["q"], out["q_i"] = lo[s], s
            if c[s] > out["neck"]:
                out["brk"] = s
        elif c[s] <= out["q"]:                 # the breakout is lost: only a new close above the neckline restores it
            out["brk"] = -1
            if lo[s] < out["q"]:
                out["q"], out["q_i"] = lo[s], s
    if not out["eligible"]:
        out["stage"] = "none"
    elif out["age"] < int(p["hold"]):
        out["stage"] = "falling"
    elif out["brk"] >= 0:
        out["stage"] = "right"
    elif out["neck_i"] >= 0:
        out["stage"] = "basing"
    else:
        out["stage"] = "stopped"

    # ---- true-or-false tests
    T: dict[str, tuple] = {}
    T["time"] = (out["age"] >= int(p["min_base"]), out["age"])
    if out["q_i"] >= 0:
        va = float(np.mean(v[max(i - 1, 0):i + 2]))
        vq = float(np.mean(v[max(out["q_i"] - 1, 0):min(out["q_i"] + 2, t + 1)]))
        ratio = vq / va if va > 0 else math.nan
        T["retest"] = ((out["q"] > low and ratio <= p["retest_vol"]) if ratio == ratio else None, ratio)
        ra, rq = a["rsi"][i], a["rsi"][out["q_i"]]
        T["diverge"] = ((rq > ra) if ra == ra and rq == rq else None, (ra, rq))
    else:
        T["retest"], T["diverge"] = (None, math.nan), (None, (math.nan, math.nan))
    retr = (c[t] - low) / (peak - low) if peak > low else 0.0
    T["retrace"] = (retr >= p["retrace"], retr)
    s50, s200, ks = a["sma50"][t], a["sma200"][t], int(p["trend_slope"])
    s50b = a["sma50"][t - ks] if t >= ks else math.nan
    above200, rising = bool(s200 == s200 and c[t] > s200), bool(s50 == s50 and s50b == s50b and s50 > s50b)
    T["trend"] = ((above200 or rising) if s50 == s50 else None, (s200, s50, s50b))
    if out["brk"] >= 0 and a["v50"][out["brk"]] == a["v50"][out["brk"]] and a["v50"][out["brk"]] > 0:
        br = v[out["brk"]] / a["v50"][out["brk"]]
        T["volume"] = (br >= p["breakout_vol"], br)
    else:
        T["volume"] = (None, math.nan)
    ch = a["chg"][i + 1:t + 1]
    vv = v[i + 1:t + 1]
    up, dn = float(vv[ch > 0].sum()), float(vv[ch < 0].sum())
    ud = up / dn if dn > 0 else math.nan
    T["accum"] = ((ud >= p["accum"]) if ud == ud and len(vv) >= 5 else None, ud)
    if "b" in a and a["b"][t] == a["b"][t] and a["b"][i] == a["b"][i] and a["b"][i] > 0:
        b = a["b"]
        w20 = b[t - 19:t + 1]
        b_age = 19 - int(np.flatnonzero(w20 == np.nanmin(w20))[-1])
        above = bool(a["b50"][t] == a["b50"][t] and b[t] > a["b50"][t])
        T["market"] = (above or b_age >= 5, (above, b_age))
        rs = (c[t] / b[t]) / (c[i] / b[i]) - 1
        T["rs"] = (rs > 0, rs)
    else:
        T["market"], T["rs"] = (None, (None, 0)), (None, math.nan)
    T["tline"] = _tline(a, t, p)
    k0 = max(0, t - int(p["supply_window"]) + 1)
    vw = v[k0:t + 1]
    tot = float(vw.sum())
    over = float(vw[a["tp"][k0:t + 1] > c[t]].sum()) / tot if tot > 0 else math.nan
    T["supply"] = ((over <= p["supply_max"]) if over == over else None, over)
    T = {k: ((None if v[0] is None else bool(v[0])), v[1]) for k, v in T.items()}
    out["tests"] = T
    out["overhead"] = over
    out["core"] = sum(1 for k in CORE if T[k][0] is True)
    out["grade"] = "solid" if out["core"] >= 3 else "weak"
    return out


def downtrend(h: np.ndarray, t: int, k: int = 3, window: int = 80) -> tuple | None:
    """The last two swing highs confirmed before bar ``t`` (each the highest of ``k`` bars on either side):
    (first index, second index, slope per bar), or ``None`` when there are fewer than two in ``window`` bars."""
    lo = max(k, t - window)
    piv = [i for i in range(lo, t - k) if h[i] == h[i - k:i + k + 1].max()]
    if len(piv) < 2:
        return None
    p1, p2 = piv[-2], piv[-1]
    return p1, p2, (h[p2] - h[p1]) / (p2 - p1)


def _tline(a: dict, t: int, p: dict) -> tuple:
    """(close above the short downtrend line, (line now or nan, first index, second index, first close above or -1, its volume ratio))."""
    h, c, v, v50 = a["high"], a["close"], a["v"], a["v50"]
    d = downtrend(h, t, int(p["pivot"]), int(p["pivot_window"]))
    if d is None:
        return None, (math.nan, -1, -1, -1, math.nan)
    p1, p2, s = d
    if s >= 0:
        return True, (math.nan, p1, p2, -1, math.nan)
    line = lambda x: h[p2] + s * (x - p2)
    above = bool(c[t] > line(t))         # the bar that began the current run of closes above the line
    first = next((x for x in range(t, p2, -1) if c[x - 1] <= line(x - 1)), p2 + 1) if above else -1
    vr = v[first] / v50[first] if first >= 0 and v50[first] == v50[first] and v50[first] > 0 else math.nan
    return above, (float(line(t)), p1, p2, first, vr)


def _texts(e: dict, a: dict, t: int, p: dict, idx) -> list[tuple[str, bool | None, str]]:
    d = lambda k: f"{idx[k]:%m-%d}"
    T, c = e["tests"], a["close"][t]
    rows = []
    rows.append(("time", T["time"][0], L(f"低点已过去 {e['age']} 个交易日（门槛 {int(p['min_base'])}）；几天内的 V 形反弹更像反抽",
                                         f"{e['age']} sessions since the low (threshold {int(p['min_base'])}); a short V-shaped bounce is more often a rebound than a base")))
    if e["q_i"] >= 0:
        r = T["retest"][1]
        rows.append(("retest", T["retest"][0], L(
            f"回踩低点 {e['q']:,.2f}（{d(e['q_i'])}）{'高于' if e['q'] > e['low'] else '不高于'}这一轮低点 {e['low']:,.2f}；回踩时成交量是低点时的 {r:.2f} 倍（门槛 ≤{p['retest_vol']:g}，越小说明抛压越轻）",
            f"Retest low {e['q']:,.2f} ({d(e['q_i'])}) {'above' if e['q'] > e['low'] else 'not above'} the low {e['low']:,.2f}; volume at the retest was {r:.2f}x that at the low "
            f"(threshold ≤{p['retest_vol']:g}; smaller means lighter selling)")))
        ra, rq = T["diverge"][1]
        rows.append(("diverge", T["diverge"][0], L(f"低点时 RSI {ra:.0f}，回踩时 {rq:.0f}（回踩时更高 = 下跌动能减弱）",
                                                   f"RSI {ra:.0f} at the low, {rq:.0f} at the retest (higher at the retest = weaker downside momentum)")))
    else:
        rows.append(("retest", None, L("还没有出现“反弹后回踩”，无法判断回踩是否守住", "No rally-then-pull-back yet, so a retest cannot be judged")))
        rows.append(("diverge", None, L("还没有回踩低点，无法比较 RSI", "No retest low yet to compare RSI")))
    rows.append(("retrace", T["retrace"][0], L(
        f"反弹收回了这轮跌幅的 {T['retrace'][1] * 100:.0f}%（高点 {e['peak']:,.2f} → 低点 {e['low']:,.2f}，门槛 {p['retrace'] * 100:.0f}%）",
        f"The rebound has taken back {T['retrace'][1] * 100:.0f}% of the decline (peak {e['peak']:,.2f} → low {e['low']:,.2f}, threshold {p['retrace'] * 100:.0f}%)")))
    s200, s50, s50b = T["trend"][1]
    if T["trend"][0] is None:
        rows.append(("trend", None, L("均线数据不足", "Not enough data for the averages")))
    else:
        a200 = (L(f"收盘 {c:,.2f} {'高于' if c > s200 else '低于'} 200 日均线 {s200:,.2f}", f"close {c:,.2f} {'above' if c > s200 else 'below'} the 200-day average {s200:,.2f}")
                if s200 == s200 else L("200 日均线数据不足", "no 200-day average yet"))
        rows.append(("trend", T["trend"][0], a200 + L(f"；50 日均线 {s50:,.2f}，{int(p['trend_slope'])} 天前 {s50b:,.2f}（{'在上行' if s50 > s50b else '仍在下行'}）。两项有一项成立即可",
                                                     f"; 50-day average {s50:,.2f} against {s50b:,.2f} {int(p['trend_slope'])} sessions ago ({'rising' if s50 > s50b else 'still falling'}). Either one is enough")))
    if T["volume"][0] is not None:
        rows.append(("volume", T["volume"][0], L(f"突破颈线当天（{d(e['brk'])}）成交量是 50 日均量的 {T['volume'][1]:.1f} 倍（门槛 {p['breakout_vol']:g}）",
                                                 f"Volume on the breakout day ({d(e['brk'])}) was {T['volume'][1]:.1f}x the 50-day average (threshold {p['breakout_vol']:g})")))
    else:
        rows.append(("volume", None, L("还没有突破颈线，突破时的成交量待观察", "No breakout yet; its volume is still to be seen")))
    ud = T["accum"][1]
    rows.append(("accum", T["accum"][0], L(f"低点以来上涨日成交量 / 下跌日成交量 = {ud:.2f}（门槛 {p['accum']:g}）",
                                           f"Up-day volume / down-day volume since the low = {ud:.2f} (threshold {p['accum']:g})") if ud == ud
                 else L("低点以来天数太少，无法比较涨跌日成交量", "Too few sessions since the low to compare up-day and down-day volume")))
    if T["market"][0] is not None:
        above, b_age = T["market"][1]
        rows.append(("market", T["market"][0], L(
            f"大盘基准{'在' if above else '不在'} 50 日线上方，20 日收盘低点已过去 {b_age} 天（大盘还在创新低时，个股筑底更容易失败）",
            f"The benchmark is {'above' if above else 'not above'} its 50-day average and its 20-day closing low is {b_age} session(s) old "
            "(bases fail more often while the market is still making new lows)")))
        rows.append(("rs", T["rs"][0], L(f"低点以来相对大盘 {T['rs'][1] * 100:+.1f}%", f"{T['rs'][1] * 100:+.1f}% versus the benchmark since the low")))
    else:
        rows.append(("market", None, L("没有可比的大盘基准数据", "No benchmark data to compare")))
        rows.append(("rs", None, L("没有可比的大盘基准数据", "No benchmark data to compare")))
    ov = T["supply"][1]
    rows.append(("supply", T["supply"][0], L(
        f"近 {int(p['supply_window'])} 个交易日的成交量里有 {ov * 100:.0f}% 成交在现价之上（门槛 ≤{p['supply_max'] * 100:.0f}%；这部分是被套的筹码，反弹时容易卖出）",
        f"{ov * 100:.0f}% of the last {int(p['supply_window'])} sessions' volume traded above the price (threshold ≤{p['supply_max'] * 100:.0f}%; "
        "those holders are under water and tend to sell into a rally)") if ov == ov else L("没有可用的成交量数据", "No usable volume data")))
    lv, p1, p2, first, vr = T["tline"][1]
    if T["tline"][0] is None:
        rows.append(("tline", None, L("最近 80 个交易日里不到两个波段高点，画不出趋势线", "Fewer than two swing highs in the last 80 sessions; no trend line to draw")))
    elif lv != lv:
        rows.append(("tline", True, L(f"最近两个波段高点在抬高（{d(p1)} {a['high'][p1]:,.2f} → {d(p2)} {a['high'][p2]:,.2f}），已经没有下降趋势线",
                                      f"The last two swing highs are rising ({d(p1)} {a['high'][p1]:,.2f} → {d(p2)} {a['high'][p2]:,.2f}); there is no downtrend line left")))
    else:
        how = (L(f"，{d(first)} 首次收盘站上，当天成交量是 50 日均量的 {vr:.1f} 倍", f"; first close above on {d(first)}, on {vr:.1f}x the 50-day volume")
               if first >= 0 and vr == vr else "")
        rows.append(("tline", T["tline"][0], L(
            f"下降趋势线连接 {d(p1)} 高点 {a['high'][p1]:,.2f} 和 {d(p2)} 高点 {a['high'][p2]:,.2f}，今天在 {lv:,.2f}，收盘 {c:,.2f} {'在线上' if c > lv else '仍在线下'}{how}。"
            "历史上放量站上趋势线的，扣除离低点远近后，低点再破的比例和不放量的一样，所以只作参考",
            f"Downtrend line through the {d(p1)} high {a['high'][p1]:,.2f} and the {d(p2)} high {a['high'][p2]:,.2f}, at {lv:,.2f} today; close {c:,.2f} "
            f"{'above' if c > lv else 'still below'}{how}. In the past a break on volume, taken at the same distance from the low, saw the low broken again as often "
            "as one without, so it is for reference only")))
    order = {k: n for n, k in enumerate(TESTS)}
    return sorted(rows, key=lambda r: order[r[0]])


def state(bars: pd.DataFrame, bench: pd.Series | None = None, over: dict | None = None) -> Base:
    """The base on the latest bar, with every test spelled out."""
    p = params(over)
    st = Base()
    if bars is None or len(bars) < int(p["lookback"]) + 60:
        return st
    a = arrays(bars, bench)
    t = len(bars) - 1
    e = evaluate(a, t, p)
    if e is None:
        return st
    idx = bars.index
    st.ok, st.asof, st.close, st.stage = True, idx[t], float(a["close"][t]), e["stage"]
    st.low, st.low_date, st.age, st.atr = float(e["low"]), idx[e["i"]], int(e["age"]), float(e["atr"])
    st.peak, st.peak_date, st.drop_pct = float(e["peak"]), idx[e["peak_i"]], float(e["drop"]) * 100
    if e["neck_i"] >= 0:
        st.neck, st.neck_date = float(e["neck"]), idx[e["neck_i"]]
        st.retest, st.retest_date = float(e["q"]), idx[e["q_i"]]
    if e["brk"] >= 0:
        st.breakout_date, st.breakout_today = idx[e["brk"]], e["brk"] == t
    st.tests = _texts(e, a, t, p, idx)
    st.core, st.grade, st.overhead = e["core"], e["grade"], float(e["overhead"])
    return st


def signals(bars: pd.DataFrame, bench: pd.Series | None = None, over: dict | None = None, start: int = 0) -> list[dict]:
    """One row per base that reached the right side: the breakout bar, the low, the tests then and what followed."""
    p = params(over)
    if bars is None or len(bars) < 200:
        return []
    a = arrays(bars, bench)
    c, lo = a["close"], a["low"]
    n = len(c)
    out, seen = [], set()
    for t in range(max(int(p["lookback"]) + 60, start), n):
        e = evaluate(a, t, p)
        if e is None or e["stage"] != "right" or e["brk"] != t or e["i"] in seen:
            continue
        seen.add(e["i"])
        row = {"t": t, "i": e["i"], "date": bars.index[t], "low": e["low"], "close": c[t], "age": e["age"], "drop": e["drop"],
               "core": e["core"], "grade": e["grade"]}
        row.update({k: e["tests"][k][0] for k in TESTS})
        row.update(x_retrace=e["tests"]["retrace"][1], x_supply=e["overhead"], x_volume=e["tests"]["volume"][1],
                   x_retest=e["tests"]["retest"][1], x_rs=e["tests"]["rs"][1])
        for hz in (21, 42, 63):
            row[f"fail{hz}"] = bool((c[t + 1:t + 1 + hz] < e["low"]).any()) if t + hz < n else None
            row[f"ret{hz}"] = float(c[t + hz] / c[t] - 1) if t + hz < n else None
        risk = c[t] - e["low"]
        res = None                      # which came first within 126 bars: +1.5 x risk, or a close under the low
        for s in range(t + 1, min(n, t + 127)):
            if c[s] < e["low"]:
                res = False
                break
            if c[s] >= c[t] + 1.5 * risk:
                res = True
                break
        row["won"] = res
        out.append(row)
    return out


@dataclass
class Record:
    n: int = 0
    since: pd.Timestamp | None = None
    failed: float | None = None          # share with a close under the base low within 42 bars
    ret63: float | None = None           # median 63-bar change
    same_n: int = 0                      # earlier breakouts of this stock with the same grade
    same_failed: float | None = None
    last: list = field(default_factory=list)     # [(date, grade, failed42 or None)]


def record(bars: pd.DataFrame, bench: pd.Series | None = None, over: dict | None = None, grade: str = "",
           upto: int | None = None) -> Record | None:
    """What followed this stock's own earlier breakouts from a base (those before bar ``upto``; default: all but the last)."""
    sig = [s for s in signals(bars, bench, over) if s["t"] < (len(bars) - 1 if upto is None else upto)]
    if not sig:
        return None
    r = Record(n=len(sig), since=bars.index[0])
    f = [s["fail42"] for s in sig if s["fail42"] is not None]
    r.failed = float(np.mean(f)) if f else None
    g = [s["ret63"] for s in sig if s["ret63"] is not None]
    r.ret63 = float(np.median(g)) if g else None
    same = [s for s in sig if s["grade"] == grade]
    r.same_n = len(same)
    sf = [s["fail42"] for s in same if s["fail42"] is not None]
    r.same_failed = float(np.mean(sf)) if sf else None
    r.last = [(s["date"], s["grade"], s["fail42"]) for s in sig[-3:]]
    return r


EVENTS = {"failed": L("筑底失败（假筑底）", "Base failed (false base)"), "resumed": L("止跌失败，再创新低", "Stop failed: new low"),
          "undercut": L("刺破前低后收回", "Low undercut and reclaimed"), "decline": L("进入下跌观察", "Decline under watch"),
          "stopped": L("低点守住，进入止跌观察", "Low holds: stop under watch"), "neckline": L("颈线形成，进入筑底", "Neckline formed: basing"),
          "breakout": L("右侧突破颈线", "Right side: neckline broken"), "lost": L("突破后跌回，跌破回踩低点", "Breakout lost: back under the retest low")}


def transition(prev: dict | None, st: Base) -> list[str]:
    """Event keys (see ``EVENTS``) for the step from the remembered state ``prev`` (``Base.memo()``) to ``st``."""
    if not st.ok:
        return []
    now = st.memo()
    if not prev:
        return ["breakout"] if st.breakout_today and st.stage == "right" else []
    if prev.get("low_date") != now["low_date"]:
        was = prev.get("carry") or prev.get("stage")     # a base whose low was only undercut intraday is still that base
        if st.low < float(prev.get("low") or 0):                    # the old low was taken out
            if st.close < float(prev["low"]):
                if was in ("basing", "right"):
                    return ["failed"]
                if was == "stopped":
                    return ["resumed"]
                return ["decline"] if was == "none" and st.stage == "falling" else []
            return ["undercut"] if was in ("stopped", "basing", "right") else []
        return ["breakout"] if st.breakout_today and st.stage == "right" else []      # the window moved on to a later low
    was, to = prev.get("stage"), st.stage
    if was == to:
        return []
    if to == "right":
        return ["breakout"]
    if to == "basing":
        return ["lost"] if was == "right" else ["neckline"]
    if to == "stopped" and was in ("falling", "none"):
        return ["stopped"]
    if to == "falling" and was == "none":
        return ["decline"]
    return []


def step(prev: dict | None, st: Base) -> tuple[list[str], dict]:
    """(events, what to remember) for one finished bar. After an intraday undercut the stage the base had reached
    is carried while the price keeps making lows, so that a later close under the low is still reported as the
    failure of that base."""
    events = transition(prev, st)
    memo = st.memo()
    carry = (prev or {}).get("carry")
    if "undercut" in events:
        memo["carry"] = carry or prev.get("stage")
    elif carry and st.stage == "falling" and not events:
        memo["carry"] = carry
    return events, memo
