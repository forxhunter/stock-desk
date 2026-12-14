"""Base tracker: stages, the breakout and its loss, a failed base, the tests that count, depth helpers, the engine."""
import numpy as np
import pandas as pd
import pytest

from stockdesk import depth, insight
from stockdesk.quant import base

from conftest import make_bars
from test_engine_misc import env  # noqa: F401  (the engine fixture)


def _series(tail, n_flat=220):
    """A flat top at 200, a slide to 100, then ``tail``."""
    rng = np.random.default_rng(7)
    top = np.full(n_flat, 200.0) + rng.normal(0, 0.4, n_flat)
    slide = np.linspace(200, 100, 70)
    return make_bars(np.r_[top, slide, np.asarray(tail, float)], spread=0.004)


RALLY = np.r_[np.linspace(101, 114, 8), np.linspace(113, 105, 6)]            # first rally, then a pull-back that holds
BREAK = np.r_[RALLY, np.linspace(106, 122, 8)]                                 # ... and a close above the rally high


def test_stages_follow_the_decline_and_the_recovery():
    falling = base.state(_series([]))
    assert falling.ok and falling.stage == "falling" and falling.drop_pct > 45
    stopped = base.state(_series(np.linspace(100.5, 103, 7)))
    assert stopped.stage == "stopped" and stopped.neck != stopped.neck          # the low holds, no structure yet
    basing = base.state(_series(RALLY))
    assert basing.stage == "basing" and basing.neck == pytest.approx(114, rel=0.02) and basing.retest > basing.low
    right = base.state(_series(BREAK))
    assert right.stage == "right" and right.breakout_date is not None and right.close > right.neck
    assert {k for k, _, _ in right.tests} == set(base.TESTS)
    flat = base.state(make_bars(np.full(400, 50.0) + np.sin(np.arange(400) / 9)))
    assert flat.ok and flat.stage == "none"                                     # no decline, nothing to base from


def test_a_lost_breakout_needs_a_new_close_above_the_neckline():
    lost = base.state(_series(np.r_[BREAK, np.linspace(118, 103.5, 6)]))        # back under the retest low, above the base low
    assert lost.stage == "basing" and lost.close > lost.low
    hover = base.state(_series(np.r_[BREAK, np.linspace(118, 103.5, 6), [106, 107, 108]]))
    assert hover.stage == "basing"                                              # above the retest low again is not a breakout
    again = base.state(_series(np.r_[BREAK, np.linspace(118, 103.5, 6), np.linspace(106, 124, 7)]))
    assert again.stage == "right"


def test_transitions_name_each_step_and_a_failed_base():
    steps, prev = [], None
    full = _series(np.r_[BREAK, np.linspace(120, 92, 12)])                      # ... then it falls through the low
    for k in range(60, -1, -1):
        st = base.state(full.iloc[:len(full) - k])
        ev, prev = base.step(prev, st)
        steps += ev
    assert steps[:3] == ["stopped", "neckline", "breakout"]
    assert steps[3:] == ["lost", "undercut", "failed"]          # an intraday undercut first, then the close that ends the base
    assert base.transition(None, base.state(_series(RALLY))) == []              # a first sight is not an event
    assert base.transition(base.state(_series(RALLY)).memo(), base.state(_series(RALLY))) == []


def test_grade_counts_only_the_core_tests():
    quick = base.state(_series(np.r_[np.linspace(101, 108, 4), [104.5], np.linspace(106, 110, 3)]))
    assert quick.stage == "right" and quick.test("time") is False and quick.test("retrace") is False
    assert quick.grade == "weak" and quick.core <= 2
    slow = _series(np.r_[np.linspace(101, 125, 14), np.linspace(124, 117, 6), np.linspace(118, 150, 30)])
    st = base.state(slow)
    assert st.test("time") and st.test("retrace") and st.core >= 2 and st.grade == ("solid" if st.core >= 3 else "weak") and "mixed" not in base.GRADES
    assert sum(1 for k, ok, _ in st.tests if k in base.CORE and ok) == st.core
    assert all(len(v) == 3 for v in base.STUDY.values()) and base.STUDY["solid"][0] < base.STUDY["weak"][0]


def test_signals_and_record_are_causal():
    bars = _series(np.r_[BREAK, np.linspace(120, 92, 12), np.linspace(93, 130, 40)])
    sig = base.signals(bars)
    assert sig and sig[0]["fail42"] is True and sig[0]["won"] is False           # the first base failed
    cut = sig[0]["t"] + 1
    assert base.signals(bars.iloc[:cut])[0]["t"] == sig[0]["t"]                  # the same bar when later bars are unknown
    rec = base.record(bars, grade=sig[0]["grade"])
    assert rec is not None and rec.n >= 1 and rec.same_n >= 1


