"""System liquidity: overnight funding rates, the Fed's reverse repo and standing repo, the Treasury's cash (read-only).

Sources (official, public, no key):
  New York Fed Markets API   markets.newyorkfed.org/api/rates/unsecured/effr/search.json   EFFR and the target range
                             .../rates/secured/sofr/search.json                            SOFR and its 1st-99th percentiles
                             .../rp/reverserepo/propositions/search.json                   overnight reverse repo (ON RRP) taken
                             .../rp/repo/all/results/last/N.json                           standing repo facility (SRF) taken
  Treasury Fiscal Data       api.fiscaldata.treasury.gov ... /dts/operating_cash_balance   the Treasury General Account (TGA)
Rates are published about 8 am New York time for the previous business day; the repo operations the
same afternoon; the TGA about 4 pm the next business day.

Figures:
  SOFR - top   SOFR minus the top of the federal funds target range, in basis points. Overnight secured
               money normally costs less than the ceiling; at or above it, cash is short (September 2019,
               October-November 2025).
  drain 20d    change over 20 business days of TGA + ON RRP, in $bn. Money parked at the Fed in either
               account is out of the banking system, so a rise drains reserves and a fall adds them.
  SRF          what banks borrowed at the standing repo facility (the Fed's ceiling tool) that day.
Alerts: SOFR at least ``stress_bp`` above the top of the range (warn), SRF use of at least ``srf_bn``
(warn), a 20-day drain of at least ``drain_bn`` (info).

What it does NOT do (counted 2026-12 on the sample of scripts/study_base.py, 2,114 breakouts from a base,
2015-2026, and on SPY over the same years): none of these figures told bases that failed from those that
held, and none told the next month of SPY. Breakouts after the largest third of 60-day drains failed
32 % of the time within 42 bars against 26 % after the largest third of additions, but that order held in
5 of 12 years only (20-day drains: 6 of 12); breakouts within 5 days of SOFR at or above the top of the
range failed 31 % against 30 %; SPY's median 21-day change was +1.5 % after large drains, +2.2 % after
large additions and +1.2 % in between. So liquidity is shown as background and never changes a grade.
SOFR at the top of the range is also common on month and quarter ends, when it says little.
The usual "net liquidity" (Fed total assets WALCL - TGA - ON RRP, FRED, weekly) did no better: breakouts after the
largest third of 60-day falls failed 31 % against 26 % after the largest third of rises, in the same order in
5 of 11 years only. It is left out because FRED was not reliably reachable from here.
"""
from __future__ import annotations

import time
from datetime import date, timedelta

from .adapters.base import AdapterError, HttpGet, get_json, http_get
from .i18n import L

NYFED = "https://markets.newyorkfed.org/api"
TGA = ("https://api.fiscaldata.treasury.gov/services/api/fiscal_service/v1/accounting/dts/operating_cash_balance"
       "?filter=record_date:gte:{start}&sort=record_date&page[size]=1000&fields=record_date,account_type,open_today_bal,close_today_bal")
DEFAULTS = {"enabled": True, "scan_minutes": 120, "stress_bp": 5.0, "srf_bn": 10.0, "drain_bn": 150.0}


def settings(cfg: dict | None) -> dict:
    return {**DEFAULTS, **{k: v for k, v in (cfg or {}).items() if v is not None}}


def _f(v) -> float | None:
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def fetch(getter: HttpGet = http_get, today: date | None = None, days: int = 150) -> dict:
    """Daily series of the last ``days`` calendar days: {iso date: {effr, top, sofr, sofr99, rrp, tga}}, plus SRF."""
    today = today or date.today()
    start, end = (today - timedelta(days=days)).isoformat(), today.isoformat()
    rows: dict[str, dict] = {}
    for r in (get_json(getter, f"{NYFED}/rates/unsecured/effr/search.json?startDate={start}&endDate={end}") or {}).get("refRates") or []:
        rows.setdefault(r["effectiveDate"], {}).update(effr=_f(r.get("percentRate")), top=_f(r.get("targetRateTo")), bottom=_f(r.get("targetRateFrom")))
    for r in (get_json(getter, f"{NYFED}/rates/secured/sofr/search.json?startDate={start}&endDate={end}") or {}).get("refRates") or []:
        rows.setdefault(r["effectiveDate"], {}).update(sofr=_f(r.get("percentRate")), sofr99=_f(r.get("percentPercentile99")),
                                                         sofr_bn=_f(r.get("volumeInBillions")))
    rrp: dict[str, float] = {}
    for op in ((get_json(getter, f"{NYFED}/rp/reverserepo/propositions/search.json?startDate={start}&endDate={end}") or {}).get("repo") or {}).get("operations") or []:
        if op.get("operationDate") and _f(op.get("totalAmtAccepted")) is not None:
            rrp[op["operationDate"]] = rrp.get(op["operationDate"], 0.0) + float(op["totalAmtAccepted"]) / 1e9
    for d, v in rrp.items():
        rows.setdefault(d, {})["rrp"] = v
    srf: dict[str, float] = {}
    try:
        for op in ((get_json(getter, f"{NYFED}/rp/repo/all/results/last/20.json") or {}).get("repo") or {}).get("operations") or []:
            if op.get("operationType") == "Repo" and op.get("operationDate"):
                srf[op["operationDate"]] = srf.get(op["operationDate"], 0.0) + float(_f(op.get("totalAmtAccepted")) or 0) / 1e9
    except AdapterError:
        pass                                   # the SRF is extra: the rest still stands
    for d, v in srf.items():
        rows.setdefault(d, {})["srf"] = v
    try:
        data = (get_json(getter, TGA.format(start=start)) or {}).get("data") or []
        for r in data:
            t = str(r.get("account_type") or "")
            if "TGA) Closing Balance" in t:
                v = _f(r.get("open_today_bal"))          # since 2021-10 the closing figure sits in this column
            elif t == "Federal Reserve Account":
                v = _f(r.get("close_today_bal"))
            else:
                continue
            if v is not None:
                rows.setdefault(r["record_date"], {})["tga"] = v / 1000.0
    except AdapterError:
        pass
    if not any("effr" in v for v in rows.values()):
        raise AdapterError(L("纽约联储利率数据读取失败", "New York Fed rates could not be read"))
    return dict(sorted(rows.items()))


