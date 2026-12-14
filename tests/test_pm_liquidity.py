"""Polymarket markets on the watched stocks (pmstock.py) and system liquidity (liquidity.py), offline."""
import json
import time

from stockdesk import liquidity, pmstock


def _event(sym, slug, title, kind, markets):
    return {"slug": slug, "title": title, "tags": [{"slug": sym.lower()}, {"slug": kind}, {"slug": "stocks"}], "markets": markets}


def _m(cid, q, outs, px, vol, v24, end="2026-12-14"):
    return {"conditionId": cid, "question": q, "outcomes": json.dumps(outs), "outcomePrices": json.dumps(px), "clobTokenIds": json.dumps(["t1", "t2"]),
            "volumeNum": vol, "volume24hr": v24, "endDateIso": end, "closed": False}


def test_pmstock_finds_markets_by_ticker_and_flags_large_bets_relative_to_the_market():
    now = 1_800_000_000
    urls = []

    def getter(url, **kw):
        urls.append(url)
        if "tag_slug=nvda" in url:
            return 200, {}, json.dumps([_event("NVDA", "nvda-up", "NVIDIA Up or Down", "up-or-down", [_m("0xa", "NVDA up or down?", ["Up", "Down"], ["0.55", "0.45"], 900, 300)]),
                                        _event("NVDA", "nvda-cap", "Nvidia market cap", "x", [_m("0xb", "Cap above $5T?", ["Yes", "No"], ["0.3", "0.7"], 500000, 40000, "2026-12-31")]),
                                        _event("AMD", "amd", "AMD", "up-or-down", [_m("0xc", "AMD?", ["Up", "Down"], ["0.5", "0.5"], 1, 1)])]).encode()
        if "tag_slug=" in url:
            return 200, {}, b"[]"
        if "/v2/trades" in url:
            t = lambda w, cid, side, out, size, px, dt: {"proxy_wallet": w, "condition_id": cid, "side": side, "outcome": out, "size": size, "price": px,
                                                         "timestamp": now - dt, "pseudonym": "Big-Whale" if w == "0x1" else ""}
            rows = [t("0x1", "0xa", "BUY", "Up", 1000, 0.6, 60), t("0x1", "0xa", "BUY", "Up", 1000, 0.62, 600),     # $1,220 on a $300 market: big
                    t("0x2", "0xb", "BUY", "Yes", 5000, 0.3, 60),                                                      # $1,500 < 10 % of $40,000: not big
                    t("0x3", "0xb", "BUY", "No", 20000, 0.97, 60),                                                      # cashing in a near-certain outcome: left out
                    t("0x4", "0xb", "SELL", "Yes", 30000, 0.3, 120),                                                    # $9,000 >= $4,000 and >= warn: warn
                    t("0x5", "0xa", "BUY", "Up", 5000, 0.5, 3 * 86400)]                                                 # outside the window
            return 200, {}, json.dumps({"data": rows, "pagination": {"next_cursor": None}}).encode()
        raise AssertionError(url)

    ms, bs, log, errors = pmstock.scan(["NVDA", "INTC"], {}, {}, getter, now=now)
    assert {m.cid for m in ms} == {"0xa", "0xb"} and not errors              # the AMD event lacks the NVDA tag
    assert [(b.wallet, b.severity) for b in bs] == [("0x4", "warn"), ("0x1", "info")]
    assert round(bs[1].usd) == 1220 and bs[1].trades == 2 and bs[1].name == "Big-Whale" and bs[1].threshold == 1000
    assert bs[0].threshold == 4000
    assert all(u.startswith(("https://gamma-api.polymarket.com/events?tag_slug=", "https://data-api.polymarket.com/v2/trades?condition=")) for u in urls)
    s = pmstock.summary(ms, "2026-12-01")["NVDA"]
    assert pmstock.summary(ms, "2026-12-20")["NVDA"]["updown"] is None
    assert s["n"] == 2 and s["updown"]["up"] == 0.55
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    assert log[day]["0xa"][2] == 0.55 and pmstock.history(log, "0xa") == [(day, 0.55)]
    old = {f"2026-01-{d:02d}": {} for d in range(1, 31)}
    assert len(pmstock.record(old, ms, day, keep_days=10)) == 10
    assert "Big-Whale" in pmstock.bet_line(bs[1]) and "$1,220" in pmstock.bet_line(bs[1])
    m2, b2 = pmstock.from_dict(pmstock.to_dict(ms, bs, now, []))
    assert len(m2) == 2 and b2[0].id == bs[0].id


def test_liquidity_summary_spells_out_stress_and_drains():
    rows = {}
    for i in range(30):
        d = f"2026-11-{i + 1:02d}"
        rows[d] = {"effr": 4.12, "top": 4.25, "bottom": 4.0, "sofr": 4.15, "sofr99": 4.2, "rrp": 10.0, "tga": 700.0 + (200 if i >= 25 else 0)}
    rows["2026-11-30"].update(sofr=4.35, srf=12.0)
    x = liquidity.summary(rows)
    assert x["sofr_top_bp"] == 10 and round(x["drain20"]) == 200 and x["srf_max5"] == 12.0
    assert dict(x["warn"]) == {"sofr": "warn", "srf": "warn", "drain": "info"}
    assert "SOFR 4.35%" in liquidity.line(x) and "+10bp" in liquidity.line(x)
    calm = liquidity.summary({d: {k: x for k, x in {**v, "sofr": 4.15, "tga": 700.0}.items() if k != "srf"} for d, v in rows.items()})
    assert calm["warn"] == [] and liquidity.summary({}) is None


def test_liquidity_fetch_reads_the_official_sources():
    def getter(url, **kw):
        if "effr" in url:
            return 200, {}, json.dumps({"refRates": [{"effectiveDate": "2026-12-10", "percentRate": 4.14, "targetRateFrom": 4.0, "targetRateTo": 4.25}]}).encode()
        if "sofr" in url:
            return 200, {}, json.dumps({"refRates": [{"effectiveDate": "2026-12-10", "percentRate": 4.15, "percentPercentile99": 4.23, "volumeInBillions": 3303}]}).encode()
        if "reverserepo" in url:
            return 200, {}, json.dumps({"repo": {"operations": [{"operationDate": "2026-12-10", "totalAmtAccepted": 2645000000}]}}).encode()
        if "/rp/repo/" in url:
            return 200, {}, json.dumps({"repo": {"operations": [{"operationDate": "2026-12-11", "operationType": "Repo", "totalAmtAccepted": 1000000}]}}).encode()
        if "fiscaldata" in url:
            return 200, {}, json.dumps({"data": [{"record_date": "2026-12-10", "account_type": "Treasury General Account (TGA) Closing Balance", "open_today_bal": "805541", "close_today_bal": "null"},
                                                 {"record_date": "2021-01-04", "account_type": "Federal Reserve Account", "open_today_bal": "1", "close_today_bal": "1700000"}]}).encode()
        raise AssertionError(url)

    r = liquidity.fetch(getter)
    assert r["2026-12-10"]["tga"] == 805.541 and round(r["2026-12-10"]["rrp"], 3) == 2.645 and r["2021-01-04"]["tga"] == 1700.0
    assert r["2026-12-11"]["srf"] == 0.001
    x = liquidity.summary(r)
    assert x["sofr_top_bp"] == -10 and x["date"] == "2026-12-10"
