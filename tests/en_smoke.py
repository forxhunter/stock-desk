"""Render every page, alert and mail in English and report any Chinese that is left.

Run as a script with STOCKDESK_LANG=en (tests/test_english.py does that); prints "OK" or the leftovers.
"""
import os
import re
import sys
import tempfile
import time
from pathlib import Path

os.environ["STOCKDESK_LANG"] = "en"
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "src")]

import yaml  # noqa: E402

from stockdesk import flow, headless, i18n, notify, paths, plans  # noqa: E402
from stockdesk.config import Config  # noqa: E402
from stockdesk import engine as engine_mod  # noqa: E402
from stockdesk.engine import Engine  # noqa: E402
from stockdesk.models import Position, Trade  # noqa: E402
from stockdesk.store import Store  # noqa: E402
from stockdesk.ui import render, theme as T  # noqa: E402
from stockdesk.watchlist import Watchlist  # noqa: E402
from test_engine_misc import FakeMarket, _Broker  # noqa: E402
from test_range_trading import _fall_then_base  # noqa: E402
from test_keylevels import _index_market  # noqa: E402

CJK = re.compile(r"[一-鿿、-〿＀-￯]+")   # U+3000 is only used as spacing


def main() -> int:
    assert i18n.LANG == "en"
    tmp = Path(tempfile.mkdtemp())
    paths.DATA_DIR = tmp / "data"
    paths.RH_IMPORT_DIR = tmp / "data" / "imports" / "robinhood"
    paths.ROOT = tmp
    wl = tmp / "watchlist.yaml"
    wl.write_text(yaml.safe_dump({"tickers": [
        {"symbol": "AAA", "shares": 10, "cost": 50.0, "stop": 1.0, "target": 100000.0},
        {"symbol": "BBB", "shares": 500, "cost": 80.0, "stop": 100000.0}, {"symbol": "CCC"}]}), encoding="utf-8")
    cfg = Config.load(HERE.parent / "config.default.yaml", tmp / "data" / "config.yaml")
    cfg.set("research.semianalysis.enabled", False)
    cfg.set("research.polymarket.enabled", False)
    market = FakeMarket(["AAA", "BBB", "CCC", "SPY"])
    base = _fall_then_base(True)
    base.index = market.daily["SPY"].index[-len(base):]
    market.daily["CCC"] = base
    home = market.daily["AAA"].copy()
    home[["open", "high", "low", "close"]] *= 1000.0
    market.daily["HOME.KS"] = home
    market.daily["EUR1.F"] = market.daily["AAA"].copy()
    _index_market(market)                              # an S&P that breaks its key levels on the last bar
    engine_mod.keylevels.session_live = lambda *a, **k: False
    for sym, rate in (("EURUSD=X", 1.25), ("KRWUSD=X", 0.00125)):
        fx = market.daily["SPY"].copy()
        fx[["open", "high", "low", "close"]] = rate
        market.daily[sym] = fx
    cfg.set("market.symbol_map", {"EUR1": "EUR1.F"})
    cfg.set("market.reference", {"EUR1": {"symbol": "HOME.KS", "currency": "KRW", "ratio": 1, "name": "Home"}})
    cfg.set("alerts.bottoming", {"enabled": True, "symbols": ["CCC", "AAA"], "min_score": 5})
    cfg.set("notify.email", {"enabled": True, "to": "me@example.com", "smtp_host": "h", "smtp_port": 587,
                             "username": "bot@example.com"})
    cfg.set("remote.host", "me@box")
    store = Store(tmp / "data" / "t.sqlite")
    eng = Engine(cfg, store, Watchlist(wl, tmp / "none.yaml"), market)
    eng._adapters = lambda: [_Broker([Position("EUR1", 10, 100.0, "IBKR", "EUR")])]
    px = float(market.daily["AAA"]["close"].iloc[-1])
    (tmp / "data").mkdir(parents=True, exist_ok=True)
    (tmp / "data" / "plans.yaml").write_text(yaml.safe_dump({"plans": {
        "AAA": {"start": "2026-01-01", "end": "2027-01-01", "kind": "build", "buy_below": [px * 1.1, px * 0.5],
                "target_price": px * 0.9, "max_weight_pct": 15.0, "exit_below": px * 1.2, "review_days": 1},
        "EUR1": {"start": "2026-01-01", "end": "2027-01-01", "follow": "HOME.KS", "exit_below": px * 2000,
                 "reduce_above": [px * 500], "target_weight_pct": 5.0, "no_add": True},
        "BBB": {}}}), encoding="utf-8")
    days = market.daily["BBB"].index
    store.upsert_trades([Trade(f"t{i}", "BBB", "BUY" if i % 2 == 0 else "SELL", 5, float(market.daily["BBB"]["close"].iloc[-40 + i * 3]),
                               days[-40 + i * 3].timestamp(), "ibkr") for i in range(12)])
    mails = []
    notify.send = lambda s, subject, body, **k: mails.append((subject, body + notify.FOOTER))
    it = flow.scan_polymarket(
        [{"proxy_wallet": "0x" + "a" * 40, "side": "BUY", "condition_id": "0xc1", "size": 400000.0, "price": 0.5,
          "timestamp": time.time() - 300 * (k + 1), "title": "Will AAA beat?", "event_slug": "ev", "outcome": "Yes",
          "outcome_index": 0, "pseudonym": "Calm-Otter"} for k in range(4)] +
        [{"proxy_wallet": "0x" + "b" * 40, "side": "BUY", "condition_id": "0xc1", "size": 50000.0, "price": 0.98,
          "timestamp": time.time() - 60, "title": "Will AAA beat?", "event_slug": "ev", "outcome": "Yes", "outcome_index": 0}],
        {"ev": {"slug": "ev", "title": "E", "tags": [{"label": "Fed"}], "markets": [
            {"conditionId": "0xc1", "outcomes": '["Yes", "No"]', "outcomePrices": '["0.55", "0.45"]', "volume24hr": 90000.0,
             "oneHourPriceChange": 0.09, "oneDayPriceChange": 0.1, "volumeNum": 900000.0, "liquidityNum": 50000.0,
             "endDateIso": "2027-03-01"}]}}, {"AAA": ["AAA"]}, None)
    import pandas as pd
    far = f"{pd.Timestamp.now() + pd.Timedelta(days=30):%Y-%m-%d}"
    calls = pd.DataFrame([{"contractSymbol": "AAA1C", "strike": 400.0, "lastPrice": 5.0, "volume": 4000, "openInterest": 500,
                           "impliedVolatility": 0.5, "inTheMoney": False}])
    op = flow.scan_options({"AAA": {far: (calls, calls)}}, None, {"AAA"}, None,
                           {"AAA": {"price": 380.0, "vol20": 0.3, "high252": 390.0, "low252": 250.0}})
    idx = pd.bdate_range("2026-06-01", periods=80)
    calm = [100 + 0.2 * (i % 2) for i in range(79)]
    fu = flow.scan_futures({s: pd.DataFrame({"close": calm + [95.0], "volume": [1000.0] * 78 + [2500.0, 400.0]}, index=idx)
                            for s in flow.DEFAULTS["futures"]["symbols"]})
    eng._flow = flow.FlowReport(ts=time.time(), items=it[0] + op[0] + fu[0],
                                notes=[f"polymarket|{n}" for n in it[1]] + [f"options|{n}" for n in op[1]] +
                                      [f"futures|{n}" for n in fu[1]], errors=["Polymarket: x"])
    os.environ["STOCKDESK_ROLE"] = "local"
    from stockdesk.adapters import congress as cg_src            # disclosed trades: a rated member and a watched stock
    from test_congress import trade
    days = market.daily["AAA"].index
    day = lambda k: days[k].date().isoformat()
    seed = [trade("Sharp Trader", "AAA", "buy", day(300 + 10 * k), doc=f"old{k}") for k in range(12)]
    seed += [trade("Sharp Trader", "BBB", "sell", day(-12), day(-1), doc="new1", partial=True, owner="spouse"),
             trade("Other Member", "AAA", "buy", day(-20), day(-1), doc="new2", asset_type="OP", hi=0.0, lo=1000000.0)]
    for t in seed:
        row = cg_src.CongressTrade(**t)
        store.save_congress_doc(cg_src.Filing("house", row.doc_id, row.member, row.state, row.filed, 2026, row.url), "ok", [row])
    store.set_meta("congress:at", 1e12)
    store.set_meta("congress:parser", cg_src.PARSER)
    cfg.set("congress.years_back", 4)
    eng.refresh(force=True)
    eng.scan_congress()
    snap = eng.refresh(force=True)
    pal = T.Palette("red")
    from stockdesk.ui import hub as hub_mod
    texts = {"sources": render.sources_html(snap), "alerts": render.alerts_html(snap.alerts, snap),
             "overview": render.overview_html(snap, pal), "inbox": render.alerts_html(snap.alerts, snap, 7, set(), "all"),
             "inbox_open": render.alerts_html(snap.alerts, snap, 7, {"a:" + a.id for a in snap.alerts} | {"alerts:older"}, "holdings"),
             "bases_folded": render.bases_html(snap, pal, set()), "flow_folded": render.flow_html(snap.flow, pal, None, set()),
             "briefing_folded": render.briefing_html(snap.briefing, pal, snap.refs, snap.plans, snap.bottoms, set()),
             "side_bar": " | ".join(list(hub_mod.TITLES.values()) + list(hub_mod.SECTIONS.values())),
             "briefing": render.briefing_html(snap.briefing, pal, snap.refs, snap.plans, snap.bottoms),
             "research": render.research_html(snap.news, snap.odds), "flow": render.flow_html(snap.flow, pal),
             "flow_off": render.flow_html(None, pal), "private": render.private_html("x"),
             "congress": render.congress_html(snap.congress, pal, {"AAA", "BBB"}), "congress_off": render.congress_html(None, pal),
             "disclaimer": render.disclaimer_html(), "digest": "\n".join(headless.digest(snap)),
             "mails": "\n".join(s + "\n" + b for s, b in mails),
             "alert_text": "\n".join(a.title + "\n" + a.body for a in snap.alerts),
             "status": "\n".join(m for _, m in snap.sources.values()),
             "plan_levels": str(plans.reference_levels(snap.get("AAA"), 25.0, None, False))}
    for method in ("risk_parity", "min_vol", "max_sharpe", "mean_variance"):
        try:
            texts[f"portfolio_{method}"] = render.portfolio_html(snap, method, pal)
        except Exception as e:                     # an unknown method name is not what this script checks
            texts[f"portfolio_{method}"] = "" if isinstance(e, KeyError) else (_ for _ in ()).throw(e)
    for v in snap.tickers:
        texts[f"analysis_{v.symbol}"] = render.analysis_html(v, pal, snap.refs.get(v.symbol))
        if v.analysis is not None and v.analysis.range is not None:
            texts[f"range_{v.symbol}"] = render.range_html(v.analysis.range, pal)
    checks, used = eng.pretrade("BBB", "BUY", 100000, None)
    texts["pretrade"] = render.pretrade_html(checks, "BBB", "BUY", 100000, used)
    checks, used = eng.pretrade("AAA", "SELL", 5, None)
    texts["pretrade_sell"] = render.pretrade_html(checks, "AAA", "SELL", 5, used)

    from stockdesk import insight                                 # the stop-falling pattern and the range edges, in every state
    from stockdesk.quant import range_trading as rt2, stopfall
    from test_range_trading import oscillating
    from test_stopfall import FALL, FLAT, bars as sbars
    done = sbars(FLAT + FALL + [86.0, 87.5, 89.0, 89.5, 87.6, 86.9, 90.2])
    texts["stopfall"] = "\n".join(insight.stopfall_lines(stopfall.state(done), stopfall.record(sbars((FLAT + FALL + [86.0, 87.5, 89.0, 89.5, 87.6, 86.9, 90.2, 95, 99]) * 6)))
                                  + insight.stopfall_lines(stopfall.state(sbars(FLAT + FALL))) + insight.stopfall_lines(stopfall.StopFall()))
    from conftest import make_bars
    wave = make_bars(oscillating(300), spread=0.003)
    for edge in ("sell", "buy"):
        rg = rt2.range_state(wave)
        title, body = insight.range_alert("AAA", rg, edge, bars=wave, price=float(wave["close"].iloc[-1]), day_pct=0.5,
                                          analysis=snap.get("AAA").analysis, rec=rt2.edge_record(wave, None, edge), sf=stopfall.state(done),
                                          plan=next((p for p in snap.plans if p.symbol == "AAA"), None), indices=snap.indices, vix=snap.vix)
        texts[f"range_{edge}"] = title + "\n" + body
    st0 = next(iter(snap.indices.values()))
    texts["index_stop"] = "\n".join(insight.index_stop_alert(st0, stopfall.state(done), None, others=snap.indices, vix=snap.vix))
    texts["plan_flags"] = "\n".join(t for p in snap.plans for _, t in p.flags)

    from stockdesk import playbook as pbm                        # the playbook page, with and without the user's entries
    texts["playbook"] = render.playbook_html(snap.playbook, pal) + render.playbook_html(None, pal)
    texts["playbook_file"] = pbm.path().read_text(encoding="utf-8")
    ib = snap.playbook.indices[0]
    texts["playbook_alert"] = " | ".join(pbm.rung_lines(ib, ib.rungs[0].rung))
    if "[Your playbook]" not in texts["alert_text"]:
        problems_pb = ["the playbook section is missing from the index alert"]
    else:
        problems_pb = []

    kinds = {a.kind for a in snap.alerts}
    need = {"bottoming", "plan_level", "flow", "index_level", "congress"}
    problems = [f"missing alert kinds: {sorted(need - kinds)}"] if need - kinds else []
    problems += problems_pb
    if not mails:
        problems.append("no mail was produced")
    if "[Position]" not in "".join(v for k, v in texts.items() if k.startswith("analysis_")):
        problems.append("the [Position] line is missing from the analysis page")
    for name, text in texts.items():
        left = sorted(set(CJK.findall(text)))
        if left:
            problems.append(f"{name}: " + " | ".join(left[:12]))
    print("\n".join(problems) if problems else "OK")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