def summary(rows: dict, cfg: dict | None = None) -> dict | None:
    """The latest figures, carried forward over gaps, with the 20-business-day drain and the warnings."""
    s = settings(cfg)
    days = sorted(rows)
    if not days:
        return None
    last: dict = {}
    series = []
    for d in days:
        last = {**last, **{k: v for k, v in rows[d].items() if v is not None}}
        if "effr" in rows[d] or "tga" in rows[d]:
            series.append((d, dict(last)))
    if not series:
        return None
    d, cur = series[-1]
    out = {"date": max(dd for dd in days if "effr" in rows[dd]), "effr": cur.get("effr"), "sofr": cur.get("sofr"), "top": cur.get("top"),
           "bottom": cur.get("bottom"), "sofr99": cur.get("sofr99"), "rrp": cur.get("rrp", 0.0), "tga": cur.get("tga"),
           "tga_date": max((dd for dd in days if "tga" in rows[dd]), default=None), "srf": None, "srf_date": None}
    srf_days = [dd for dd in days if "srf" in rows[dd]]
    if srf_days:
        out["srf_date"], out["srf"] = srf_days[-1], rows[srf_days[-1]]["srf"]
        out["srf_max5"] = max(rows[dd]["srf"] for dd in srf_days[-5:])
    sofr_day = max((dd for dd in days if "sofr" in rows[dd]), default=None)
    if sofr_day and out["top"] is not None:
        out["sofr_date"] = sofr_day
        out["sofr_top_bp"] = round((rows[sofr_day]["sofr"] - out["top"]) * 100)
    if out["tga"] is not None and len(series) > 20:
        old = series[-21][1]
        if old.get("tga") is not None:
            out["drain20"] = (out["tga"] + (out["rrp"] or 0)) - (old["tga"] + (old.get("rrp") or 0))
    warn = []
    if out.get("sofr_top_bp") is not None and out["sofr_top_bp"] >= float(s["stress_bp"]):
        warn.append(("sofr", "warn"))
    if (out.get("srf_max5") or 0) >= float(s["srf_bn"]):
        warn.append(("srf", "warn"))
    if (out.get("drain20") or 0) >= float(s["drain_bn"]):
        warn.append(("drain", "info"))
    out["warn"] = warn
    return out


def line(x: dict | None) -> str:
    if not x:
        return L("系统资金：暂无数据", "System liquidity: no data")
    parts = [L(f"隔夜利率（{x['date'][5:]}）EFFR {x['effr']:.2f}%", f"Overnight rates ({x['date'][5:]}): EFFR {x['effr']:.2f}%")]
    if x.get("sofr") is not None:
        parts.append(f"SOFR {x['sofr']:.2f}%" + (L(f"（比利率上限 {x['top']:.2f}% {x['sofr_top_bp']:+d}bp）", f" ({x['sofr_top_bp']:+d}bp against the {x['top']:.2f}% ceiling)")
                                               if x.get("sofr_top_bp") is not None else ""))
    parts.append(L(f"逆回购 ${x['rrp']:,.0f}bn", f"reverse repo ${x['rrp']:,.0f}bn"))
    if x.get("tga") is not None:
        parts.append(L(f"财政部现金账户 ${x['tga']:,.0f}bn（{(x.get('tga_date') or '')[5:]}）", f"Treasury cash ${x['tga']:,.0f}bn ({(x.get('tga_date') or '')[5:]})"))
    if x.get("drain20") is not None:
        parts.append(L(f"两者 20 个交易日{'抽走' if x['drain20'] > 0 else '放出'} ${abs(x['drain20']):,.0f}bn",
                       f"the two {'drained' if x['drain20'] > 0 else 'added'} ${abs(x['drain20']):,.0f}bn in 20 sessions"))
    if x.get("srf") is not None:
        parts.append(L(f"常备回购 ${x['srf']:,.1f}bn", f"standing repo ${x['srf']:,.1f}bn"))
    return L("；", "; ").join(parts)


MEANING = {
    "sofr": L("隔夜有抵押借钱的成本高过了美联储的利率上限，说明银行体系里现金偏紧（2019 年 9 月、2025 年 10–11 月都出现过）。月末、季末常见，持续多天才更值得注意",
              "Overnight secured money cost more than the Fed's ceiling: cash in the banking system is short (as in September 2019 and October-November 2025). "
              "Common on month and quarter ends; it matters more when it lasts several days"),
    "srf": L("银行在用美联储的常备回购借钱：市场上借不到足够便宜的钱时才会用",
             "Banks are borrowing at the Fed's standing repo facility, which they only do when the market will not lend as cheaply"),
    "drain": L("财政部现金账户和逆回购合计在 20 个交易日里增加了很多，这部分钱离开了银行体系",
               "The Treasury's cash account and the reverse repo together rose a lot in 20 sessions; that money has left the banking system"),
}
BASIS = L("历史统计（2015–2026）：这些数字不能区分筑底的真假，也不能预测标普 500 之后一个月的涨跌，所以只作背景，不计入任何评级。",
          "In the 2015-2026 count these figures told neither real bases from false ones nor the next month of the S&P 500, so they are background only and change no grade.")
