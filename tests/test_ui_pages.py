"""The hub's pages: the alert inbox, the overview and the side bar with its links."""
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from stockdesk import paths
from stockdesk.engine import Snapshot
from stockdesk.models import Alert
from stockdesk.ui import render, theme as T

NOW = time.mktime((2026, 12, 10, 12, 0, 0, 0, 0, -1))
HOUR, DAY = 3600.0, 86400.0


def _alerts() -> list[Alert]:
    long_body = "AAA 现价 101.50，跌破了支撑区。\n【现在的位置】\n· 第二行的细节只在展开后出现\nhttps://example.com/a?b=1&c=2"
    return [Alert("lvl:AAA:down:20261210", "bottoming", "AAA", "warn", "左侧破位：AAA 盘中跌破支撑区", long_body, created=NOW - 2 * HOUR),
            Alert("idx:^GSPC:down:20261210:live:user7200", "index_level", "^GSPC", "high", "标普 500 盘中跌破 7200 关键位", "标普现价 7,190。", created=NOW - 3 * HOUR),
            Alert("flow:pm:0xabc:b:20261210", "flow", "", "warn", "Polymarket 异动：某个市场", "近 60 分钟 2 笔大单。", created=NOW - 1 * HOUR),
            Alert("panic:ibkr:1", "panic", "BBB", "high", "杀跌提醒：BBB", "你在急跌之后卖出。", created=NOW - 30 * HOUR),
            Alert("funds:shvol:CCC:2026-12-08", "funds", "CCC", "info", "CCC 卖空成交占比明显高于平时", "卖空占 48%。", created=NOW - 2 * DAY),
            Alert("revenge:ibkr:2", "revenge", "AAA", "warn", "亏损后立刻再次买入", "很久以前的一笔。", created=NOW - 20 * DAY)]


def test_alert_inbox_is_one_row_per_alert_grouped_by_day_and_narrowed_by_category():
    al = _alerts()
    assert [render.alert_category(a) for a in al] == ["holdings", "market", "flow", "behaviour", "filings", "behaviour"]
    assert [a.id for a in render.fresh_alerts(al, NOW)] == [al[0].id, al[1].id, al[2].id]            # medium and high, last 24 hours

    plain = render.alerts_html(al, None)                              # no folding: every write-up in full, as before
    assert "toggle:" not in plain and "第二行的细节只在展开后出现" in plain and "很久以前的一笔" in plain

    page = render.alerts_html(al, None, 7, set(), "all", NOW)
    assert "今天" in page and "昨天" in page and "12-08 周二" in page
    assert page.index("标普 500 盘中跌破") < page.index("左侧破位：AAA") < page.index("Polymarket 异动")   # high first, then newest
    assert "AAA 现价 101.50，跌破了支撑区。" in page and "第二行的细节只在展开后出现" not in page      # one line until opened
    assert 'href="toggle:a:lvl:AAA:down:20261210"' in page and "snooze:" not in page
    assert "很久以前的一笔" not in page and "toggle:alerts:older" in page and "一周以前的 1 条" in page
    for label, n in (("全部", 6), ("持仓与计划", 1), ("我的操作", 2), ("大盘与利率", 1), ("异动", 1), ("资金与披露", 1)):
        assert f"{label} {n}" in page

    opened = render.alerts_html(al, None, 7, {"a:lvl:AAA:down:20261210", "alerts:older"}, "all", NOW)
    assert "第二行的细节只在展开后出现" in opened and "snooze:lvl:AAA:down:20261210" in opened and "很久以前的一笔" in opened
    assert '<a href="https://example.com/a?b=1&amp;c=2"' in opened                                     # a web address can be clicked

    market = render.alerts_html(al, None, 7, set(), "market", NOW)
    assert "标普 500 盘中跌破" in market and "左侧破位：AAA" not in market and "杀跌提醒" not in market
    assert "目前没有提醒" in render.alerts_html([], None, 7, set(), "all", NOW)


def test_overview_shows_what_needs_a_look_and_hides_the_account_in_privacy_mode(monkeypatch):
    snap = Snapshot(ts=NOW, alerts=_alerts())
    page = render.overview_html(snap, T.Palette(), NOW)
    assert "总览" in page and "需要你看的" in page and "持仓与计划" in page
    assert 'href="alert:lvl:AAA:down:20261210"' in page and "标普 500 盘中跌破" in page
    assert "Polymarket 异动" not in page                 # a scan hit that is not about the watchlist stays on its own page
    assert "杀跌提醒：BBB" in page                       # yesterday's, within 36 hours
    assert "卖空成交占比" not in page and "亏损后立刻再次买入" not in page       # a note, and an old one
    assert "全部提醒（6）" in page and "page:alerts" in page
    monkeypatch.setattr(T, "PRIVATE", True)
    hidden = render.overview_html(snap, T.Palette(), NOW)
    assert "杀跌提醒：BBB" not in hidden and "标普 500 盘中跌破" in hidden       # the user's own trades are not shown