def test_write_up_lists_tests_stage_and_void_levels():
    st = base.state(_series(BREAK))
    title, body = insight.base_alert("XYZ", st, "breakout", bars=_series(BREAK))
    assert "右侧突破" in title and "颈线" in body and "真假检验" in body and "计入评级的 4 项" in body
    assert "仅供参考的 6 项" in body and "作废条件" in body and "不是预测" in body
    assert "股 ·" not in body                                                   # no holdings in the text
    assert any("阶段" in x for x in insight.base_lines(st))


def test_option_summary_and_volume_profile():
    calls = pd.DataFrame({"strike": [100, 105, 110, 120], "openInterest": [10, 50, 400, 30], "volume": [5, 10, 100, 1],
                          "impliedVolatility": [0.5, 0.45, 0.4, 0.42]})
    puts = pd.DataFrame({"strike": [80, 90, 95, 100], "openInterest": [20, 600, 40, 10], "volume": [1, 200, 10, 5],
                         "impliedVolatility": [0.6, 0.5, 0.48, 0.46]})
    exp = f"{pd.Timestamp.now().normalize() + pd.Timedelta(days=20):%Y-%m-%d}"
    d = depth.stock_options({exp: (calls, puts)}, 101.0)
    assert d["walls"]["put"][0] == 90 and d["walls"]["call"][0] == 110
    assert d["pc_oi"] == pytest.approx(670 / 490) and d["pc_vol"] == pytest.approx(216 / 116) and 0.4 < d["iv"] < 0.5
    assert depth.stock_options({}, 100.0) == {}
    idx = pd.date_range("2026-01-05 14:30", periods=200, freq="15min")
    px = np.r_[np.full(120, 100.0), np.full(80, 110.0)]
    bars = pd.DataFrame({"open": px, "high": px + 0.2, "low": px - 0.2, "close": px, "volume": np.r_[np.full(120, 300.0), np.full(80, 100.0)]}, index=idx)
    prof = depth.volume_profile(bars, 105.0)
    assert prof["poc"] == pytest.approx(100, abs=1) and prof["above"] == pytest.approx(8000 / 44000)
    assert depth.volume_profile(bars.iloc[:10], 105.0) is None
    lines = insight.depth_lines("XYZ", 105.0, profile=prof, options={**d, "ts": 0})
    assert any("成交分布" in x for x in lines) and any("期权" in x for x in lines) and any("Level 2" in x for x in lines)


def test_engine_logs_and_alerts_every_step_for_holdings(env, monkeypatch):
    from stockdesk import headless, notify
    from stockdesk.ui import render, theme as T
    eng, market, store, _ = env
    eng.cfg.set("alerts.base.enabled", True)
    eng.cfg.set("alerts.bottoming.enabled", False)
    idx = market.daily["SPY"].index

    def put(sym, tail):
        b = _series(tail)
        b.index = idx[-len(b):]
        market.daily[sym] = b

    put("AAA", np.r_[RALLY, [106, 108, 110, 112, 117]])        # held: the last close is the first above the neckline
    put("BBB", np.r_[RALLY, [104, 103, 102, 97]])              # held: the last close is under the low of its base
    put("CCC", np.r_[RALLY, [106, 108, 110, 112, 117]])        # watched, not held: not tracked
    monkeypatch.setattr(eng, "_final_close", lambda sym, now=None: (float(eng._daily[sym]["close"].iloc[-1]), eng._daily[sym].index[-1]))
    sent = []
    monkeypatch.setattr(notify, "send", lambda s, subject, body, **k: sent.append((subject, body)))
    eng.cfg.set("notify.email", {"enabled": True, "to": "me@example.com", "smtp_host": "h", "smtp_port": 587, "username": "bot@example.com"})
    snap = eng.refresh(force=True)
    assert set(snap.bases) == {"AAA", "BBB"}
    assert snap.bases["AAA"].stage == "right" and snap.bases["AAA"].breakout_today
    al = {a.id.split(":")[2]: a for a in snap.alerts if a.id.startswith("base:")}
    assert set(al) == {"breakout", "failed"}
    assert al["breakout"].symbol == "AAA" and al["breakout"].severity == "warn" and "真假检验" in al["breakout"].body
    assert al["failed"].symbol == "BBB" and al["failed"].severity == "high" and "假筑底" in al["failed"].title
    assert any(a.id.startswith("lvl:BBB:down:") for a in snap.alerts)                     # the left-side break of key levels too
    past = [j for j in snap.base_log if j.get("past")]
    assert {j["event"] for j in past} >= {"stopped", "neckline"} and all(j["date"] < f"{idx[-1]:%Y-%m-%d}" for j in past)
    assert [j["event"] for j in snap.base_log if j["symbol"] == "BBB" and not j.get("past")][:1] == ["failed"]
    assert len(sent) == 1 and "筑底失败" in sent[0][0] and "右侧突破" in sent[0][1]
    assert "股 ·" not in sent[0][1] and "CCC" not in sent[0][1]                           # no holdings, nothing untracked
    assert "隔夜跳空" in al["breakout"].body and set(snap.stock_gaps) == {"AAA", "BBB"}
    n = len(snap.base_log)
    snap = eng.build_snapshot()
    assert len(sent) == 1 and len(snap.base_log) == n                                     # one step per finished session
    page = render.bases_html(snap, T.Palette())
    assert "记录" in page and "AAA" in page and "怎么判断的" in page and "右侧" in page
    folded = render.bases_html(snap, T.Palette(), set())              # in the hub: one row per stock until it is opened
    assert "toggle:base:AAA" in folded and "toggle:bases:how" in folded and "计入评级的 4 项" not in folded and "完整公式" not in folded
    assert "计入评级的 4 项" in render.bases_html(snap, T.Palette(), {"base:AAA"}) and "计入评级的 4 项" in page
    over = render.overview_html(snap, T.Palette())                    # the first page names the stage and links to the chart
    assert 'href="detail:AAA"' in over and "右侧突破" in over and "筑底失败" in over and "page:bases" in over
    lines = headless.base_lines(snap)
    assert any("AAA" in x and "颈线" in x for x in lines) and any("●" in x for x in lines)
    assert "【筑底跟踪】" in headless.digest(snap)[1]

    eng.cfg.set("alerts.base.scope", "watchlist")
    assert "CCC" in eng.build_snapshot().bases


def test_a_buy_plan_puts_a_stock_that_is_not_held_under_the_tracker(env, monkeypatch):
    from stockdesk import plans
    from stockdesk.ui import render, theme as T
    eng, market, store, _ = env
    eng.cfg.set("alerts.base.enabled", True)
    eng.cfg.set("alerts.bottoming.enabled", False)
    idx = market.daily["SPY"].index
    for sym, tail in (("AAA", RALLY), ("BBB", RALLY), ("CCC", np.r_[RALLY, [106, 108, 110, 112, 117]])):
        b = _series(tail)
        b.index = idx[-len(b):]
        market.daily[sym] = b
    monkeypatch.setattr(eng, "_final_close", lambda sym, now=None: (float(eng._daily[sym]["close"].iloc[-1]), eng._daily[sym].index[-1]))
    snap = eng.refresh(force=True)
    assert eng._base_symbols() == ["AAA", "BBB"] and "CCC" not in snap.bases       # watched, no plan: not tracked

    plans.save("CCC", {"kind": "build", "no_add": False, "buy_below": [104.0], "exit_below": 100.0})
    assert eng._base_symbols() == ["AAA", "BBB", "CCC"]                             # held first, then the buy plans
    snap = eng.build_snapshot()
    assert snap.get("CCC").qty == 0 and snap.bases["CCC"].stage == "right"
    assert any(a.id.startswith("base:CCC:breakout:") for a in snap.alerts)          # the neckline step of the plan is announced
    eng.cfg.set("alerts.base.fast", {"near_atr": 1000.0})                           # the fast check between two runs covers it too
    assert set(eng.near_levels(now=(idx[-1] + pd.Timedelta(hours=20, minutes=10)).timestamp())) == {"AAA", "BBB", "CCC"}
    over = render.overview_html(snap, T.Palette())
    assert 'href="detail:CCC"' in over and "未跟踪" not in over
    assert "未持仓 · 有买入计划" in render.bases_html(snap, T.Palette(), set())

    eng.cfg.set("alerts.base.plans", False)                                         # the setting that turns it off
    assert eng._base_symbols() == ["AAA", "BBB"]
    eng.cfg.set("alerts.base.plans", True)
    plans.save("CCC", {"kind": "reduce"})                                           # a plan to sell is no reason to track
    assert eng._base_symbols() == ["AAA", "BBB"]
    assert "未跟踪" in render.overview_html(eng.build_snapshot(), T.Palette())
    plans.save("CCC", {"kind": "", "follow": "SPY"})                                # buy levels count without the kind,
    assert eng._base_symbols() == ["AAA", "BBB", "CCC", "SPY"]                      # and so does the stock they are written in
    plans.save("ZZZ", {"kind": "build", "buy_below": [10.0]})                       # not on the watchlist: no bars, not tracked
    assert "ZZZ" not in eng._base_symbols()