def test_hub_side_bar_follows_use_and_every_kind_of_link_works(monkeypatch, tmp_path):
    from PySide6.QtCore import Qt, QUrl
    from PySide6.QtWidgets import QApplication
    from stockdesk.ui import hub as hubmod
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(paths, "USER_CONFIG", tmp_path / "config.yaml")
    monkeypatch.setattr(paths, "RH_IMPORT_DIR", tmp_path / "imports")
    monkeypatch.setattr(hubmod.credentials, "has_secret", lambda name: False)
    monkeypatch.setattr(render.time, "time", lambda: NOW)
    w = hubmod.HubWindow(T.Palette())
    assert hubmod.TABS[:2] == ["overview", "alerts"] and hubmod.TABS[-1] == "sources" and set(hubmod.TABS) == set(hubmod.TITLES)
    assert w.stack.count() == len(hubmod.TABS) and w.page() == "overview"
    heads = [w.nav.item(i).text() for i in range(w.nav.count()) if not w.nav.item(i).data(Qt.UserRole)]
    assert heads == ["今天", "我的持仓", "市场", "设置"]

    w.set_snapshot(Snapshot(ts=NOW, alerts=_alerts()))
    assert w._items["alerts"].text().endswith("3")                    # the badge counts what is new, not the backlog of 6
    w._link(QUrl("alert:idx:^GSPC:down:20261210:live:user7200"), "overview")        # an id with "^" survives the link
    assert w.page() == "alerts" and "a:idx:^GSPC:down:20261210:live:user7200" in w._open
    assert "标普现价 7,190。" in w.alerts.toPlainText() and "稍后提醒（7 天）" in w.alerts.toPlainText()
    w._link(QUrl("toggle:a:idx:^GSPC:down:20261210:live:user7200"), "alerts")
    assert "稍后提醒（7 天）" not in w.alerts.toPlainText()
    w._link(QUrl("cat:behaviour"), "alerts")
    assert "杀跌提醒：BBB" in w.alerts.toPlainText() and "标普 500 盘中跌破" not in w.alerts.toPlainText()
    w._link(QUrl("page:bases"), "alerts")
    assert w.page() == "bases"
    got: list = []
    w.detail_requested.connect(lambda s: got.append(("detail", s)))
    w.plan_edit_requested.connect(lambda s: got.append(("plan", s)))
    w.dismiss_requested.connect(lambda s: got.append(("dismiss", s)))
    w._link(QUrl("detail:AAA"), "overview")
    w._link(QUrl("plan:DDD.KS"), "overview")
    w._link(QUrl("dismiss:panic:ibkr:1"), "alerts")
    assert got == [("detail", "AAA"), ("plan", "DDD.KS"), ("dismiss", "panic:ibkr:1")]
    w.close()
    app.processEvents()


def test_hub_draws_only_the_page_on_screen_and_drops_the_text_when_closed(monkeypatch, tmp_path):
    from PySide6.QtWidgets import QApplication
    from stockdesk.ui import hub as hubmod
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(paths, "USER_CONFIG", tmp_path / "config.yaml")
    monkeypatch.setattr(paths, "RH_IMPORT_DIR", tmp_path / "imports")
    monkeypatch.setattr(hubmod.credentials, "has_secret", lambda name: False)
    monkeypatch.setattr(render.time, "time", lambda: NOW)
    w = hubmod.HubWindow(T.Palette())
    w.set_snapshot(Snapshot(ts=NOW, alerts=_alerts()))
    assert not w.alerts.toPlainText() and not w.overview.toPlainText()           # never opened: nothing is drawn
    w.show_tab("alerts")
    assert "杀跌提醒：BBB" in w.alerts.toPlainText()
    w.set_snapshot(Snapshot(ts=NOW, alerts=[]))
    assert "杀跌提醒：BBB" not in w.alerts.toPlainText()                          # the page on screen follows the data
    w.pt_symbol.setText("AAA")
    w.set_snapshot(Snapshot(ts=NOW, alerts=_alerts()))
    w.close()
    assert not w.alerts.toPlainText()
    w.set_snapshot(Snapshot(ts=NOW, alerts=_alerts()))
    assert not w.alerts.toPlainText()                                             # closed: a refresh draws nothing
    w.show_tab("alerts")
    assert "杀跌提醒：BBB" in w.alerts.toPlainText() and w.pt_symbol.text() == "AAA"
    monkeypatch.setattr(T, "PRIVATE", True)                                       # privacy switched on: no old page shows up
    w.set_snapshot(Snapshot(ts=NOW, alerts=_alerts()))
    assert "杀跌提醒：BBB" not in w.alerts.toPlainText()
    w.close()
    app.processEvents()


def test_numpy_is_limited_to_one_thread_before_it_loads():
    import os
    import subprocess
    import sys
    env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    code = "import sys, stockdesk, os; print(os.environ['OPENBLAS_NUM_THREADS'], 'numpy' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert out.stdout.split() == ["1", "False"], out.stderr