def test_fast_check_fetches_only_near_a_level_and_backs_off(env, monkeypatch):
    from stockdesk import headless, notify, remote
    from stockdesk.adapters.base import RateLimited
    from stockdesk.engine import Engine
    eng, market, store, _ = env
    eng.cfg.set("alerts.base.enabled", True)
    eng.cfg.set("alerts.bottoming.enabled", False)
    final = lambda e: (lambda sym, now=None: (float(e._daily[sym]["close"].iloc[-1]), e._daily[sym].index[-1]))
    monkeypatch.setattr(eng, "_final_close", final(eng))
    sent = []
    monkeypatch.setattr(notify, "send", lambda s, subject, body, **k: sent.append((subject, body)))
    eng.cfg.set("notify.email", {"enabled": True, "to": "me@example.com", "smtp_host": "h", "smtp_port": 587, "username": "bot@example.com"})
    eng.refresh(force=True)                                    # the full run fills the local cache
    before = {a.id for a in store.load_alerts(include_hidden=True)}
    n_sent = len(sent)
    asked = []
    real = market.intraday
    monkeypatch.setattr(market, "intraday", lambda symbols: asked.append(sorted(symbols)) or real(symbols))
    open_now = (market.daily["AAA"].index[-1] + pd.Timedelta(hours=20, minutes=10)).timestamp()
    import time as _time                                       # the bars end on the last business day: "today" is that day here
    real_strftime = _time.strftime
    monkeypatch.setattr("stockdesk.engine.time.strftime", lambda fmt, *t: real_strftime(fmt, *(t or (_time.localtime(open_now),))))

    def fresh():                                               # a new process: nothing in memory, no broker call
        e = Engine(eng.cfg, store, eng.watchlist, market)
        monkeypatch.setattr(e, "sync_brokers", lambda force=False: pytest.fail("the fast check must not call a broker"))
        monkeypatch.setattr(e, "_final_close", final(e))
        return e

    eng.cfg.set("alerts.base.fast", {"near_atr": 0.0})
    r = fresh().fast_check(open_now)
    assert r["near"] == {} and r["fetched"] == 0 and asked == [] and r["snap"] is None      # far from every level: no request

    eng.cfg.set("alerts.base.fast", {"near_atr": 1000.0})
    e = fresh()
    assert e.fast_check(open_now + 3 * 86400)["near"] == {} and asked == []                 # market not trading: no request
    near = e.near_levels(e.watchlist.merge_positions([]), open_now)
    assert set(near) == {"AAA", "BBB"} and all(v["atr"] >= 0 and v["level"] for v in near.values())   # held stocks only

    crash = market.daily["BBB"].copy()                         # BBB falls through its key levels between two full runs
    crash.iloc[-1, crash.columns.get_loc("close")] = float(crash["close"].min()) * 0.8
    market.daily["BBB"] = crash
    r = fresh().fast_check(open_now)
    assert asked == [["AAA", "BBB"]] and r["fetched"] == 2                                  # one request, near stocks only
    new = [a for a in r["alerts"] if a not in before]
    assert any(a.startswith("lvl:BBB:down:") for a in new) and len(sent) == n_sent + 1      # raised and mailed at once
    stats = store.get_meta("fast:stats")
    assert sum(d.get("fetches", 0) for d in stats.values()) == 1 and r["snap"].fast.get("fetches") == 1

    market.fail = RateLimited("limited")
    r = fresh().fast_check(open_now)
    assert r["limited"] and r["fetched"] == 0 and store.get_meta("fast:backoff") > open_now
    market.fail = None
    n = len(asked)
    assert fresh().fast_check(open_now + 60)["near"] == {} and len(asked) == n               # paused after the rate limit
    assert fresh().fast_check(open_now + 31 * 60)["fetched"] == 2                           # and back half an hour later
    assert sum(d.get("limited", 0) for d in store.get_meta("fast:stats").values()) == 1
    assert "快扫" in "\n".join(headless.base_lines(fresh().build_snapshot()))

    lines = remote.cron_line(remote.settings({"host": "me@box", "dir": "sd"})).split("\n")
    assert len(lines) == 2 and lines[1].startswith("1-59/2 ") and " fast " in lines[1] and "flock -n" in lines[1]
    assert lines[0].startswith("*/10 ") and " tick " in lines[0] and all(x.endswith(remote.MARK) for x in lines)


def test_weak_grade_is_named_little_evidence_and_shows_how_often_it_held():
    b = base.state(_series(np.r_[np.linspace(101, 108, 4), np.linspace(107, 103, 3), np.linspace(104, 110, 3)]))
    assert b.stage == "right" and b.grade == "weak" and b.grade_text == "证据不足"
    text = "\n".join(insight.base_tests(b))
    assert "65% 守住了低点" in text and "35%" in text and "不等于假突破" in text and "疑似假筑底" not in text
    assert "65% 守住了低点" in insight.base_first("AAA", b, "breakout", None)


def _gap_bars(last_gap, n=400, seed=5):
    """Sessions that open ±0.5 % or so from the previous close; every tenth gaps up 4 % and then falls back 3 %."""
    rng = np.random.default_rng(seed)
    close, rows = 100.0, []
    for i in range(n):
        big = i % 10 == 0
        g = 0.04 if big else rng.normal(0, 0.004)
        if i == n - 1:
            g = last_gap
        o = close * (1 + g)
        c = o * (1 - 0.03 if big else 1 + rng.normal(0, 0.003))
        rows.append((o, max(o, c) * 1.001, min(o, c) * 0.999, c, 1e6))
        close = c
    return pd.DataFrame(rows, columns=["open", "high", "low", "close", "volume"], index=pd.bdate_range("2024-01-02", periods=n))


def test_overnight_gap_is_ranked_against_the_stocks_own_gaps():
    from stockdesk.quant import gaps
    bars = _gap_bars(0.05)
    g = gaps.state(bars)
    assert g.ok and g.gap == pytest.approx(0.05) and g.rank == 1.0 and g.notable and g.n_hist == 398
    assert g.prev_close == pytest.approx(float(bars["close"].iloc[-2])) and g.open == pytest.approx(float(bars["open"].iloc[-1]))
    assert g.n == 39 and g.reversed == 1.0 and g.day_median == pytest.approx(-0.03) and g.worst == pytest.approx(-0.03)
    assert g.fill == 0.0 and not g.filled                         # a 3 % fall after a 4 % gap never reached the previous close
    text = "\n".join(insight.gap_lines(g))
    assert "+5.00%" in text and "100% 的跳空都大" in text and "39 次" in text and "100% 当天反向走" in text and "抛硬币" in text
    assert "+5.0%" in insight.gap_brief(g)

    small = gaps.state(_gap_bars(0.001))
    assert small.ok and not small.notable and insight.gap_brief(small) == ""
    assert len(insight.gap_lines(small)) == 3 and "同方向" not in "\n".join(insight.gap_lines(small))
    down = gaps.state(_gap_bars(-0.05))
    assert down.notable and down.n < 8 and down.reversed is None and "太少" in "\n".join(insight.gap_lines(down))
    calm = bars.copy()                                             # a fund that hardly moves: its largest gap is still nothing
    calm["open"] = calm["close"].shift(1).fillna(calm["close"]) * (1 + np.where(np.arange(len(calm)) == len(calm) - 1, 0.0005, 0.0001))
    assert gaps.state(calm).rank == 1.0 and not gaps.state(calm).notable
    assert gaps.state(bars.iloc[:50]).ok is False and insight.gap_lines(gaps.state(None)) == []
    assert gaps.state(bars.iloc[:-1]).gap != g.gap                 # causal: the last session only


def test_downtrend_line_through_the_last_two_lower_swing_highs():
    h = np.array([10, 11, 12, 11, 10, 9, 10, 11, 10, 9, 8, 9, 10, 9, 8, 7, 8, 9.0])
    p1, p2, s = base.downtrend(h, len(h) - 1, k=2, window=40)
    assert (p1, p2) == (7, 12) and s == -0.2
    up = np.array([10, 9, 8, 9, 10, 9, 8, 9, 11, 10, 9, 10, 9.5, 9.0])
    assert base.downtrend(up, len(up) - 1, k=2, window=40)[2] > 0
    assert base.downtrend(h[:6], 5, k=2) is None
    assert "tline" in base.AUX and "tline" not in base.CORE
