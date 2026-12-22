"""HTML builders for the rich-text panels (Qt rich text subset). Pure functions, no widgets."""
from __future__ import annotations

import html
import math
import re
import time
from datetime import datetime

from ..engine import Snapshot, TickerView
from ..i18n import L
from ..insight import is_head
from ..models import Alert, MarketOdds, NewsItem
from ..quant import optimizer
from ..quant.analysis import DISCLAIMER
from . import theme as T

esc = html.escape
_TD = f'style="padding:5px 10px; border-bottom:1px solid {T.LINE};"'
_TH = f'style="padding:5px 10px; color:{T.SUB}; font-weight:normal; border-bottom:1px solid {T.LINE};" align="left"'


def _h(title: str, sub: str = "") -> str:
    s = f'<span style="color:{T.SUB}; font-size:9pt;">　{esc(sub)}</span>' if sub else ""
    return f'<p style="margin:16px 0 6px 0; font-size:11.5pt; font-weight:bold;">{esc(title)}{s}</p>'


def _note(text: str, color: str = T.SUB) -> str:
    return f'<p style="margin:4px 0; color:{color}; font-size:9pt; line-height:140%;">{text}</p>'


def _span(text: str, color: str, bold: bool = False) -> str:
    return f'<span style="color:{color};{" font-weight:bold;" if bold else ""}">{text}</span>'


def _bar(score: float, pal: T.Palette, cells: int = 5) -> str:
    """A five-cell strength gauge, coloured by direction."""
    n = max(0, min(cells, int(round(abs(score) * cells))))
    return (f'<span style="color:{pal.sign(score)};">{"■" * n}</span>'
            f'<span style="color:{T.LINE};">{"■" * (cells - n)}</span>')


def disclaimer_html() -> str:
    return _note(L(f"⚠ {esc(DISCLAIMER)} 本程序只读取数据，不会也不能下单。",
                   f"⚠ {esc(DISCLAIMER)} This program only reads data; it does not and cannot place orders."), T.AMBER)


# ---- ticker detail ---------------------------------------------------------------------------

def analysis_html(v: TickerView, pal: T.Palette, ref=None) -> str:
    a = v.analysis
    out = [disclaimer_html()]
    if not a or not a.ok:
        out.append(_note(esc(a.headline if a else L("暂无数据（行情源还没有返回这只股票的历史）。", "No data (the quote source has not returned history for this stock yet)."))))
        return "".join(out)
    col = pal.stance(a.stance)
    out.append(f'<p style="margin:10px 0 2px 0; font-size:15pt; font-weight:bold; color:{col};">{a.stance}'
               f'<span style="font-size:10pt; color:{T.SUB}; font-weight:normal;">{L(f"　综合分 {a.composite:+.2f}（−1 ~ +1）", f"  composite score {a.composite:+.2f} (−1 to +1)")}</span></p>')
    out.append(_note(esc(a.headline), T.TEXT))

    out.append(_h(L("信号拆解", "Signal breakdown"), L("每一项的输入数据都列在右侧", "the inputs of each item are listed on the right")))
    rows = [L(f"<tr><th {_TH}>信号</th><th {_TH}>判断</th><th {_TH}>强度</th><th {_TH}>依据</th></tr>",
              f"<tr><th {_TH}>Signal</th><th {_TH}>Reading</th><th {_TH}>Strength</th><th {_TH}>Basis</th></tr>")]
    for s in a.signals:
        rows.append(f"<tr><td {_TD}>{esc(s.name)}</td><td {_TD}>{_span(esc(s.label), pal.sign(s.score), True)}</td>"
                    f"<td {_TD}>{_bar(s.score, pal)} <span style='color:{T.SUB}; font-size:8.5pt;'>{s.score:+.2f}</span></td>"
                    f"<td {_TD}><span style='color:{T.SUB};'>{esc(s.detail)}</span></td></tr>")
    out.append(f'<table cellspacing="0" width="100%">{"".join(rows)}</table>')

    if a.range is not None:
        out.append(range_html(a.range, pal))
    if ref is not None:
        out.append(reference_html({v.symbol: ref}, pal))

    out.append(_h(L("参考思路与风险位", "Reference view and risk levels")))
    for line in a.rationale:
        if line.startswith((L("【持仓】", "[Position]"), L("【跟踪止损", "[Trailing-stop"), L("【参考思路】", "[Reference view]"),
                            L("【若新建仓", "[Reference levels if"), L("【仓位上限】", "[Position cap]"))):
            tag, rest = line.split(L("】", "]"), 1)
            if T.PRIVATE and tag in (L("【持仓", "[Position"), L("【跟踪止损参考", "[Trailing-stop reference"), L("【仓位上限", "[Position cap")):
                rest = L("隐私模式下已隐藏。", "Hidden in privacy mode.")
            out.append(f'<p style="margin:5px 0; line-height:145%;">{_span(esc(tag + L("】", "]")), T.BLUE, True)}{esc(rest)}</p>')
    if v.levels_src == "user" and not T.PRIVATE:
        out.append(_note(L(f"小组件进度条使用的是你自己设定的止损 {T.price(v.stop)} / 目标 {T.price(v.target)}。",
                           f"The widget progress bar uses the stop {T.price(v.stop)} / target {T.price(v.target)} that you set yourself.")))

    out.append(_h(L("历史回测", "Historical backtest"), L("同一只股票 · 默认参数 · 信号次日开盘成交 · 已扣成本", "same stock · default parameters · filled at next open after the signal · costs deducted")))
    rows = [L(f"<tr><th {_TH}>规则</th><th {_TH}>现在</th><th {_TH} align='right'>交易数</th><th {_TH} align='right'>胜率 (95% 区间)</th>"
              f"<th {_TH} align='right'>累计</th><th {_TH} align='right'>买入持有</th><th {_TH} align='right'>最大回撤</th>"
              f"<th {_TH} align='right'>夏普</th><th {_TH}>提示</th></tr>",
              f"<tr><th {_TH}>Rule</th><th {_TH}>Now</th><th {_TH} align='right'>Trades</th><th {_TH} align='right'>Win rate (95% CI)</th>"
              f"<th {_TH} align='right'>Total</th><th {_TH} align='right'>Buy &amp; hold</th><th {_TH} align='right'>Max drawdown</th>"
              f"<th {_TH} align='right'>Sharpe</th><th {_TH}>Note</th></tr>")]
    for b in a.backtests:
        if not b.n_bars:
            rows.append(f"<tr><td {_TD}>{esc(b.label)}</td><td {_TD} colspan='8'><span style='color:{T.DIM};'>{esc(' '.join(b.notes))}</span></td></tr>")
            continue
        hr = "—" if b.hit_rate is None else L(f"{b.hit_rate*100:.0f}%（{b.hit_ci[0]*100:.0f}–{b.hit_ci[1]*100:.0f}%）",
                                              f"{b.hit_rate*100:.0f}% ({b.hit_ci[0]*100:.0f}–{b.hit_ci[1]*100:.0f}%)")
        star = " ★" if a.evidence is b else ""
        now = _span(L("持有", "Holding"), pal.up) if b.in_position_now else _span(L("空仓", "Flat"), T.DIM)
        rows.append(
            f"<tr><td {_TD}><b>{esc(b.label)}{star}</b><br><span style='color:{T.DIM}; font-size:8.5pt;'>{esc(b.rule)}</span></td>"
            f"<td {_TD}>{now}</td><td {_TD} align='right'>{b.n_trades}</td><td {_TD} align='right'>{hr}</td>"
            f"<td {_TD} align='right'>{_span(T.pct(b.total_return*100, 0), pal.sign(b.total_return))}</td>"
            f"<td {_TD} align='right'>{T.pct(b.bh_return*100, 0)}</td>"
            f"<td {_TD} align='right'>{b.max_dd*100:.0f}%<span style='color:{T.DIM};'> / {b.bh_max_dd*100:.0f}%</span></td>"
            f"<td {_TD} align='right'>{b.sharpe:.2f}</td>"
            f"<td {_TD}><span style='color:{T.AMBER}; font-size:8.5pt;'>{esc(' '.join(b.notes))}</span></td></tr>")
    out.append(f'<table cellspacing="0" width="100%">{"".join(rows)}</table>')
    out.append(_note(L("★ = 与当前信号最接近、被用来估算凯利仓位的规则。最大回撤一栏为 策略 / 买入持有。",
                       "★ = the rule closest to the current signal, used to estimate the Kelly position size. The max drawdown column shows strategy / buy & hold.")))

    if v.news or v.odds:
        out.append(research_html(v.news, v.odds, compact=True))

    out.append(_h(L("请记住这些局限", "Keep these limitations in mind")))
    out.append("".join(_note("· " + esc(c)) for c in a.caveats))
    return "".join(out)


_RANGE_COL = {"buy": "up", "sell": "down", "breakdown": "down", "breakout_up": "up"}
_EV = {"buy": L("低吸", "buy"), "sell": L("高抛", "sell"), "stop": L("跌破止损", "stop broken"), "time": L("超时离场", "time exit")}


def range_html(r, pal: T.Palette) -> str:
    """Section for the phase-based range-trading (高抛低吸) rule."""
    out = [_h(L("震荡区间 · 高抛低吸", "Trading range · sell high, buy low"),
           L("横盘时在支撑附近低吸、阻力附近高抛；区间被突破即停用", "buy near support and sell near resistance while sideways; stop using it once the range breaks"))]
    if r.status == "short":
        out.append(_note(esc(r.detail)))
        return "".join(out)
    key = _RANGE_COL.get(r.status)
    col = getattr(pal, key) if key else (T.AMBER if r.status == "loose" else T.SUB)
    out.append(f'<p style="margin:4px 0; font-size:12pt; font-weight:bold; color:{col};">{esc(r.label)}'
               + (f'<span style="font-size:9pt; color:{T.SUB}; font-weight:normal;">{L("　规则当前持有低吸仓位", "  the rule currently holds a buy-zone position")}</span>'
                  if r.in_trade else "") + "</p>")
    out.append(f'<p style="margin:4px 0; line-height:145%;">{esc(r.detail)}</p>')
    if r.buy_band:
        rows = [L(f"<tr><th {_TH}>位置</th><th {_TH} align='right'>价格</th><th {_TH}>含义</th></tr>",
                  f"<tr><th {_TH}>Level</th><th {_TH} align='right'>Price</th><th {_TH}>Meaning</th></tr>")]
        for name, val, meaning, c in (
                (L("突破位", "Breakout"), f"{r.breakout:.2f}", L("收盘站上 = 向上突破，区间作废", "close above = upside breakout, range void"), T.SUB),
                (L("高抛区", "Sell zone"), f"{r.sell_band[0]:.2f} – {r.sell_band[1]:.2f}", L("区间上沿 20%：卖出 / 减仓参考", "top 20% of the range: reference for selling / trimming"), pal.down),
                (L("低吸区", "Buy zone"), f"{r.buy_band[0]:.2f} – {r.buy_band[1]:.2f}", L("区间下沿 20%：买入参考", "bottom 20% of the range: reference for buying"), pal.up),
                (L("失效位", "Invalidation"), f"{r.stop:.2f}", L("收盘跌破 = 区间跌破，止损参考", "close below = range breakdown, stop reference"), T.SUB)):
            rows.append(f"<tr><td {_TD}>{_span(name, c, True)}</td><td {_TD} align='right'>{val}</td>"
                        f"<td {_TD}><span style='color:{T.SUB};'>{meaning}</span></td></tr>")
        out.append(f'<table cellspacing="0" width="100%">{"".join(rows)}</table>')
    p = r.params
    out.append(_note(L(f"检测依据：最近 {int(p.get('lookback', 60))} 日 · 走势效率 {r.er:.2f}（≤{p.get('max_er', 0.3):g} 才算震荡）"
                       f" · 回归漂移 {r.drift*100:.0f}% 区间宽度（≤{p.get('max_drift', 0.5)*100:.0f}%）"
                       f" · 下沿 / 上沿测试 {r.touches[0]} / {r.touches[1]} 次 · ATR {r.atr:.2f}",
                       f"Detection basis: last {int(p.get('lookback', 60))} days · efficiency ratio {r.er:.2f} (≤{p.get('max_er', 0.3):g} counts as ranging)"
                       f" · regression drift {r.drift*100:.0f}% of range width (≤{p.get('max_drift', 0.5)*100:.0f}%)"
                       f" · lower / upper edge tests {r.touches[0]} / {r.touches[1]} · ATR {r.atr:.2f}")))
    recent = r.events[-4:]
    if recent:
        out.append(_note(L("规则最近的信号：", "Recent rule signals: ") + L("；", "; ").join(f"{_EV.get(e.kind, e.kind)} @ {e.price:.2f}" for e in recent)
                         + L("（图上 ▲ 低吸、▼ 高抛 / 离场；完整历史表现见下方回测表“震荡区间高抛低吸”一行）",
                             " (on the chart ▲ = buy, ▼ = sell / exit; for the full history see the \"Trading range · sell high, buy low\" row of the backtest table below)")))
    out.append(_note(L("高抛低吸只在横盘阶段有效；趋势行情里它会反复在“支撑”处买入下跌的股票。"
                       "所以区间一旦被跌破，规则要求止损并停用，而不是继续摊低成本。",
                       "Selling high and buying low only works while the price moves sideways; in a trend it keeps buying a falling stock at \"support\". "
                       "So once the range breaks, the rule calls for a stop-out and stops itself, rather than averaging down."), T.AMBER))
    return "".join(out)


# ---- research / prediction markets -----------------------------------------------------------

def _chg(x: float | None, pal: T.Palette | None = None) -> str:
    if x is None:
        return f'<span style="color:{T.DIM};">—</span>'
    pts = x * 100
    col = T.SUB if abs(pts) < 0.05 else (T.BLUE if pts > 0 else T.AMBER)
    return f'<span style="color:{col};">{"+" if pts >= 0 else "−"}{abs(pts):.1f}</span>'


def pm_html(rep) -> str:
    """Polymarket markets on the watched stocks: per stock the nearest daily up / down odds, then the large bets."""
    from .. import pmstock
    if not rep:
        return ""
    ms, bs = pmstock.from_dict(rep)
    out = [_h(L("自选股的 Polymarket 盘口", "Polymarket markets on your stocks"), L("按股票代码 · 每天记录一次概率 · 只读", "by ticker · odds recorded daily · read-only"))]
    summ = rep.get("summary") or {}
    if summ:
        rows = [L(f"<tr><th {_TH}>股票</th><th {_TH} align='right'>市场数</th><th {_TH} align='right'>24h 成交</th><th {_TH}>最近的当日涨跌盘</th><th {_TH} align='right'>押涨概率</th><th {_TH} align='right'>该盘成交</th></tr>",
                  f"<tr><th {_TH}>Stock</th><th {_TH} align='right'>Markets</th><th {_TH} align='right'>24h volume</th><th {_TH}>Nearest daily up / down</th><th {_TH} align='right'>Up</th><th {_TH} align='right'>Its volume</th></tr>")]
        for sym, s in sorted(summ.items(), key=lambda kv: -kv[1]["volume_24h"]):
            u = s.get("updown") or {}
            rows.append(f"<tr><td {_TD}><b>{esc(sym)}</b></td><td {_TD} align='right'>{s['n']}</td><td {_TD} align='right'>{T.compact(s['volume_24h'])}</td>"
                        f"<td {_TD}>{esc(u.get('end', '—'))}</td><td {_TD} align='right'>{'—' if not u else f'{u[chr(117) + chr(112)] * 100:.0f}%'}</td>"
                        f"<td {_TD} align='right'>{'—' if not u else T.compact(u.get('volume') or 0)}</td></tr>")
        out.append(f'<table cellspacing="0" width="100%">{"".join(rows)}</table>')
    if bs:
        out.append(_note(L(f"24 小时内的大额下注（{len(bs)} 笔）：", f"Large bets in the last 24 hours ({len(bs)}):")))
        for b in bs[:12]:
            out.append(f'<p style="margin:2px 0 2px 10px;"><a href="https://polymarket.com/event/{esc(b.event)}" style="color:{T.TEXT}; text-decoration:none;">{esc(pmstock.bet_line(b))}</a></p>')
    else:
        out.append(_note(L("24 小时内没有达到门槛的大额下注。", "No bet above the threshold in the last 24 hours.")))
    out.append(_note(L("个股预测市场很小（一天几十到几千美元），几千美元就能明显推动价格；概率是下注者的定价，不是预测，也不是买卖建议。门槛见 data/config.yaml 的 pmstock。",
                       "Single-stock prediction markets are small (tens to a few thousand dollars a day) and a few thousand dollars moves them; the odds are what bettors pay, "
                       "not a forecast and not a recommendation. Thresholds: pmstock in data/config.yaml.")))
    return "".join(out)


def research_html(news: list[NewsItem], odds: list[MarketOdds], compact: bool = False, status: dict | None = None, pm: dict | None = None) -> str:
    out = []
    if not compact:
        out.append(_note(L("这些是背景信息，和量化建议并列展示，供你自己判断；它们不会自动触发任何建议或提醒。"
                           "预测市场价格反映的是下注者的定价，流动性差的市场尤其不可靠。",
                           "This is background information shown next to the quantitative signals for your own judgement; it never triggers any suggestion or alert by itself. "
                           "Prediction-market prices reflect what bettors are paying, and thin markets are especially unreliable."), T.AMBER))
    out.append(_h(L("预测市场概率", "Prediction-market odds"), L("Polymarket 公开行情 · 只读", "Polymarket public quotes · read-only")))
    if odds:
        rows = [L(f"<tr><th {_TH}>主题</th><th {_TH}>市场</th><th {_TH} align='right'>概率 (Yes)</th>"
                  f"<th {_TH} align='right'>1日</th><th {_TH} align='right'>1周</th><th {_TH} align='right'>1月</th>"
                  f"<th {_TH} align='right'>24h 成交</th><th {_TH} align='right'>总成交</th><th {_TH}>到期</th></tr>",
                  f"<tr><th {_TH}>Topic</th><th {_TH}>Market</th><th {_TH} align='right'>Probability (Yes)</th>"
                  f"<th {_TH} align='right'>1d</th><th {_TH} align='right'>1w</th><th {_TH} align='right'>1m</th>"
                  f"<th {_TH} align='right'>24h volume</th><th {_TH} align='right'>Total volume</th><th {_TH}>Ends</th></tr>")]
        for o in odds[: 6 if compact else 40]:
            tick = f' <span style="color:{T.BLUE}; font-size:8.5pt;">[{esc(",".join(o.tickers))}]</span>' if o.tickers else ""
            rows.append(
                f"<tr><td {_TD}><span style='color:{T.SUB};'>{esc(o.label)}</span></td>"
                f"<td {_TD}><a href='{esc(o.url)}' style='color:{T.TEXT}; text-decoration:none;'>{esc(o.question)}</a>{tick}</td>"
                f"<td {_TD} align='right'><b>{o.prob*100:.1f}%</b></td><td {_TD} align='right'>{_chg(o.change_1d)}</td>"
                f"<td {_TD} align='right'>{_chg(o.change_1w)}</td><td {_TD} align='right'>{_chg(o.change_1m)}</td>"
                f"<td {_TD} align='right'>{T.compact(o.volume_24h)}</td><td {_TD} align='right'>{T.compact(o.volume)}</td>"
                f"<td {_TD}><span style='color:{T.SUB};'>{esc(o.end_date)}</span></td></tr>")
        out.append(f'<table cellspacing="0" width="100%">{"".join(rows)}</table>')
        out.append(_note(L("变化列的单位是百分点。可在 data/config.yaml 的 research.polymarket.keywords / slugs 里固定你关心的主题。",
                           "The change columns are in percentage points. Pin the topics you care about in research.polymarket.keywords / slugs in data/config.yaml.")))
    else:
        out.append(_note(L("暂无数据（未启用、离线，或没有匹配的市场）。", "No data (disabled, offline, or no matching markets).")))

    if pm and not compact:
        out.append(pm_html(pm))
    out.append(_h("SemiAnalysis", L("semianalysis.com 公开 RSS · 仅标题与摘要", "semianalysis.com public RSS · titles and summaries only")))
    if news:
        for n in news[: 6 if compact else 40]:
            day = datetime.fromtimestamp(n.published).strftime("%Y-%m-%d") if n.published else ""
            tick = "".join(f' <span style="color:{T.BLUE}; font-size:8.5pt;">[{esc(t)}]</span>' for t in n.tickers)
            out.append(f'<p style="margin:9px 0 1px 0;"><a href="{esc(n.link)}" style="color:{T.TEXT}; text-decoration:none; '
                       f'font-weight:bold;">{esc(n.title)}</a>{tick}'
                       f'<span style="color:{T.DIM}; font-size:8.5pt;">　{day}</span></p>')
            if n.summary and not compact:
                out.append(_note(esc(n.summary)))
        out.append(_note(L("点击标题在浏览器打开原文。付费内容需要你自己的订阅，本程序不会绕过付费墙。",
                           "Click a title to open the original in your browser. Paid content needs your own subscription; this program does not bypass paywalls.")))
    else:
        out.append(_note(L("暂无相关文章。", "No related articles.") if compact else L("暂无数据（未启用或离线）。", "No data (disabled or offline).")))
    return "".join(out)


# ---- unusual-activity scan ---------------------------------------------------------------------

def rates_html(rates) -> str:
    from .. import treasury
    if not rates:
        return ""
    out = []
    if rates.get("ten_state"):
        t = rates["ten_state"]
        out.append(_h(L("10 年期美债警告线", "10-year Treasury warning line"), L(f"高于 {t['above']:g}% 警告 · 低于 {t['below']:g}% 解除", f"on above {t['above']:g}% · off below {t['below']:g}%")))
        out.append(f'<p style="margin:4px 0 6px 10px; color:{T.RED if t["on"] else T.TEXT};">{esc(treasury.ten_line(t))}</p>')
        out.append(_note(esc(treasury.ten_basis(t))))
    if rates.get("liquidity"):
        from .. import liquidity
        lq = rates["liquidity"]
        out.append(_h(L("系统资金", "System liquidity"), L("纽约联储、美国财政部公开数据 · 晚一个工作日", "New York Fed and US Treasury public data · one business day old")))
        out.append(f'<p style="margin:4px 0 6px 10px;">{esc(liquidity.line(lq))}</p>')
        for key, _ in lq.get("warn") or []:
            out.append(_note(esc(liquidity.MEANING[key]), T.AMBER))
        out.append(_note(esc(liquidity.BASIS)))
    out.append(_h(L("美债收益率与拍卖", "Treasury yields and auctions"), L("美国财政部公开数据 · 尾差为估算", "US Treasury public data · the tail is an estimate")))
    if rates.get("summary"):
        out.append(f'<p style="margin:4px 0 6px 10px;">{esc(treasury.curve_line(rates["summary"]))}</p>')
    head = "".join(f"<th {_TH} align='{'left' if n < 2 else 'right'}'>{x}</th>" for n, x in enumerate(
        (L("拍卖日", "Date"), L("期限", "Term"), L("中标收益率", "High yield"), L("倍数", "Bid-to-cover"), L("间接", "Indirect"),
         L("直接", "Direct"), L("一级交易商", "Dealers"), L("尾差估算", "Tail est."), L("结论", "Reading"))))
    rows = []
    col = {"weak": T.RED, "strong": T.GREEN, "normal": T.SUB}
    pc = lambda x: "—" if x is None else f"{x * 100:.1f}%"
    for d in reversed((rates.get("auctions") or [])[-10:]):
        rows.append(f"<tr><td {_TD}>{esc(d['date'][5:])}</td><td {_TD}>{esc(d['term'])}{L('（续）', ' (re)') if d.get('reopening') else ''}</td>"
                    f"<td {_TD} align='right'>{d['high']:.3f}%</td><td {_TD} align='right'>{'—' if d.get('btc') is None else f'{d[chr(98) + chr(116) + chr(99)]:.2f}'}</td>"
                    f"<td {_TD} align='right'>{pc(d.get('indirect'))}</td><td {_TD} align='right'>{pc(d.get('direct'))}</td><td {_TD} align='right'>{pc(d.get('dealer'))}</td>"
                    f"<td {_TD} align='right'>{'—' if d.get('tail') is None else f'{d[chr(116) + chr(97) + chr(105) + chr(108)]:+.1f}bp'}</td>"
                    f"<td {_TD} align='right'>{_span(treasury.VERDICT.get(d.get('verdict'), ''), col.get(d.get('verdict'), T.SUB))}</td></tr>")
    out.append(f'<table cellspacing="0" width="100%"><tr>{head}</tr>{"".join(rows)}</table>')
    out.append(_note(L("倍数 = 投标总额 / 发行额。间接投标人多为通过交易商投标的海外和国内机构，直接投标人是直接向财政部投标的机构，一级交易商承接的是别人没买走的部分（占比高 = 需求弱）。"
                       "尾差估算 = 中标收益率与当日同期限曲线收益率的差，再减去这个差在近 6 次的平均；正数表示要多给收益率才卖得出去。",
                       "Bid-to-cover = bids / amount sold. Indirect bidders are mostly foreign and domestic institutions bidding through dealers; direct bidders bid with the "
                       "Treasury directly; primary dealers take what others did not (a high share = weak demand). Tail estimate = the gap between the high yield and the "
                       "day's curve yield for the term, minus that gap's average over the last 6 auctions; positive means it took a higher yield to sell.")))
    return "".join(out)


def funds_html(rep, pal: T.Palette, watch: set[str] | None = None) -> str:
    from .. import funds
    out = [_note(L("对冲基金和大户在做什么，全部来自<b>公开记录</b>（CFTC、FINRA、SEC）。这些机构不用实时公开交易，所以<b>每条都写明数据截至哪天、晚了几天</b>。"
                   "只是信号，不是买卖建议。", "What hedge funds and large holders are doing, all from <b>public records</b> (CFTC, FINRA, SEC). They do not publish trades "
                   "in real time, so <b>every line says what date it describes and how many days old it is</b>. Signals only, not recommendations."), T.AMBER)]
    if rep is None:
        return "".join(out) + _note(L("已关闭（data/config.yaml 里 funds.enabled）。", "Off (funds.enabled in data/config.yaml)."))
    if not rep.get("ts"):
        return "".join(out) + _note(L("还没有数据，第一次读取会在启动后几分钟内完成。", "No data yet; the first read finishes within a few minutes of starting."))
    err = rep.get("errors") or {}
    out.append(_note(L(f"上次读取 {datetime.fromtimestamp(rep['ts']):%m-%d %H:%M}。", f"Last read {datetime.fromtimestamp(rep['ts']):%m-%d %H:%M}.")
                     + (L("　出错：", "  Errors: ") + esc(L("；", "; ").join(f"{k} {v}" for k, v in err.items())) if err else "")))
    para = lambda t, c=T.TEXT: f'<p style="margin:3px 0 3px 10px; color:{c};">{esc(t)}</p>'
    watch = watch or set()

    out.append(_h(L("期货仓位（CFTC 持仓报告 · 杠杆基金）", "Futures positioning (CFTC · leveraged funds)"), L("每周一次 · 周二的仓位，周五公布", "weekly · Tuesday's positions, published Friday")))
    cftc = list(rep.get("cftc") or [])
    for n, p in enumerate(cftc):
        col = T.AMBER if p["rank"] <= 5 or p["rank"] >= 95 else T.TEXT
        out.append(para(funds.cftc_line(p), col))
        small = lambda t: f'<p style="margin:0 0 6px 22px; color:{T.DIM}; font-size:9pt;">{esc(t)}</p>'
        if funds.cftc_change_reading(p):
            out.append(small(funds.cftc_change_reading(p)))
        reading = funds.cftc_reading(p)
        if n + 1 == len(cftc) or funds.cftc_reading(cftc[n + 1]) != reading:
            out.append(small(reading))
    if not rep.get("cftc"):
        out.append(_note(L("没有取到 CFTC 数据。", "No CFTC data.")))

    if rep.get("crowd"):
        out.append(_h(L("对冲基金重仓股对比大盘（GVIP − SPY）", "Hedge funds' favourite longs against the market (GVIP − SPY)"), L("每天收盘后", "daily, after the close")))
        c = rep["crowd"]
        out.append(para(funds.crowd_line(c), T.AMBER if c["rel"] < funds.CROWD_REL[0] else T.TEXT))
        out.append(f'<p style="margin:0 0 6px 22px; color:{T.DIM}; font-size:9pt;">{esc(funds.crowd_reading(c))}</p>')

    out.append(_h(L("空头（FINRA）", "Shorts (FINRA)"), L("空头仓位每月两次 · 每日卖空成交当晚公布", "short interest twice a month · daily short volume same evening")))
    for s in funds.shown(rep, watch):
        name = funds.label(rep, s)
        if s in (rep.get("si") or {}):
            out.append(para(funds.si_line(name, rep["si"][s])))
        if s in (rep.get("shvol") or {}):
            st = rep["shvol"][s]
            out.append(para(funds.shvol_line(name, st), T.AMBER if st["z"] >= 2 else T.SUB))
            if funds.shvol_reading(st):
                out.append(f'<p style="margin:0 0 6px 22px; color:{T.DIM}; font-size:9pt;">{esc(funds.shvol_reading(st))}</p>')
    out.append(_note(L("每日卖空成交只含场外成交，包括做市商为接单做的卖空，40–55% 很常见；只看和它自己平时的偏离。非美股没有这些数据：在 data/config.yaml 的 "
                       "funds.proxies 里写上它的美股代码（ADR），就用美股那只的数据代替；场外交易的 ADR 成交很少，占比跳动大。",
                       "Daily short volume is off-exchange only and includes market makers' short sales made to fill orders; 40-55 % is common, so only the "
                       "departure from the stock's own average matters. A non-US listing has no such data: name its US-listed share (ADR) under funds.proxies "
                       "in data/config.yaml and that share is read in its place; an OTC-traded ADR trades little, so its share jumps around.")))

    out.append(_h(L("内部人交易与 5% 举牌（SEC Form 4 / 13D / 13G）", "Insider trades and 5 % holders (SEC Form 4 / 13D / 13G)"),
                  L("Form 4 交易后 2 个工作日内报送 · 13D 5 个工作日内", "Form 4 within 2 business days · 13D within 5")))
    ins = [f for f in rep.get("insiders") or [] if funds.insider_line(f["symbol"], f)]
    for f in ins[:15]:
        out.append(para(funds.insider_line(f["symbol"], f), T.GREEN if any(x["code"] == "P" for x in f["tx"]) else T.TEXT))
    other = len(rep.get("insiders") or []) - len(ins)
    if other > 0:
        out.append(_note(L(f"另有 {other} 份 Form 4 是期权行权、授予股票或代扣税等，不是公开市场买卖，略过。" if rep.get("sec_ready") else
                           f"近期有 {other} 份 Form 4，内容需要开启 SEC 读取（见下）。",
                           f"{other} more Form 4s are option exercises, grants or tax withholding, not open-market trades: skipped." if rep.get("sec_ready") else
                           f"{other} recent Form 4s; reading them needs SEC access turned on (see below).")))
    for h in rep.get("holders") or []:
        out.append(para(funds.holder_line(h["symbol"], h)))
    if not ins and not rep.get("holders") and not other:
        out.append(_note(L("近期没有。台积电是外国发行人，不报 Form 4。", "None recently. TSMC is a foreign issuer and does not file Form 4.")))

    out.append(_h(L("对冲基金季度持仓（SEC 13F）", "Hedge funds' quarterly holdings (SEC 13F)"), L("季末持仓 · 最多晚 45 天报送 · 只有多头", "quarter-end · filed up to 45 days later · longs only")))
    if not rep.get("sec_ready"):
        out.append(_note(L("SEC 要求程序在请求里写明联系方式，否则拒绝访问。请在 data/config.yaml 里自己加一行 <b>funds: {sec_contact: \"你的邮箱\"}</b>，"
                           "之后 13F 和内部人交易内容会自动读取。这个联系方式只发给 SEC（sec.gov）。",
                           "SEC requires automated clients to give a contact address and refuses them otherwise. Add a line <b>funds: {sec_contact: \"your e-mail\"}</b> "
                           "to data/config.yaml yourself; 13F and insider details are read from then on. It is sent only to SEC (sec.gov)."), T.AMBER))
    for s, v in (rep.get("f13") or {}).items():
        if not v.get("rows"):
            continue
        out.append(para(funds.f13_line(s, v)))
        def _row(r):
            chg = "—" if r["prev"] is None else "{:+,.2f}M".format((r["shares"] - r["prev"]) / 1e6)
            opt = " ".join("{} {:,.1f}M".format(k, n / 1e6) for k, n in r["options"].items())
            return (f"<tr><td {_TD}>{esc(r['fund'])}</td><td {_TD} align='right'>{r['shares'] / 1e6:,.2f}M</td><td {_TD} align='right'>{chg}</td>"
                    f"<td {_TD} align='right'>${r['value'] / 1e9:,.2f}B</td><td {_TD}>{esc(opt)}</td></tr>")
        rows = "".join(_row(r) for r in v["rows"][:10])
        head = "".join(f"<th {_TH}>{x}</th>" for x in (L("基金", "Fund"), L("股数", "Shares"), L("比上季", "vs prior"), L("市值", "Value"), L("期权（按标的股数）", "Options (underlying shares)")))
        out.append(f'<table cellspacing="0" width="100%" style="margin-left:10px;"><tr>{head}</tr>{rows}</table>')
    if rep.get("f13_pending"):
        out.append(_note(L(f"还有 {rep['f13_pending']} 份 13F 没读完，之后几轮会补上。", f"{rep['f13_pending']} 13F filings still to read; later rounds will finish them.")))
    if rep.get("f13_missing"):
        out.append(_note(L(f"没有这些代码的 CUSIP，13F 无法匹配：{', '.join(rep['f13_missing'])}（可在 data/config.yaml 的 funds.cusips 里补）。",
                           f"No CUSIP for {', '.join(rep['f13_missing'])}, so 13F cannot be matched (add them under funds.cusips in data/config.yaml).")))

    out.append(_h(L("各数据的延迟", "How late each source is")))
    out.extend(para(x, T.SUB) for x in funds.delays_text())
    out.append(_note(L("拿不到的：对冲基金每天的实时买卖、高盛 / 摩根士丹利主经纪商数据、美银客户资金流——这些只给付费客户，媒体偶尔转述。",
                       "Not available: hedge funds' real-time trades, Goldman / Morgan Stanley prime-brokerage data, BofA client flows: clients only, sometimes quoted in the press.")))
    return "".join(out)


def flow_html(rep, pal: T.Palette, rates=None, opened: set | None = None) -> str:
    from ..flow import TIER_LABEL
    out = [_note(L("按固定规则筛出的<b>异常成交</b>：Polymarket 大额下注、期权放量、期货大幅波动。每条都写明触发了哪条规则和具体数字，"
                   "“怎么看”是核对思路，不是预测，也不是买卖建议。程序只读公开数据，不能下注或下单。",
                   "<b>Unusual trading</b> picked out by fixed rules: large Polymarket bets, option volume spikes, big futures moves. Each item states which rule fired and the actual numbers; "
                   "\"How to read it\" is a way to check things, not a prediction and not a buy / sell recommendation. The program only reads public data and cannot bet or place orders."), T.AMBER)]
    if rep is None:
        return "".join(out) + _note(L("异动扫描已关闭（data/config.yaml 里 flow.enabled）。", "The unusual-activity scan is off (flow.enabled in data/config.yaml).")) + rates_html(rates)
    if not rep.ts:
        return "".join(out) + _note(L("还没有扫描结果，第一次扫描会在启动后一两分钟内完成。", "No scan results yet; the first scan finishes within a minute or two of starting.")) + rates_html(rates)
    out.append(_note(L(f"上次扫描 {datetime.fromtimestamp(rep.ts):%m-%d %H:%M}，每 10 分钟自动扫一次（期权每 30 分钟）。",
                       f"Last scan {datetime.fromtimestamp(rep.ts):%m-%d %H:%M}; it scans automatically every 10 minutes (options every 30 minutes).")
                     + (L("　出错：", "  Errors: ") + esc(L("；", "; ").join(rep.errors)) if rep.errors else "")))
    notes: dict[str, list[str]] = {}
    for n in rep.notes:
        k, _, text = n.partition("|")
        notes.setdefault(k, []).append(text)
    sections = (("polymarket", L("Polymarket 大额下注", "Polymarket large bets"), L("单笔 ≥ $1 万的成交 · 近 60 分钟", "single trades ≥ $10k · last 60 minutes")),
                ("options", L("期权异动", "Unusual options activity"), L("Yahoo 期权链 · 延迟行情 · 成交量为当日累计", "Yahoo option chain · delayed quotes · volume is the day's running total")),
                ("futures", L("期货 / 波动率", "Futures / volatility"), L("Yahoo 日线 · 盘中为未走完的一天", "Yahoo daily bars · the current day is still in progress")))
    for key, title, sub in sections:
        items = rep.by(key)
        out.append(_h(title, sub))
        if not items:
            out.append(_note(L("这一轮没有达到门槛的异动。", "Nothing reached the threshold in this round.")))
        for i in items:
            col, dot = _FLAG[i.severity]
            tier = f'<span style="color:{T.BLUE if i.tier == "watch" else T.SUB}; font-size:8.5pt;">　{esc(TIER_LABEL[i.tier])}'                    f'{" [" + esc(",".join(i.tickers)) + "]" if i.tickers else ""}</span>'
            link = f'<a href="{esc(i.url)}" style="color:{T.TEXT}; text-decoration:none; font-weight:bold;">{esc(i.title)}</a>'                 if i.url else f"<b>{esc(i.title)}</b>"
            out.append(f'<p style="margin:12px 0 2px 0;"><span style="color:{col};">{dot}</span> {link}{tier}</p>')
            out.append(f'<p style="margin:0 0 2px 16px;">{esc(i.headline)}</p>')
            out.append("".join(f'<p style="margin:0 0 1px 16px; color:{T.SUB}; font-size:9pt;">· {esc(f)}</p>' for f in i.facts))
            more = ("".join(f'<p style="margin:1px 0 1px 16px; color:{T.TEXT}; font-size:9pt; line-height:135%;">'
                            f'{L("具体：", "Details: ") if n == 0 else L("　　　", "")}{esc(d)}</p>' for n, d in enumerate(i.detail))
                    + "".join(f'<p style="margin:1px 0 1px 16px; color:{T.DIM}; font-size:9pt; line-height:135%;">'
                              f'{L("怎么看：", "How to read it: ") if n == 0 else L("　　　　", "")}{esc(r)}</p>' for n, r in enumerate(i.reading)))
            if opened is None:
                out.append(more)
            elif more:
                out.append(_fold(f"flow:{i.key}", f'<span style="color:{T.SUB}; font-size:9pt;">{L("具体数字和怎么看", "the numbers and how to read them")}</span>',
                                 more, opened, margin="0 0 2px 16px"))
        for text in notes.get(key, []):
            out.append(_note(esc(text)))
    out.append(rates_html(rates))
    out.append(_note(L("门槛都可以在 data/config.yaml 的 flow 一节里改（big_usd、wallet_usd、vol_oi、z 等）。"
                       "大单、放量和大波动经常出现而后续什么也没发生；把它们当作“值得看一眼”的线索，而不是结论。",
                       "All thresholds can be changed in the flow section of data/config.yaml (big_usd, wallet_usd, vol_oi, z, etc.). "
                       "Large orders, volume spikes and big moves often show up with nothing following; treat them as leads worth a look, not conclusions.")))
    return "".join(out)


def congress_html(rep, pal: T.Palette, watch: set[str] | None = None) -> str:
    """Trades disclosed by members of Congress: the watchlist, who has been right, the latest reports."""
    from .. import congress as cg
    watch = watch or set()
    both = rep is not None and rep.senate
    out = [_note(L("两院议员按《股票法案》公开申报的<b>股票买卖</b>（" + ("读取众议院书记官和参议院秘书处两个官方站点的申报" if both else "目前只读取众议院书记官网站的官方申报") + "）。每笔交易按“交易日之后的股价相对标普”评估方向对不对，"
                   "并据此给议员评级。申报最晚可以在交易后 45 天才公开、金额只有区间；评级是“值得看一眼”的线索，不是预测，也不是买卖建议。",
                   "<b>Stock trades</b> that members of Congress disclose under the STOCK Act ("
                   + ("the official reports on the House Clerk's and the Secretary of the Senate's sites" if both else "currently only the official reports on the House Clerk's site") + "). "
                   "Each trade is judged by the stock's move against the S&P after the trade date, and members are rated on that. "
                   "Reports may come up to 45 days after the trade and give amount ranges only; a rating is a lead worth a look, "
                   "not a prediction and not a buy / sell recommendation."), T.AMBER)]
    if rep is None:
        return "".join(out) + _note(L("议员交易追踪已关闭（data/config.yaml 里 congress.enabled）。", "Congress trade tracking is off (congress.enabled in data/config.yaml)."))
    if not rep.ts:
        return "".join(out) + _note(L("还没有数据，第一次读取会在启动后几分钟内开始。", "No data yet; the first read starts within a few minutes of launch."))
    h = rep.horizon
    queue = L(f"，还有 {rep.backlog} 份在排队读取（读完之前评级还不完整，暂不发提醒）", f"; {rep.backlog} more queued (ratings are incomplete and no alerts are sent until they are read)") if rep.backlog else ""
    out.append(_note(L(f"上次更新 {cg.as_of(rep.ts)}　·　{rep.since} 以来已读取 {rep.docs} 份申报{queue}　·　{rep.scans} 份是扫描的纸质申报，无法自动读取"
                       f"　·　{rep.priced}/{rep.tickers} 只股票有行情　·　评估周期：交易日后 {h} 个交易日",
                       f"Updated {cg.as_of(rep.ts)}  ·  {rep.docs} reports read since {rep.since}{queue}  ·  {rep.scans} are scanned paper reports that cannot be read"
                       f"  ·  {rep.priced}/{rep.tickers} stocks have price history  ·  judged {h} sessions after the trade date")
                     + (L("　出错：", "  Errors: ") + esc(L("；", "; ").join(rep.errors)) if rep.errors else "")))

    def tier(m) -> str:
        if m is None:
            return ""
        col = T.AMBER if m.tier == "star" else T.BLUE if m.tier == "good" else T.RED if m.tier == "poor" else T.DIM
        return f'<span style="color:{col}; font-size:8.5pt;"> {esc(cg.TIER[m.tier])}</span>'

    def recent(m) -> str:
        if not m.recent[0]:
            return "—"
        arrow = (f' <span style="color:{T.RED};">↓</span>' if m.trend == "down" else f' <span style="color:{T.GREEN};">↑</span>' if m.trend == "up" else "")
        return f"{m.recent[1] * 100:.0f}% · {cg.pct(m.recent[2])} ({m.recent[0]}){arrow}"

    def names(d: dict) -> str:
        return L("、", ", ").join(esc(n) + tier(rep.score(next((c.who for c in rep.calls if c.member == n), ""))) for n in list(d)[:6]) or "—"

    rows = []
    for sym in sorted(watch):
        k = rep.consensus(sym)
        if k["buyers"] or k["sellers"]:
            ab, asell = {n: 1 for n in k["acc_buy"]}, {n: 1 for n in k["acc_sell"]}
            rest = L(f"买 {len(k['buyers']) - len(ab)} 人 / 卖 {len(k['sellers']) - len(asell)} 人",
                     f"{len(k['buyers']) - len(ab)} bought / {len(k['sellers']) - len(asell)} sold")
            rows.append(f"<tr><td {_TD}><b>{esc(sym)}</b></td><td {_TD}>{names(ab)}</td><td {_TD}>{names(asell)}</td>"
                        f"<td {_TD} align='right'>{k['net']:+.1f}</td><td {_TD} align='right' style='color:{T.DIM};'>{rest}</td></tr>")
    out.append(_h(L("你的自选", "Your watchlist"), L("近 90 天按交易日统计 · 只参考评级偏准以上的议员 · 加权净值 = 这些买方的系数之和 − 卖方之和",
                                                    "by trade date over the last 90 days · only members rated fairly accurate or better are referred to · weighted net = their buying weights − selling weights")))
    if rows:
        head = "".join(f"<th {_TH}>{x}</th>" for x in (L("股票", "Stock"), L("买入（评级偏准以上）", "Buying (rated accurate)"), L("卖出（评级偏准以上）", "Selling (rated accurate)"),
                                                       L("加权净值", "Weighted net"), L("其他议员（不作参考）", "Other members (not referred to)")))
        out.append(f'<table cellspacing="0" width="100%"><tr>{head}</tr>{"".join(rows)}</table>')
    else:
        out.append(_note(L("近 90 天没有议员申报买卖你自选里的股票。", "No member has reported trading a stock on your watchlist in the last 90 days.")))

    out.append(_h(L("谁买卖得准", "Who has been right"), L(f"按交易日后 {h} 个交易日相对标普的表现 · 买入跑赢、卖出后跑输算对", f"by the move against the S&P {h} sessions after the trade date · a purchase that beats it or a sale that lags it is right")))
    top = [m for m in rep.members if m.tier in ("star", "good")][:20] or [m for m in rep.members if m.n][:10]
    if top:
        head = "".join(f"<th {_TH} align='{'left' if n < 2 else 'right'}'>{x}</th>" for n, x in enumerate(
            (L("议员", "Member"), L("评级", "Rating"), L("可评估 / 全部", "Judged / all"), L("方向正确", "Right"), L("95% 区间", "95% interval"),
             L("平均超额", "Avg excess"), L("买入", "Purchases"), L("卖出", "Sales"), L("披露后才跟", "Following after disclosure"),
             L("近期表现", "Recent form"), L("最近申报", "Last report"))))
        body = []
        for m in top:
            ci = f"{m.ci[0] * 100:.0f}–{m.ci[1] * 100:.0f}%" if m.ci else "—"
            fo = f"{cg.pct(m.follow[2])} ({m.follow[0]})" if m.follow[0] else "—"
            body.append(f"<tr><td {_TD}>{esc(m.member)} <span style='color:{T.DIM}; font-size:8.5pt;'>{esc(m.state or cg.CHAMBER.get(m.chamber, ''))}</span></td>"
                        f"<td {_TD}>{tier(m)}</td><td {_TD} align='right'>{m.n} / {m.trades}</td>"
                        f"<td {_TD} align='right'>{m.hit_rate * 100:.0f}%</td><td {_TD} align='right'>{ci}</td>"
                        f"<td {_TD} align='right'>{cg.pct(m.mean)}</td>"
                        f"<td {_TD} align='right'>{cg.pct(m.buys[1])} ({m.buys[0]})</td><td {_TD} align='right'>{cg.pct(m.sells[1])} ({m.sells[0]})</td>"
                        f"<td {_TD} align='right'>{fo}</td><td {_TD} align='right'>{recent(m)}</td>"
                        f"<td {_TD} align='right'>{esc(m.last_filed[5:])}</td></tr>")
        out.append(f'<table cellspacing="0" width="100%"><tr>{head}</tr>{"".join(body)}</table>')
        out.append(_note(L(f"评级按最近 {rep.window_days} 天的交易滚动计算，每次扫描都重算；“近期表现”只看近 {rep.recent_days} 天的交易、按 {rep.short} 个交易日评估，"
                           "近期转差（↓）的会被下调一级，近期明显转好（↑）的会被上调。只有评级偏准以上的议员会触发提醒、计入加权。"
                           "“平均超额”都是带方向的：正数表示判断对了（买入后跑赢，或卖出后跑输），括号里是笔数；“披露后才跟”从披露后的下一个交易日算起，"
                           "也就是读申报的人实际能拿到的结果。几百名议员里总有人因为运气上榜。",
                           f"Ratings roll over the trades of the last {rep.window_days} days and are recomputed on every scan; 'recent form' looks only at the trades of the "
                           f"last {rep.recent_days} days, judged at {rep.short} sessions: a record that has turned worse (↓) is moved down a tier, one that has clearly "
                           "improved (↑) is moved up. Only members rated fairly accurate or better raise alerts and carry weight. "
                           "Every 'average excess' is signed: positive means the call was right (a purchase that beat the market, or a sale that lagged it); counts are "
                           "in brackets. 'Following after disclosure' starts on the session after the report, which is what a reader could actually have had. "
                           "Among several hundred members some make this list by luck.")))
        if rep.changes:
            out.append(_h(L("评级变动", "Rating changes"), L("新的在前", "newest first")))
            out.append("".join(f'<p style="margin:2px 0 2px 10px;">{esc(cg.change_text(c))}</p>' for c in rep.changes[:12]))
    else:
        out.append(_note(L("还没有满足评估条件的交易。", "No trades can be judged yet.")))

    out.append(_h(L("最近披露", "Latest disclosures"), L("新的在前 · 点议员名打开原始申报", "newest first · click a name to open the original report")))
    if rep.recent:
        head = "".join(f"<th {_TH} align='{'left' if n < 4 else 'right'}'>{x}</th>" for n, x in enumerate(
            (L("披露日", "Filed"), L("议员", "Member"), L("操作", "Action"), L("股票", "Stock"), L("交易日", "Traded"), L("滞后", "Delay"),
             L("金额", "Amount"), L("交易日至今", "Since the trade"), L("相对标普", "Vs S&P"))))
        body = []
        for c in rep.recent[:60]:
            who = f'<a href="{esc(c.url)}" style="color:{T.TEXT}; text-decoration:none;">{esc(c.member)}</a>' if c.url else esc(c.member)
            rel = None if c.ex_now is None else (c.ex_now if c.side == "buy" else -c.ex_now)
            mark = "" if c.ex_now is None else (f' <span style="color:{T.GREEN};">✓</span>' if c.ex_now > 0 else f' <span style="color:{T.RED};">✗</span>')
            tk = f"<b>{esc(c.ticker)}</b>" if c.ticker in watch else esc(c.ticker)
            body.append(f"<tr><td {_TD}>{esc(c.filed[5:])}</td><td {_TD}>{who}{tier(rep.score(c.who))}</td>"
                        f"<td {_TD}>{esc(cg.side_text(c))}</td><td {_TD}>{tk}</td><td {_TD} align='right'>{esc(c.traded[5:])}</td>"
                        f"<td {_TD} align='right'>{c.delay}{L(' 天', 'd')}</td><td {_TD} align='right'>{esc(cg.money(c.lo, c.hi))}</td>"
                        f"<td {_TD} align='right'>{_span(cg.pct(c.ret_now), pal.sign(c.ret_now or 0))}</td>"
                        f"<td {_TD} align='right'>{cg.pct(rel)}{mark}</td></tr>")
        out.append(f'<table cellspacing="0" width="100%"><tr>{head}</tr>{"".join(body)}</table>')
        out.append(_note(L("✓ / ✗：到目前为止这笔的方向是对是错（买入后跑赢标普、或卖出后跑输标普为对）。粗体是你自选里的股票。",
                           "✓ / ✗: whether the call is right so far (a purchase beating the S&P, or a sale lagging it). Bold marks stocks on your watchlist.")))
    else:
        out.append(_note(L("还没有读到申报。", "No reports read yet.")))
    out.append(_note(L("数据来自众议院书记官和参议院秘书处公开的申报文件（参议院需要你在配置里确认过该站点的使用协议才会读取）。按法律（5 U.S.C. app. 105(c)），这些申报不得用于商业目的（新闻媒体除外）、评定信用或募款。"
                       "参数在 data/config.yaml 的 congress 一节。",
                       "Data comes from the reports published by the Clerk of the House and the Secretary of the Senate (the Senate's are read only once you have confirmed that site's terms in the settings). By law (5 U.S.C. app. 105(c)) these reports may not be used "
                       "for commercial purposes (other than by news media), for credit ratings or to solicit money. Settings are under congress in data/config.yaml.")))
    return "".join(out)


def playbook_html(pb, pal: T.Palette) -> str:
    """The drawdown playbook: rungs, their record, the holdings' sensitivity, the user's own actions."""
    out = [_note(L("<b>大盘预案</b>：指数较 52 周收盘高点每多跌一档，点位在哪、历史上到过这一档之后发生了什么、按 β 推算你的持仓大约会怎样。"
                   "“到了这一档做什么”由你自己写（下面每一档的最后一栏）；程序只在条件到达时把你写的话原样提醒你。这不是预测，也不是买卖建议，程序不会下单。",
                   "<b>Market playbook</b>: for each further rung of the index's fall from its 52-week closing high, where the level is, what followed that rung in the past, "
                   "and roughly what your holdings would do by their betas. What to do at each rung is yours to write (the last column of each row); the program only "
                   "quotes your words back when the condition is met. This is not a prediction or a buy / sell recommendation, and the program places no orders."), T.AMBER)]
    if pb is None or not pb.indices:
        return "".join(out) + _note(L("还没有指数数据，或预案已关闭（data/config.yaml 里 playbook.enabled / alerts.index_levels.enabled）。",
                                      "No index data yet, or the playbook is off (playbook.enabled / alerts.index_levels.enabled in data/config.yaml)."))
    pct = lambda x: "—" if x is None else f"{x * 100:+.1f}%"
    for ib in pb.indices:
        when = f"{ib.peak_date:%m-%d}" if ib.peak_date is not None else ""
        out.append(_h(esc(ib.name), L(f"现价 {ib.price:,.0f}{'（盘中）' if ib.live else ''} · 52 周收盘高点 {ib.peak:,.0f}（{when}）· 已回落 {abs(ib.depth_pct):.1f}%"
                                      f" · 统计自 {ib.since:%Y} 年，共 {ib.episodes} 次跌到 −10% 以上并已收复",
                                      f"now {ib.price:,.0f}{' (intraday)' if ib.live else ''} · 52-week closing high {ib.peak:,.0f} ({when}) · {abs(ib.depth_pct):.1f}% below it"
                                      f" · record since {ib.since:%Y}: {ib.episodes} finished falls of 10% or more") if ib.since is not None else ""))
        head = "".join(f"<th {_TH} align='{'left' if n in (0, 8) else 'right'}'>{x}</th>" for n, x in enumerate(
            (L("档位", "Rung"), L("点位", "Level"), L("距现价", "From the price"), L("状态", "Status"), L("到过几次", "Times reached"),
             L("继续跌到下一档", "Went on to the next rung"), L("到最低点还跌（中位 / 最差一成）", "Further fall to the low (median / worst tenth)"),
             L("之后 3 / 12 个月中位数（上涨比例）", "Median 3 / 12 months later (share up)"), L("你的预案", "Your action"))))
        rows = []
        for r in ib.rungs:
            st = r.stat
            if r.reached is not None:
                status = _span(L(f"{r.reached:%m-%d} 收盘已到", f"reached at the close of {r.reached:%m-%d}"), T.RED)
            elif r.touched:
                status = _span(L("盘中已到，未收盘确认", "touched intraday, no close yet"), T.AMBER)
            else:
                status = _span(L("未到", "ahead"), T.DIM)
            deeper = "—" if st is None or st.deeper is None else f"{st.deeper * 100:.0f}% → −{st.next_rung}%"
            more = "—" if st is None or not st.more else f"{st.more[0]:+.1f}% / {st.more[1]:+.1f}%"
            fwd = "—"
            if st is not None and 63 in st.fwd and 252 in st.fwd:
                fwd = f"{pct(st.fwd[63][1])} ({st.fwd[63][2] * 100:.0f}%) / {pct(st.fwd[252][1])} ({st.fwd[252][2] * 100:.0f}%)"
            mine = esc(r.action) if r.action else _span(L("（未填写）", "(not written)"), T.DIM)
            rows.append(f"<tr><td {_TD}><b>−{r.rung}%</b></td><td {_TD} align='right'>{r.level:,.0f}</td><td {_TD} align='right'>{r.gap_pct:+.1f}%</td>"
                        f"<td {_TD} align='right'>{status}</td><td {_TD} align='right'>{st.n if st else 0}</td><td {_TD} align='right'>{deeper}</td>"
                        f"<td {_TD} align='right'>{more}</td><td {_TD} align='right'>{fwd}</td><td {_TD}>{mine}</td></tr>")
        out.append(f'<table cellspacing="0" width="100%"><tr>{head}</tr>{"".join(rows)}</table>')
    out.append(_note(L("“到最低点还跌”从到达这一档当天的收盘算起；“之后”也是从那天算。样本只有二三十次，彼此差别很大（浅的 −10% 就止住，深的超过 −50%），只能看个大概。",
                       "'Further fall to the low' is counted from the close of the day the rung was reached, and so is 'later'. There are only a few dozen cases and they "
                       "differ widely (the shallow ones stopped at −10%, the deep ones went beyond −50%): a rough picture only.")))

    out.append(_h(L("你的持仓大约会怎样", "What your holdings would roughly do"),
                  L(f"按每只股票对 {pb.stress_index} 的 β 推算 · 只是算术，不是预测", f"by each stock's beta to the {pb.stress_index} · arithmetic, not a forecast")))
    if pb.exposures and pb.stress:
        head = f"<th {_TH}>{L('持仓', 'Holding')}</th><th {_TH} align='right'>{L('占持仓', 'Share')}</th><th {_TH} align='right'>β</th>" + "".join(
            f"<th {_TH} align='right'>{L(f'指数到 −{r}%（再 {m * 100:+.1f}%）', f'index at −{r}% ({m * 100:+.1f}% more)')}</th>" for r, m, _, _ in pb.stress)
        rows = []
        for k, e in enumerate(pb.exposures):
            cells = ""
            for _, _, _, per in pb.stress:
                _, mv, px = per[k]
                if mv is None:
                    cells += f"<td {_TD} align='right'>—</td>"
                    continue
                hit = [name for name, lv in (pb.lines.get(e.symbol) or {}).items() if px <= lv < e.price]
                flag = f'<br><span style="color:{T.AMBER}; font-size:8.5pt;">{L("低于你的", "under your ")}{esc(L("、", ", ").join(hit))}</span>' if hit else ""
                cells += f"<td {_TD} align='right'>{_span(pct(mv), pal.sign(mv))}　≈ {T.price(px)}{flag}</td>"
            b = "—" if e.beta is None else f"{e.beta:.1f}" + (L("（周）", " (weekly)") if e.kind == "weekly" else "")
            rows.append(f"<tr><td {_TD}><b>{esc(e.symbol)}</b></td><td {_TD} align='right'>{e.weight * 100:.0f}%</td><td {_TD} align='right'>{b}</td>{cells}</tr>")
        total = "".join(f"<td {_TD} align='right'><b>{_span(pct(t), pal.sign(t or 0))}</b></td>" for _, _, t, _ in pb.stress)
        rows.append(f"<tr><td {_TD}><b>{L('持仓合计', 'All holdings')}</b></td><td {_TD}></td><td {_TD}></td>{total}</tr>")
        out.append(f'<table cellspacing="0" width="100%"><tr>{head}</tr>{"".join(rows)}</table>')
        out.append(_note(L("β 取近 120 个交易日的日收益（不在美股时段交易的股票用近两年的周收益）。β 是平时测出来的，大跌时个股之间的联动通常会变强，"
                           "实际跌幅更可能比这里算的大。“低于你的…”表示按这个推算价，会跌破你自己在计划里写的那条线。现金没有计入。",
                           "Betas use the daily returns of the last 120 sessions (weekly returns of the last two years for stocks that trade in other hours). They are measured "
                           "in ordinary times; in a sell-off stocks usually move together more, so the real fall is more likely larger than this arithmetic. "
                           "'Under your …' means the estimated price would be below that line of your own plan. Cash is not counted.")))
    else:
        out.append(_note(L("没有持仓，或已经在最深一档之下，无法测算。", "No holdings, or already under the lowest rung shown: nothing to estimate.")))

    out.append(_h(L("你的总体原则", "Your overall rules")))
    out.append(f'<p style="margin:4px 0 4px 10px; line-height:150%;">{esc(pb.rules).replace(chr(10), "<br>")}</p>' if pb.rules
               else _note(L("（未填写）", "(not written)"), T.DIM))
    out.append(_note(L(f"预案写在 {esc(pb.path)}（不进 git，会同步到常开的那台机器）。每一档下面写你自己的动作，“rules” 写总体原则。"
                       "可以回答的问题：这一档的总仓位 / 现金上限？哪些持仓先处理、依据是什么？想加仓需要什么条件（例如止跌形态成立）、每次最多多少？这一档明确不做什么？",
                       f"The playbook lives in {esc(pb.path)} (not in git; it is synced to the always-on machine). Write your own action under each rung and your overall rules under 'rules'. "
                       "Questions an entry can answer: the cap on total exposure / cash at this rung? Which holdings first, and on what grounds? "
                       "What must be true before adding (for example the stop-falling pattern), and how much at most? What is explicitly not done at this rung?")))
    return "".join(out)


# ---- daily briefing ---------------------------------------------------------------------------

_FLAG = {"high": (T.RED, "●"), "warn": (T.AMBER, "●"), "info": (T.BLUE, "●")}


def private_html(what: str) -> str:
    return (f'<p style="margin:60px 0; font-size:12pt; color:{T.SUB};" align="center">{L(f"隐私模式已开启，{esc(what)}已隐藏。", f"Privacy mode is on; {esc(what)} is hidden.")}'
            f'<br><span style="font-size:9.5pt;">{L("点小组件顶部的眼睛图标，或右键小组件 → “隐藏关键数据”，可恢复显示。", "Click the eye icon at the top of the widget, or right-click the widget → \"Hide key figures\", to show them again.")}</span></p>')


def reference_html(refs: dict, pal: T.Palette) -> str:
    """Home-market share next to its foreign listing (e.g. SK Hynix in Seoul vs the HY9H GDR)."""
    out = []
    for r in refs.values():
        out.append(_h(L(f"{r.symbol} 对应的本土股票：{r.name}", f"Home-market share of {r.symbol}: {r.name}"),
                 L(f"{r.ref_symbol} · 截至 {r.ref_asof:%Y-%m-%d} 收盘", f"{r.ref_symbol} · close of {r.ref_asof:%Y-%m-%d}")))
        cells = [(L("收盘", "Close"), f"{r.ref_price:,.0f} {esc(r.ref_currency)}", T.TEXT),
                 (L("当日", "Day"), T.pct(r.ref_day_pct), pal.sign(r.ref_day_pct)),
                 (L("5 日", "5d"), T.pct(r.ref_chg_5d, 1), pal.sign(r.ref_chg_5d)),
                 (L("1 月", "1m"), T.pct(r.ref_chg_21d, 1), pal.sign(r.ref_chg_21d)),
                 (L("半年", "6m"), T.pct(r.ref_chg_126d, 1), pal.sign(r.ref_chg_126d)),
                 (L("距 52 周高点", "From 52w high"), T.pct(r.ref_dd_252, 1), pal.sign(r.ref_dd_252))]
        if r.ref_stance:
            cells.append((L("综合信号", "Composite signal"), f"{esc(r.ref_stance)} {r.ref_composite:+.2f}", pal.stance(r.ref_stance)))
            cells.append((L("震荡区间", "Trading range"), esc(r.ref_range or "—"), T.SUB))
        head = "".join(f"<th {_TH} align='right'>{k}</th>" for k, _, _ in cells)
        body = "".join(f"<td {_TD} align='right'>{_span(v, c)}</td>" for _, v, c in cells)
        out.append(f'<table cellspacing="0" width="100%"><tr>{head}</tr><tr>{body}</tr></table>')
        if r.premium_pct == r.premium_pct:
            z = (r.premium_pct - r.premium_avg) / r.premium_std if r.premium_std else 0.0
            where = L("明显偏高", "clearly high") if z > 1.5 else L("明显偏低", "clearly low") if z < -1.5 else L("在平时的范围内", "within its usual range")
            stale = L(f"（{r.symbol} 在这之后又交易了 {r.stale_days} 天，差价里包含这段时间的涨跌）",
                      f" ({r.symbol} has traded {r.stale_days} more days since then; the gap includes those moves)") if r.stale_days else ""
            out.append(L(f'<p style="margin:6px 0; line-height:150%;">按汇率折算，本土收盘价相当于 '
                         f'<b>{r.implied:,.2f} {esc(r.currency)}</b>；{esc(r.symbol)} 现价相对它 '
                         f'{_span(T.pct(r.premium_pct, 1), T.TEXT, True)}{stale}。'
                         f'近 60 日这个差价平均 {T.pct(r.premium_avg, 1)}、波动 ±{r.premium_std:.1f}%，目前{where}。</p>',
                         f'<p style="margin:6px 0; line-height:150%;">Converted at the exchange rate, the home-market close is equivalent to '
                         f'<b>{r.implied:,.2f} {esc(r.currency)}</b>; {esc(r.symbol)} now trades at '
                         f'{_span(T.pct(r.premium_pct, 1), T.TEXT, True)} relative to it{stale}. '
                         f'Over the last 60 days this gap averaged {T.pct(r.premium_avg, 1)} with a spread of ±{r.premium_std:.1f}%; it is currently {where}.</p>'))
        notes = []
        if r.corr == r.corr:
            notes.append(L(f"两者近 120 日的日涨跌相关系数 {r.corr:.2f}", f"correlation of daily moves over the last 120 days: {r.corr:.2f}"))
        if r.ref_below_falling_sma50:
            notes.append(L("本土股价也在下行的 50 日均线下方", "the home-market price is also below its falling 50-day average"))
        notes.append(L("首尔比法兰克福先收盘，本土当日的涨跌通常会先反映出来，可作为当天的参考，但不保证同向",
                   "Seoul closes before Frankfurt, so the home-market move of the day usually shows up first; it can serve as a reference for the day, but there is no guarantee the other follows"))
        out.append(_note(L("；", "; ").join(notes) + L("。", ".")))
    return "".join(out)


_PLAN_MISSING = L("未填写", "not set")
from ..plans import fmt as plan_fmt, fmt_px as plan_px  # noqa: E402


def _progress(frac: float, color: str, width: int = 420) -> str:
    """A thin horizontal bar (Qt rich text has no CSS bars, so use a two-cell table)."""
    a = max(1, min(width - 1, int(round(width * max(0.0, min(1.0, frac))))))
    return (f'<table cellspacing="0" cellpadding="0" width="{width}" style="margin:3px 0;"><tr>'
            f'<td width="{a}" height="6" bgcolor="{color}"></td><td width="{width - a}" height="6" bgcolor="{T.LINE}"></td>'
            f'</tr></table>')


def plans_html(plans: list, pal: T.Palette, opened: set | None = None) -> str:
    out = [_h(L("我的计划", "My plans"), L("数字由你自己写在 data/plans.yaml；程序只负责每天对照", "you write the numbers yourself in data/plans.yaml; the program only checks against them every day"))]
    if not plans:
        out.append(_note(L("还没有计划。右键某只股票 → “编辑我的计划…” 可以写一份。", "No plans yet. Right-click a stock → \"Edit my plan…\" to write one.")))
        return "".join(out)
    for p in plans:
        span = L(f"{p.start} → {p.end}，已过 {p.days_done} 天，还剩 {p.days_left} 天", f"{p.start} → {p.end}, {p.days_done} days elapsed, {p.days_left} left") if p.days_total else L("起止日期未填写", "start / end dates not set")
        out.append(f'<p style="margin:8px 0 2px 0;"><b>{esc(p.symbol)}</b>　<span style="color:{T.SUB};">{span}'
                   + (L(f"　·　下次复查 {p.next_review}", f"  ·  next review {p.next_review}") if p.next_review else "") + "</span>"
                   f'　<a href="plan:{esc(p.symbol)}" style="color:{T.BLUE}; text-decoration:none;">{L("编辑计划…", "Edit plan…")}</a></p>')
        F = plan_fmt
        ccy = f" {esc(p.level_ccy)}" if p.follow and p.level_ccy else ""

        def loc(x):         # a followed level, also shown in the held stock's own currency
            return L(f"<span style='color:{T.DIM};'>（≈ {x * p.to_local:,.0f} {esc(p.local_ccy)}）</span>",
                  f"<span style='color:{T.DIM};'>(≈ {x * p.to_local:,.0f} {esc(p.local_ccy)})</span>") \
                if p.follow and p.to_local else ""
        if p.follow:
            px = L(f"现价 {plan_px(p.check_price)}{ccy}", f"price {plan_px(p.check_price)}{ccy}") if p.check_price == p.check_price else L("暂无行情", "no quote")
            out.append(_note(L(f"价位按 <b>{esc(p.follow_name)}</b>（{esc(p.follow)}）的股价填写和判断　·　{px}{loc(p.check_price) if p.check_price == p.check_price else ''}",
                               f"Levels are entered and judged against the price of <b>{esc(p.follow_name)}</b> ({esc(p.follow)})  ·  {px}{loc(p.check_price) if p.check_price == p.check_price else ''}"), T.BLUE))
        if p.days_total:
            out.append(_note(L("时间进度", "Time elapsed")) + _progress(p.days_done / p.days_total, T.BLUE))
        if p.target_weight_pct is not None and p.start_weight_pct and p.start_weight_pct != p.target_weight_pct:
            done = (p.start_weight_pct - p.weight_pct) / (p.start_weight_pct - p.target_weight_pct)
            out.append(_note(L(f"占比进度（{p.start_weight_pct:g}% → {p.target_weight_pct:g}%，现在 {p.weight_pct:.1f}%）",
                           f"Weight progress ({p.start_weight_pct:g}% → {p.target_weight_pct:g}%, now {p.weight_pct:.1f}%)"))
                       + _progress(done, T.GREEN))
        tgt = f"{p.target_weight_pct:g}%" if p.target_weight_pct is not None else _PLAN_MISSING
        path = L(f"（按时间均匀推进，今天应在 {p.path_weight_pct:.1f}% 附近）", f" (even pace over time: about {p.path_weight_pct:.1f}% today)") if p.path_weight_pct is not None else ""
        lv = " / ".join(F(x) for x in p.reduce_levels) or _PLAN_MISSING
        nxt = L(f"，下一个 {F(p.next_level)}", f", next {F(p.next_level)}") if p.next_level else ""
        exit_txt = f"{F(p.exit_below)}{ccy} {loc(p.exit_below)}" if p.exit_below else _PLAN_MISSING
        if p.building:                                               # a build-up plan
            cap = L(f"　上限 {p.max_weight_pct:g}%", f"  cap {p.max_weight_pct:g}%") if p.max_weight_pct else L("　上限 ", "  cap ") + _PLAN_MISSING
            rows = [(L("占组合", "Share of portfolio"), L(f"现在 {p.weight_pct:.1f}%{cap}", f"Now {p.weight_pct:.1f}%{cap}"))]
            done = L(f"（已到 {' / '.join(F(x) for x in p.buy_reached)}）", f" (reached {' / '.join(F(x) for x in p.buy_reached)})") if p.buy_reached else ""
            nb = L(f"，下一个 {F(p.next_buy)}", f", next {F(p.next_buy)}") if p.next_buy else ""
            rows.append((L("分批买入价位", "Staged buy levels"), (" / ".join(F(x) for x in p.buy_levels) + ccy + done + nb)
                         if p.buy_levels else _PLAN_MISSING))
            cp = p.check_price
            gap = L(f"（现价 {plan_px(cp)}，还差 {(p.target_price / cp - 1) * 100:+.1f}%）", f" (price {plan_px(cp)}, {(p.target_price / cp - 1) * 100:+.1f}% to go)") if p.target_price and cp == cp and cp else ""
            rows.append((L("目标价", "Target"), f"{F(p.target_price)}{ccy}{gap}" if p.target_price else _PLAN_MISSING))
            rows.append((L("底线价", "Exit-below price"), exit_txt))
            if p.reduce_levels:
                rows.append((L("分批减仓价位", "Staged trim levels"), f"{lv}{ccy}{nxt}"))
        else:
            rows = [(L("占组合", "Share of portfolio"), L(f"现在 {p.weight_pct:.1f}%　→　目标 {tgt}{path}", f"Now {p.weight_pct:.1f}%  →  target {tgt}{path}")),
                    (L("底线价", "Exit-below price"), exit_txt),
                    (L("分批减仓价位", "Staged trim levels"), f"{lv}{ccy if p.reduce_levels else ''}{nxt}")]
            if p.buy_levels:
                rows.append((L("分批买入价位", "Staged buy levels"), " / ".join(F(x) for x in p.buy_levels) + ccy))
            if p.target_price:
                rows.append((L("目标价", "Target"), f"{F(p.target_price)}{ccy}"))
        if p.notes:
            key, long = f"note:{p.symbol}", opened is not None and len(p.notes) > 110
            if long and key not in opened:
                note = esc(p.notes[:100].rstrip()) + "…　" + _go("toggle:" + key, L("展开全文", "show all"))
            else:
                note = esc(p.notes) + ("　" + _go("toggle:" + key, L("收起", "show less")) if long else "")
            rows.append((L("写给自己的话", "Note to self"), note))
        out.append('<table cellspacing="0">' + "".join(
            f"<tr><td {_TD}><span style='color:{T.SUB};'>{k}</span></td><td {_TD}>{v}</td></tr>" for k, v in rows) + "</table>")
        for lvl, text in p.flags:
            col, dot = _FLAG.get(lvl, _FLAG["info"])
            out.append(f'<p style="margin:4px 0;">{_span(dot, col)} {esc(text)}</p>')
        if p.missing:
            out.append(_note(L(f"还没填：{'、'.join(p.missing)}。这些数字需要你自己决定，程序不会替你填。",
                               f"Not filled in yet: {', '.join(p.missing)}. You need to decide these numbers yourself; the program will not fill them in."), T.AMBER))
    return "".join(out)


def bottoms_html(bottoms: dict, pal: T.Palette, opened: set | None = None) -> str:
    from ..quant.bottom import LABELS
    out = [_h(L("筑底观察", "Bottoming watch"), L("量价 9 项条件，价格和成交量都达到门槛才提醒；只是形态统计，不是预测。阶段和评级见“筑底跟踪”页",
                                                 "nine price and volume conditions; alerts only when both reach their thresholds. Pattern statistics, not a prediction. Stage and grade: base tracker page"))]
    for sym, b in bottoms.items():
        if not b.eligible:
            out.append(f'<p style="margin:5px 0;"><b>{esc(sym)}</b>　<span style="color:{T.SUB};">'
                       f'{L(f"距 52 周高点 {b.drawdown_pct:.1f}%，跌幅不够大，不在筑底观察范围内。", f"{b.drawdown_pct:.1f}% below the 52-week high; the drop is not large enough for the bottoming watch.")}</span></p>')
            continue
        col = pal.up if b.triggered else T.SUB
        state = L("已达到提醒门槛", "alert threshold reached") if b.triggered else L("未达到", "not reached")
        head = (f'<b>{esc(sym)}</b>　{_span(b.summary, col, True)}'
                f'<span style="color:{T.SUB};">{L(f"　门槛 价格 {b.min_score}、成交量 {b.min_vol_score} · {state} · 低点 {b.base_low:,.2f}（{b.base_low_date:%m-%d}）", f"  thresholds: price {b.min_score}, volume {b.min_vol_score} · {state} · low {b.base_low:,.2f} ({b.base_low_date:%m-%d})")}</span>')
        body = []
        for key, ok, detail in b.checks:
            mark = _span("✓", pal.up, True) if ok else _span("✗", T.DIM)
            body.append(f'<p style="margin:1px 0 1px 14px; color:{T.TEXT if ok else T.SUB};">{mark} {esc(LABELS[key])}'
                        f'<span style="color:{T.SUB}; font-size:9pt;">　{esc(detail)}</span></p>')
        out.append(_fold(f"bottom:{sym}", head, "".join(body), opened, margin="8px 0 2px 0" if opened is None else "5px 0 2px 0"))
    return "".join(out)


def briefing_html(b, pal: T.Palette, refs: dict | None = None, plans: list | None = None,
                  bottoms: dict | None = None, opened: set | None = None) -> str:
    if b is None:
        return _note(L("还没有生成简报（等待第一次行情刷新）。", "No briefing yet (waiting for the first quote refresh)."))
    out = [disclaimer_html(),
           f'<p style="margin:10px 0 2px 0; font-size:15pt; font-weight:bold;">{L("每日简报", "Daily briefing")}'
           f'<span style="font-size:10pt; color:{T.SUB}; font-weight:normal;">{L(f"　{esc(b.day)}　每次刷新自动更新", f"  {esc(b.day)}  updated on every refresh")}</span></p>',
           _note(L("这里汇总的是按固定规则算出的信号、参考位和你自己的纪律规则的检查结果，用来帮你每天对照，"
                   "不是买卖指令；怎么操作由你自己决定。",
                   "This page collects signals and reference levels computed by fixed rules, plus the result of checking your own discipline rules, so you can compare against them every day. "
                   "They are not buy / sell orders; what to do is up to you."))]

    out.append(_h(L("和上一次相比的变化", "Changes since last time"), L(f"对比 {b.prev_day}", f"compared with {b.prev_day}") if b.prev_day else L("今天是第一天记录", "today is the first day recorded")))
    if b.prev_day is None:
        out.append(_note(L("从下一个交易日开始，这里会列出信号翻转、跌破区间、触及止损 / 目标等变化。", "From the next trading day on, this lists changes such as signal flips, range breakdowns and stop / target hits.")))
    elif not b.changes:
        out.append(_note(L("没有状态变化。", "No status changes."), T.TEXT))
    else:
        for sym, text in b.changes:
            out.append(f'<p style="margin:3px 0;">{_span("●", T.BLUE)} <b>{esc(sym)}</b>　{esc(text)}</p>')

    out.append(_h(L("持仓状态", "Position status"), L("金额已折算成美元；价格为各自的计价货币", "amounts converted to USD; prices are in each stock's own currency")))
    if not b.held:
        out.append(_note(L("当前没有持仓。", "No positions at the moment.")))
    else:
        rows = [L(f"<tr><th {_TH}>股票</th><th {_TH} align='right'>现价</th><th {_TH} align='right'>今日</th>"
                  f"<th {_TH} align='right'>占比 / 上限</th><th {_TH} align='right'>浮动盈亏</th><th {_TH}>综合信号</th>"
                  f"<th {_TH}>震荡区间</th><th {_TH} align='right'>止损参考（距离）</th><th {_TH} align='right'>目标参考</th></tr>",
                  f"<tr><th {_TH}>Stock</th><th {_TH} align='right'>Price</th><th {_TH} align='right'>Today</th>"
                  f"<th {_TH} align='right'>Weight / cap</th><th {_TH} align='right'>Unrealised P&amp;L</th><th {_TH}>Composite signal</th>"
                  f"<th {_TH}>Trading range</th><th {_TH} align='right'>Stop ref. (distance)</th><th {_TH} align='right'>Target ref.</th></tr>")]
        for i in b.held:
            cur = "" if i.currency == "USD" else f" <span style='color:{T.DIM}; font-size:8.5pt;'>{esc(i.currency)}</span>"
            over = i.weight * 100 > i.cap_pct
            wtxt = _span(f"{i.weight*100:.1f}%", T.AMBER if over else T.TEXT, over) + \
                f"<span style='color:{T.DIM};'> / {i.cap_pct:g}%</span>"
            src = "" if i.levels_src == "user" else "≈"
            if i.stop:
                below = i.stop_dist_pct is not None and i.stop_dist_pct < 0
                dist = "" if i.stop_dist_pct is None else L(f"（{i.stop_dist_pct:+.1f}%）", f" ({i.stop_dist_pct:+.1f}%)")
                stop = _span(f"{src}{T.price(i.stop)}{dist}", T.RED if below else T.TEXT, below)
            else:
                stop = "—"
            sig = _span(f"{esc(i.stance)} {i.composite:+.2f}", pal.stance(i.stance), True) if i.has_data else \
                _span(L("无数据", "No data"), T.DIM)
            rcol = {"buy": pal.up, "sell": pal.down, "breakdown": pal.down, "breakout_up": pal.up}.get(i.range_status, T.SUB)
            rows.append(
                f"<tr><td {_TD}><b>{esc(i.symbol)}</b></td><td {_TD} align='right'>{T.price(i.price)}{cur}</td>"
                f"<td {_TD} align='right'>{_span(T.pct(i.day_pct), pal.sign(i.day_pct))}</td>"
                f"<td {_TD} align='right'>{wtxt}</td>"
                f"<td {_TD} align='right'>{_span(T.pct(i.upl_pct, 1), pal.sign(i.upl_pct))}</td>"
                f"<td {_TD}>{sig}</td><td {_TD}>{_span(esc(i.range_label or '—'), rcol)}</td>"
                f"<td {_TD} align='right'>{stop}</td>"
                f"<td {_TD} align='right'>{(src + T.price(i.target)) if i.target else '—'}</td></tr>")
        out.append(f'<table cellspacing="0" width="100%">{"".join(rows)}</table>')
        out.append(_note(L("≈ = 按 ATR 自动估算的参考位（右键股票可以设成你自己的止损 / 目标 / 仓位上限）。"
                           "距离 = 现价高于止损参考位的幅度，负数表示已在其下方。",
                           "≈ = reference level estimated automatically from ATR (right-click a stock to set your own stop / target / position cap). "
                           "Distance = how far the price is above the stop reference; a negative number means it is already below it.")))

    if refs:
        out.append(reference_html(refs, pal))
    if plans is not None:
        out.append(plans_html(plans, pal, opened))
    if bottoms:
        out.append(bottoms_html(bottoms, pal, opened))

    out.append(_h(L("规则检查", "Rule check"), L("对照你的纪律规则，今天哪些条件成立", "which of your discipline-rule conditions hold today")))
    any_flag = False
    for i in b.held + b.watch:
        for lvl, text in i.flags:
            any_flag = True
            col, dot = _FLAG.get(lvl, _FLAG["info"])
            out.append(f'<p style="margin:4px 0; line-height:145%;">{_span(dot, col)} <b>{esc(i.symbol)}</b>　{esc(text)}</p>')
    if not any_flag:
        out.append(_note(L("今天没有规则条件成立。", "No rule conditions hold today."), T.TEXT))
    out.append(_note(L(f"本月成交 {b.month_trades} 笔，上月 {b.prev_month_trades} 笔。", f"Trades this month: {b.month_trades}; last month: {b.prev_month_trades}.")))

    if b.rebalance:
        out.append(_h(L(f"与参考配置的差额：{b.rebalance_method}", f"Gap to the reference allocation: {b.rebalance_method}"), L("目标 − 当前；只是计算结果", "target − current; just a calculation result")))
        rows = [L(f"<tr><th {_TH}>股票</th><th {_TH} align='right'>当前占比</th><th {_TH} align='right'>参考占比</th>"
                  f"<th {_TH} align='right'>差额（美元）</th><th {_TH} align='right'>约合股数</th></tr>",
                  f"<tr><th {_TH}>Stock</th><th {_TH} align='right'>Current weight</th><th {_TH} align='right'>Reference weight</th>"
                  f"<th {_TH} align='right'>Gap (USD)</th><th {_TH} align='right'>≈ Shares</th></tr>")]
        for r in b.rebalance:
            sh = f"{r['delta_shares']:+.0f}" if r["delta_shares"] else "—"
            rows.append(f"<tr><td {_TD}><b>{esc(r['symbol'])}</b></td><td {_TD} align='right'>{r['current']*100:.1f}%</td>"
                        f"<td {_TD} align='right'>{r['target']*100:.1f}%</td>"
                        f"<td {_TD} align='right'>{_span(T.money(r['delta_value'], True, 0), pal.sign(r['delta_value']), True)}</td>"
                        f"<td {_TD} align='right'>{sh}</td></tr>")
        out.append(f'<table cellspacing="0" width="100%">{"".join(rows)}</table>')
        out.append(_note(L("参考配置只按历史波动和相关性分散风险，不预测收益；范围是全部自选股。它不是调仓指令，"
                           "税费、交易成本和你自己的判断都没有算在内。方法可在“组合优化”页切换比较。",
                           "The reference allocation only spreads risk using historical volatility and correlation; it does not predict returns, and it covers the whole watchlist. It is not a rebalancing order; "
                           "taxes, trading costs and your own judgement are not included. You can switch and compare methods on the portfolio optimisation page.")))

    if b.watch:
        out.append(_h(L("自选（未持仓）", "Watchlist (not held)")))
        rows = [L(f"<tr><th {_TH}>股票</th><th {_TH} align='right'>现价</th><th {_TH} align='right'>今日</th>"
                  f"<th {_TH}>综合信号</th><th {_TH}>震荡区间</th><th {_TH}>变化</th></tr>",
                  f"<tr><th {_TH}>Stock</th><th {_TH} align='right'>Price</th><th {_TH} align='right'>Today</th>"
                  f"<th {_TH}>Composite signal</th><th {_TH}>Trading range</th><th {_TH}>Change</th></tr>")]
        for i in b.watch:
            sig = _span(f"{esc(i.stance)} {i.composite:+.2f}", pal.stance(i.stance), True) if i.has_data else _span(L("无数据", "No data"), T.DIM)
            rows.append(f"<tr><td {_TD}><b>{esc(i.symbol)}</b></td><td {_TD} align='right'>{T.price(i.price)}</td>"
                        f"<td {_TD} align='right'>{_span(T.pct(i.day_pct), pal.sign(i.day_pct))}</td><td {_TD}>{sig}</td>"
                        f"<td {_TD}><span style='color:{T.SUB};'>{esc(i.range_label or '—')}</span></td>"
                        f"<td {_TD}><span style='color:{T.SUB};'>{esc(L('；', '; ').join(i.changes)) or '—'}</span></td></tr>")
        out.append(f'<table cellspacing="0" width="100%">{"".join(rows)}</table>')

    for n in b.notes:
        out.append(_note("· " + esc(n), T.AMBER))
    return "".join(out)


# ---- portfolio optimisation ------------------------------------------------------------------

def portfolio_html(snap: Snapshot, method: str, pal: T.Palette, min_trade_pct: float = 1.0) -> str:
    out = [disclaimer_html()]
    held = [v for v in snap.tickers if v.value > 0]
    out.append(_h(L("组合概览", "Portfolio overview")))
    out.append(f'<p style="margin:4px 0; line-height:150%;">{L("持仓市值", "Position value")} <b>{T.money(snap.total_value)}</b>{L("　·　今日 ", "  ·  today ")}'
               f'{_span(T.money(snap.day_pnl, True) + L("（", " (") + T.pct(snap.day_pct) + L("）", ")"), pal.sign(snap.day_pnl), True)}{L("　·　浮动盈亏 ", "  ·  unrealised P&amp;L ")}'
               f'{_span(T.money(snap.total_upl, True), pal.sign(snap.total_upl), True)}'
               + (L(f"　·　现金 {T.money(snap.cash)}", f"  ·  cash {T.money(snap.cash)}") if snap.cash is not None else "")
               + L(f"　·　用于仓位计算的账户规模 {T.money(snap.equity)}", f"  ·  account size used for position sizing {T.money(snap.equity)}") + "</p>")
    c = snap.conc
    if c and c.weights:
        out.append(_note(L(f"最大持仓 {esc(c.max_symbol)} {c.max_weight*100:.1f}%　·　前三合计 {c.top3*100:.1f}%　·　"
                           f"有效分散度 ≈ {c.effective_n:.1f} 只等权股票",
                           f"Largest holding {esc(c.max_symbol)} {c.max_weight*100:.1f}%  ·  top three combined {c.top3*100:.1f}%  ·  "
                           f"effective diversification ≈ {c.effective_n:.1f} equal-weight stocks"), T.TEXT))
        for w in c.warnings:
            out.append(_note("⚠ " + esc(w), T.AMBER))
    if not held:
        out.append(_note(L("当前没有持仓。下面的权重是在自选股范围内的理论配置。", "No positions at the moment. The weights below are a theoretical allocation across the watchlist.")))

    opt = snap.opt
    if not opt:
        out.append(_note(L("至少需要 2 只有足够历史数据的股票才能做组合优化。", "Portfolio optimisation needs at least 2 stocks with enough history.")))
        return "".join(out)
    out.append(_h(L("目标权重对比", "Target weight comparison"), L("只做多 · 不加杠杆", "long only · no leverage")))
    total = snap.total_value
    cur = {v.symbol: (v.value / total if total else 0.0) for v in snap.tickers}
    head = "".join(f"<th {_TH} align='right'>{esc(optimizer.METHODS[m])}{' ◀' if m == method else ''}</th>" for m in optimizer.METHODS)
    rows = [L(f"<tr><th {_TH}>股票</th><th {_TH} align='right'>当前</th>{head}</tr>", f"<tr><th {_TH}>Stock</th><th {_TH} align='right'>Current</th>{head}</tr>")]
    for s in opt.symbols:
        cells = "".join(
            f"<td {_TD} align='right'>{_span(f'{opt.weights[m][s]*100:.1f}%', T.TEXT if m == method else T.SUB, m == method)}</td>"
            for m in optimizer.METHODS)
        rows.append(f"<tr><td {_TD}><b>{esc(s)}</b></td><td {_TD} align='right'>{cur.get(s, 0)*100:.1f}%</td>{cells}</tr>")
    for label, key, fmt in ((L("预期年化收益*", "Expected annual return*"), "ret", "{:+.1f}%"), (L("年化波动", "Annualised volatility"), "vol", "{:.1f}%"), (L("夏普*", "Sharpe*"), "sharpe", "{:.2f}")):
        cells = "".join(
            f"<td {_TD} align='right'><span style='color:{T.SUB};'>"
            f"{fmt.format(opt.stats[m][key] * (1 if key == 'sharpe' else 100))}</span></td>" for m in optimizer.METHODS)
        rows.append(f"<tr><td {_TD}><span style='color:{T.SUB};'>{label}</span></td><td {_TD}></td>{cells}</tr>")
    out.append(f'<table cellspacing="0" width="100%">{"".join(rows)}</table>')
    out.append(_note(L("* 预期收益 / 夏普来自历史均值，只是样本内的数字，不是预测。", "* Expected return / Sharpe come from historical averages; they are in-sample numbers, not a prediction.")))

    out.append(_h(L(f"再平衡差额：{optimizer.METHODS[method]}", f"Rebalancing gap: {optimizer.METHODS[method]}"), L("目标 − 当前；正数表示低配", "target − current; a positive number means underweight")))
    if total > 0:
        prices = {v.symbol: v.price * (v.fx or 1.0) for v in snap.tickers if not math.isnan(v.price)}
        # stocks without enough history are not part of the optimisation: leave them out instead of
        # showing a target of 0 (which would read as "sell everything")
        skipped = [v.symbol for v in snap.tickers if v.value > 0 and v.symbol not in opt.symbols]
        inside = {v.symbol: v.value for v in snap.tickers if v.symbol in opt.symbols}
        if skipped:
            out.append(_note(L(f"{'、'.join(esc(x) for x in skipped)} 的历史数据不足，没有参与计算；"
                               "下面的差额只在其余股票之间计算，不代表对它的任何判断。",
                               f"{', '.join(esc(x) for x in skipped)}: not enough history, so left out of the calculation; "
                               "the gaps below are computed among the remaining stocks only and say nothing about it."), T.AMBER))
        d = optimizer.rebalance_deltas(inside, opt.weights[method], prices, sum(inside.values()), min_trade_pct)
        rows = [L(f"<tr><th {_TH}>股票</th><th {_TH} align='right'>当前市值</th><th {_TH} align='right'>目标市值</th>"
                  f"<th {_TH} align='right'>差额</th><th {_TH} align='right'>约合股数</th></tr>",
                  f"<tr><th {_TH}>Stock</th><th {_TH} align='right'>Current value</th><th {_TH} align='right'>Target value</th>"
                  f"<th {_TH} align='right'>Gap</th><th {_TH} align='right'>≈ Shares</th></tr>")]
        for sym, r in d.sort_values("delta_value").iterrows():
            dv = r["delta_value"]
            txt = _span(T.money(dv, True, 0), pal.sign(dv), True) if dv else f"<span style='color:{T.DIM};'>{L('差额很小，忽略', 'gap too small, ignored')}</span>"
            sh = f"{r['delta_shares']:+.0f}" if r["delta_shares"] else "—"
            rows.append(f"<tr><td {_TD}><b>{esc(sym)}</b></td><td {_TD} align='right'>{T.money(r['current_value'], decimals=0)}</td>"
                        f"<td {_TD} align='right'>{T.money(r['target_value'], decimals=0)}</td>"
                        f"<td {_TD} align='right'>{txt}</td><td {_TD} align='right'>{sh}</td></tr>")
        out.append(f'<table cellspacing="0" width="100%">{"".join(rows)}</table>')
        out.append(_note(L(f"小于组合 {min_trade_pct:g}% 的差额不提示。这里只是算出差额，是否调整、何时调整、"
                           "税费和交易成本都需要你自己考虑；本程序不会下单。",
                           f"Gaps smaller than {min_trade_pct:g}% of the portfolio are not shown. This only calculates the gap; whether and when to adjust, "
                           "plus taxes and trading costs, are for you to consider. This program does not place orders.")))
    else:
        out.append(_note(L("没有持仓，无法计算差额。", "No positions, so the gap cannot be calculated.")))
    out.append(_h(L("关于“收益最大化”的实话", "An honest word on \"maximising returns\"")))
    for n in opt.notes:
        out.append(_note("· " + esc(n)))
    out.append(_note(L("· 没有任何方法能可靠地“最大化收益”。能控制的是风险：仓位大小、分散程度、止损纪律。"
                       "建议优先参考风险平价 / 最小波动的方向，而不是照搬最大夏普的数字。",
                       "· No method can reliably \"maximise returns\". What you can control is risk: position size, diversification, stop discipline. "
                       "Consider leaning towards risk parity / minimum volatility rather than copying the maximum-Sharpe numbers.")))
    return "".join(out)


# ---- behaviour alerts ------------------------------------------------------------------------

_SEV = {"high": (T.RED, L("高", "High")), "warn": (T.AMBER, L("中", "Medium")), "info": (T.BLUE, L("提示", "Note"))}

# ---- folding, and the alert inbox ---------------------------------------------------------------
#
# Long pages are folded: a line the reader clicks ("toggle:<key>") opens the part under it. The hub keeps the set
# of keys the reader has flipped and passes it as ``opened``; ``None`` means "no folding", and everything is shown
# (what the tests and the mail-free callers get).


def _fold(key: str, head: str, body: str, opened: set | None, default_open: bool = False, margin: str = "6px 0 2px 0") -> str:
    if opened is None:
        return f'<p style="margin:{margin};">{head}</p>' + body
    is_open = (key in opened) != default_open
    return (f'<p style="margin:{margin};"><a href="toggle:{esc(key)}" style="color:{T.TEXT}; text-decoration:none;">'
            f'{_span("▾" if is_open else "▸", T.BLUE)} {head}</a></p>' + (body if is_open else ""))


def _ths(names, right=()) -> str:
    """Header cells of a table; the columns in ``right`` are right-aligned."""
    return "".join(f"<th {_TH} align='right'>{x}</th>" if n in right else f"<th {_TH}>{x}</th>" for n, x in enumerate(names))


_SEP = f'<span style="color:{T.DIM};">&nbsp;&nbsp;&nbsp;·&nbsp;&nbsp;&nbsp;</span>'
_URL = re.compile(r"(https?://[^\s<，。；）】]+)")
_LINK = rf'<a href="\1" style="color:{T.BLUE}; text-decoration:none;">\1</a>'


def _br(text: str) -> str:
    """``text`` in brackets, in the language's own style."""
    return L(f"（{text}）", f" ({text})")


def _go(href: str, text: str, color: str = T.BLUE) -> str:
    return f'<a href="{esc(href)}" style="color:{color}; text-decoration:none;">{text}</a>'


ALERT_CATS = (("all", L("全部", "All")), ("holdings", L("持仓与计划", "Holdings & plans")), ("behaviour", L("我的操作", "My trading")),
              ("market", L("大盘与利率", "Market & rates")), ("flow", L("异动", "Unusual activity")),
              ("filings", L("资金与披露", "Positioning & filings")))
_CAT_OF = {"bottoming": "holdings", "plan_level": "holdings", "range": "holdings", "index_level": "market", "rates": "market",
           "flow": "flow", "funds": "filings", "congress": "filings"}
_CAT_RANK = {"holdings": 0, "market": 1, "behaviour": 2, "filings": 3, "flow": 4}     # within a day and a severity: the user's own first
PUBLIC_KINDS = ("bottoming", "flow", "index_level", "congress", "range", "rates", "funds")     # say nothing about the user's own account
_WEEKDAY = (L("周一", "Mon"), L("周二", "Tue"), L("周三", "Wed"), L("周四", "Thu"), L("周五", "Fri"), L("周六", "Sat"), L("周日", "Sun"))


def alert_category(a: Alert) -> str:
    """Which of ``ALERT_CATS`` an alert belongs to; the detectors of the user's own trades are the rest."""
    return _CAT_OF.get(a.kind, "behaviour")


def fresh_alerts(alerts: list[Alert], now: float | None = None, hours: float = 24.0) -> list[Alert]:
    """Medium and high alerts of the last ``hours``: what the badges count."""
    cut = (now or time.time()) - hours * 3600
    return [a for a in alerts if a.created >= cut and a.severity in ("high", "warn")]


def alert_summary(a: Alert, limit: int = 118) -> str:
    """The first line of the write-up that says something (not a section heading), cut to one row."""
    line = ""
    for x in a.body.split("\n"):
        x = x.strip()
        tagged = x.startswith("【") and len(x.partition("】")[2].strip()) >= 8 or x.startswith("[") and len(x.partition("]")[2].strip()) >= 8
        if x and (tagged or not is_head(x)):              # "【演示数据】你在…" is a sentence with a tag, not a heading
            line = x
            break
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"


def _alert_card(a: Alert, snooze_days: float, opened: set | None, when: str, show_cat: bool = True) -> str:
    col, sev = _SEV.get(a.severity, _SEV["info"])
    key = "a:" + a.id
    is_open = opened is None or key in opened
    title = f'<span style="font-size:{"11" if is_open else "10.5"}pt; font-weight:bold;">{esc(a.title)}</span>'
    if opened is not None:
        title = (f'<a name="{esc(a.id)}"></a><a href="toggle:{esc(key)}" style="color:{T.TEXT}; text-decoration:none;">'
                 f'{_span("▾" if is_open else "▸", T.BLUE)} {title}</a>')
    cat = dict(ALERT_CATS).get(alert_category(a), "")
    meta = (f'<span style="color:{col}; font-size:8.5pt;">　● {sev}</span>'
            f'<span style="color:{T.DIM}; font-size:8.5pt;">　{(esc(cat) + " · ") if show_cat and opened is not None else ""}{when}</span>')
    if is_open:
        body = "<br>".join(f'<b style="color:{T.SUB};">{esc(x)}</b>' if is_head(x) else
                           _URL.sub(_LINK, esc(x)) for x in a.body.split("\n"))        # the text is escaped already
        rest = (f'<p style="margin:6px 0; line-height:150%; color:{T.TEXT};">{body}</p>'
                + _go(f"snooze:{a.id}", L(f"稍后提醒（{snooze_days:g} 天）", f"Remind me later ({snooze_days:g} days)"))
                + L("　　", "  ") + _go(f"dismiss:{a.id}", L("知道了，不再显示", "Got it, do not show again"), T.SUB))
    else:
        rest = f'<br><span style="color:{T.SUB}; font-size:9pt;">{esc(alert_summary(a))}</span>' if alert_summary(a) else ''
    pad = "10px 14px" if is_open else "6px 12px"
    return (f'<table cellspacing="0" cellpadding="0" width="100%" style="margin:{"10" if opened is None else "4"}px 0;"><tr>'
            f'<td width="4" bgcolor="{col}"></td><td bgcolor="{T.PANEL}" style="padding:{pad};">{title}{meta}{rest}</td></tr></table>')


def alerts_html(alerts: list[Alert], snap: Snapshot | None, snooze_days: float = 7, opened: set | None = None,
                cat: str = "all", now: float | None = None) -> str:
    """Every alert, newest day first. With ``opened`` (the hub) each alert is one row that opens on a click, the list
    can be narrowed to one category and alerts older than a week are folded away."""
    demo = (_note(L("当前没有券商成交记录，下面带【演示数据】的提醒来自程序生成的示例成交，"
                    "只是为了展示功能。接入券商或导入 CSV 后它们会自动消失。",
                    "There are no broker trade records at the moment; the alerts below marked [Demo data] come from sample trades generated by the program, "
                    "only to show the feature. They disappear once you connect a broker or import a CSV."), T.AMBER)
            if snap is not None and snap.demo_trades else "")
    if opened is None:                                            # plain list, everything open
        out = [_note(L("提醒在每次同步之后生成（程序看不到你尚未下的单），针对的是你自己的操作模式，而不是行情预测。"
                       "想在下单前检查，请用“交易前检查”页。",
                       "Alerts are generated after each sync (the program cannot see orders you have not placed yet) and are about your own trading patterns, not market predictions. "
                       "To check before placing an order, use the pre-trade check page."), T.SUB), demo]
        if not alerts:
            out.append(L('<p style="margin:30px 0; font-size:12pt; color:%s;" align="center">目前没有需要提醒的行为。保持纪律 👍</p>',
                         '<p style="margin:30px 0; font-size:12pt; color:%s;" align="center">No behaviour to flag right now. Keep up the discipline 👍</p>') % T.SUB)
        for a in alerts:
            out.append(_alert_card(a, snooze_days, None, datetime.fromtimestamp(a.created).strftime("%m-%d %H:%M") if a.created else ""))
        return "".join(out)

    now = now or time.time()
    today = datetime.fromtimestamp(now).date()
    count = {k: sum(1 for a in alerts if k == "all" or alert_category(a) == k) for k, _ in ALERT_CATS}
    chips = []
    for k, label in ALERT_CATS:
        if k != "all" and not count[k]:
            continue
        on = k == cat
        chips.append(f'<a href="cat:{k}" style="text-decoration:none; color:{T.TEXT if on else T.SUB};">'
                     f'<span style="{"font-weight:bold; " if on else ""}background-color:{"#24364f" if on else T.PANEL};">&nbsp;&nbsp;{esc(label)} {count[k]}&nbsp;&nbsp;</span></a>')
    out = [_note(L("所有提醒按天排列，点标题展开全文；展开后可以“稍后提醒”或“不再显示”。只是信号，不是买卖建议。",
                   "Every alert, by day; click a title for the full write-up, where it can be postponed or dismissed. Signals only, not recommendations."), T.SUB),
           demo, f'<p style="margin:8px 0 4px 0; font-size:10pt;">{"&nbsp;&nbsp;".join(chips)}</p>']
    shown = [a for a in alerts if cat == "all" or alert_category(a) == cat]
    if not shown:
        out.append(L('<p style="margin:30px 0; font-size:12pt; color:%s;" align="center">目前没有提醒。</p>',
                     '<p style="margin:30px 0; font-size:12pt; color:%s;" align="center">No alerts right now.</p>') % T.SUB)
        return "".join(out)
    rank = {"high": 0, "warn": 1, "info": 2}
    days: dict = {}
    for a in shown:
        days.setdefault(datetime.fromtimestamp(a.created).date() if a.created else today, []).append(a)
    old: list[str] = []
    n_old = 0
    for d in sorted(days, reverse=True):
        items = sorted(days[d], key=lambda a: (rank.get(a.severity, 2), _CAT_RANK.get(alert_category(a), 9), -a.created))
        age = (today - d).days
        label = L("今天", "Today") if age == 0 else L("昨天", "Yesterday") if age == 1 else f"{d:%m-%d} {_WEEKDAY[d.weekday()]}"
        block = [_h(label, L(f"{len(items)} 条", f"{len(items)}"))]
        block += [_alert_card(a, snooze_days, opened, datetime.fromtimestamp(a.created).strftime("%H:%M") if a.created else "", cat == "all") for a in items]
        if age > 7:
            old += block
            n_old += len(items)
        else:
            out += block
    if old:
        out.append(_fold("alerts:older", f'<span style="color:{T.SUB};">{L(f"一周以前的 {n_old} 条", f"{n_old} older than a week")}</span>', "".join(old), opened,
                         margin="14px 0 2px 0"))
    return "".join(out)


# ---- overview: what needs a look now ---------------------------------------------------------------


def _plan_brief(p, pal: T.Palette) -> str:
    """One row of a written plan: how far the price is from its levels."""
    cp = p.check_price
    ok = cp == cp and bool(cp)
    g = (lambda x: L(f"（{(x / cp - 1) * 100:+.1f}%）", f" ({(x / cp - 1) * 100:+.1f}%)")) if ok else (lambda x: "")
    parts = []
    if any(e[0] == "buy" for e in p.events):
        parts.append(_span(L("买入价位出现止跌形态", "stop-falling pattern at a buy level"), pal.up, True))
    elif p.buy_levels:
        near = min(p.buy_levels, key=lambda x: abs(x / cp - 1)) if ok else max(p.buy_levels)
        parts.append(L(f"买入位 {plan_fmt(near)}{g(near)}", f"buy {plan_fmt(near)}{g(near)}"))
    if p.next_level:
        parts.append(L(f"减仓位 {plan_fmt(p.next_level)}{g(p.next_level)}", f"trim {plan_fmt(p.next_level)}{g(p.next_level)}"))
    if p.exit_below:
        under = ok and cp < p.exit_below
        text = L(f"底线 {plan_fmt(p.exit_below)}{g(p.exit_below)}", f"floor {plan_fmt(p.exit_below)}{g(p.exit_below)}")
        parts.append(_span(text, T.RED, True) if under else text)
    if p.max_weight_pct:
        over = p.weight_pct > p.max_weight_pct
        text = L(f"上限 {p.max_weight_pct:g}%", f"cap {p.max_weight_pct:g}%")
        parts.append(_span(text, T.AMBER, True) if over else text)
    elif p.target_weight_pct is not None:
        parts.append(L(f"目标占比 {p.target_weight_pct:g}%", f"target weight {p.target_weight_pct:g}%"))
    text = " · ".join(parts) if parts else _span(_PLAN_MISSING, T.DIM)
    if p.follow:
        text += f'<span style="color:{T.DIM}; font-size:8.5pt;">{L(f"　按 {esc(p.follow)}", f"  by {esc(p.follow)}")}</span>'
    return text


def overview_html(snap: Snapshot | None, pal: T.Palette, now: float | None = None) -> str:
    """The first page: the market against its key levels, the alerts that need a look, every holding with its stage
    and the distance to the levels of its plan. Each part links to the page with the detail."""
    from .. import insight
    if snap is None:
        return _note(L("还没有数据（等待第一次刷新）。", "No data yet (waiting for the first refresh)."))
    now = now or time.time()
    private = T.PRIVATE
    t = time.strftime("%m-%d %H:%M", time.localtime(snap.ts))
    out = [f'<p style="margin:6px 0 2px 0; font-size:15pt; font-weight:bold;">{L("总览", "Overview")}'
           f'<span style="font-size:10pt; color:{T.SUB}; font-weight:normal;">{L(f"　更新于 {t}", f"  updated {t}")}</span></p>']
    if snap.market_msg:
        out.append(_note("⚠ " + esc(snap.market_msg), T.AMBER))
    for name, (state, msg) in snap.sources.items():
        if state == "error":
            out.append(_note(f'{_span("●", T.RED)} {esc(msg)}　' + _go("page:sources", L("数据源与设置 →", "Sources & settings →"))))

    # -- the market
    idx = getattr(snap, "indices", None) or {}
    rows = []
    for st in idx.values():
        if st.price != st.price:
            continue
        lv = lambda x: (f"{esc(x.name)}{'' if x.kind == 'zone' else ' ' + insight.num(x.value)}"         # a zone's name holds its prices
                        f"<span style='color:{T.SUB};'>{_br(insight.gap(x.value, st.price))}</span>")
        up, dn = st.above()[:1], st.below()[:1]
        if st.broken:
            ev = _span(L("跌破 ", "below ") + esc(L("、", ", ").join(x.name for x in st.broken[:2])), pal.down, True)
        elif st.reclaimed:
            ev = _span(L("站上 ", "above ") + esc(L("、", ", ").join(x.name for x in st.reclaimed[:2])), pal.up, True)
        else:
            ev = _span("—", T.DIM)
        rows.append(f"<tr><td {_TD}><b>{esc(st.name)}</b>{_span(L('　盘中', '  live'), T.DIM) if st.live else ''}</td>"
                    f"<td {_TD} align='right'>{insight.num(st.price)}</td><td {_TD} align='right'>{_span(T.pct(st.day_pct), pal.sign(st.day_pct))}</td>"
                    f"<td {_TD}>{lv(up[0]) if up else '—'}</td><td {_TD}>{lv(dn[0]) if dn else '—'}</td><td {_TD}>{ev}</td></tr>")
    if snap.vix and snap.vix.get("price"):
        v = snap.vix
        rows.append(f"<tr><td {_TD}><b>VIX</b></td><td {_TD} align='right'>{v['price']:.2f}</td>"
                    f"<td {_TD} align='right'>{_span(T.pct(v.get('pct') or 0.0), pal.sign(v.get('pct') or 0.0))}</td><td {_TD}></td><td {_TD}></td><td {_TD}></td></tr>")
    if rows:
        out.append(_h(L("大盘", "Market"), L("指数和离它最近的关键位；括号里是关键位相对现价的位置", "indices and their nearest key levels; in brackets, where the level is against the price")))
        head = _ths((L("指数", "Index"), L("现价", "Price"), L("今日", "Today"), L("上方最近的关键位", "Nearest level above"),
                     L("下方最近的关键位", "Nearest level below"), L("今天", "Today's breaks")), (1, 2))
        out.append(f'<table cellspacing="0" width="100%"><tr>{head}</tr>{"".join(rows)}</table>')
        more = [_go("page:playbook", L("大盘预案 →", "Playbook →"))]
        if snap.flow is not None and snap.flow.ts:
            hot = sum(1 for i in snap.flow.items if i.severity != "info")
            more.append(_go("page:flow", L(f"异动扫描（{hot} 条达到门槛）→", f"Unusual-activity scan ({hot} over the threshold) →")))
        out.append(f'<p style="margin:6px 0 0 10px; font-size:9pt;">{_SEP.join(more)}</p>')

    # -- alerts that need a look
    watch = {v.symbol for v in snap.tickers}
    pick = [a for a in fresh_alerts(snap.alerts, now, 36.0)
            if (alert_category(a) != "flow" or a.symbol in watch) and (not private or a.kind in PUBLIC_KINDS)]
    pick.sort(key=lambda a: (0 if a.severity == "high" else 1, _CAT_RANK.get(alert_category(a), 9), -a.created))
    out.append(_h(L("需要你看的", "Needs a look"), L("近 36 小时里中、高级别的提醒（与自选无关的异动不列）；点标题看全文", "medium and high alerts of the last 36 hours (scan hits unrelated to the watchlist are left out); click a title for the write-up")))
    if not pick:
        out.append(_note(L("近 36 小时没有中、高级别的提醒。", "No medium or high alerts in the last 36 hours."), T.TEXT))
    for a in pick[:5]:
        col, _sev = _SEV.get(a.severity, _SEV["info"])
        when = datetime.fromtimestamp(a.created).strftime("%m-%d %H:%M") if a.created else ""
        out.append(f'<table cellspacing="0" cellpadding="0" width="100%" style="margin:4px 0;"><tr><td width="4" bgcolor="{col}"></td>'
                   f'<td bgcolor="{T.PANEL}" style="padding:6px 12px;">{_go("alert:" + a.id, f"<b>{esc(a.title)}</b>", T.TEXT)}'
                   f'<span style="color:{T.DIM}; font-size:8.5pt;">　{esc(dict(ALERT_CATS).get(alert_category(a), ""))} · {when}</span>'
                   + (f'<br><span style="color:{T.SUB}; font-size:9pt;">{esc(alert_summary(a))}</span>' if alert_summary(a) else "") + '</td></tr></table>')
    n_all = len(snap.alerts)
    rest = len(pick) - min(len(pick), 5)
    out.append(f'<p style="margin:6px 0 0 10px; font-size:9pt;">'
               + (L(f"另有 {rest} 条没有列出。　", f"{rest} more not listed.  ") if rest > 0 else "")
               + _go("page:alerts", L(f"全部提醒（{n_all}）→", f"All alerts ({n_all}) →")) + "</p>")

    # -- holdings and plans
    bases = getattr(snap, "bases", None) or {}
    plans = {p.symbol: p for p in (snap.plans or [])}
    held = [v for v in snap.tickers if v.qty]
    waiting = [v for v in snap.tickers if not v.qty and v.symbol in plans]
    stage_col = {"falling": pal.down, "stopped": T.AMBER, "basing": T.AMBER, "right": pal.up, "none": T.SUB}
    grade_col = {"solid": pal.up, "weak": T.SUB}
    out.append(_h(L("持仓与计划", "Holdings and plans"), L("点股票名看图表与依据；阶段的依据在“筑底跟踪”页", "click a symbol for its chart and rationale; the stage is explained on the base tracker page")))
    if not held and not waiting:
        out.append(_note(L("当前没有持仓，也没有写计划的股票。", "No positions and no stocks with a plan.")))
    else:
        rows = []
        for v in held + waiting:
            b = bases.get(v.symbol)
            p = plans.get(v.symbol)
            cur = "" if v.currency == "USD" else f" <span style='color:{T.DIM}; font-size:8.5pt;'>{esc(v.currency)}</span>"
            if b is not None and b.ok:
                stage = _span(esc(b.label), stage_col[b.stage], True)
                if b.stage in ("basing", "right"):
                    stage += " " + _span(f"{b.core}/4", grade_col[b.grade])
                where = (f"{insight.gap(b.low, b.close)} / {insight.gap(b.neck, b.close) if b.neck == b.neck else '—'}"
                         if b.stage != "none" else _span("—", T.DIM))
            else:
                stage, where = _span(L("未跟踪（未持仓，计划里没有买入）", "not tracked (not held, no buying in the plan)") if not v.qty else "—", T.DIM), _span("—", T.DIM)
            if not v.qty:
                weight, upl = _span(L("未持仓", "not held"), T.DIM), ""
            elif private:
                weight, upl = T.MASK, T.MASK
            else:
                weight, upl = f"{v.weight * 100:.1f}%", _span(T.pct(v.upl_pct, 1), pal.sign(v.upl_pct))
            plan = T.MASK if private and p is not None else (_plan_brief(p, pal) + "　" + _go("plan:" + v.symbol, L("编辑", "edit"))) if p is not None \
                else _go("plan:" + v.symbol, L("写一份计划…", "write a plan…"), T.DIM)
            rows.append(f"<tr><td {_TD}>{_go('detail:' + v.symbol, f'<b>{esc(v.symbol)}</b>', T.TEXT)}</td>"
                        f"<td {_TD} align='right'>{T.price(v.price)}{cur}</td><td {_TD} align='right'>{_span(T.pct(v.day_pct), pal.sign(v.day_pct))}</td>"
                        f"<td {_TD} align='right'>{weight}</td><td {_TD} align='right'>{upl}</td>"
                        f"<td {_TD}>{stage}</td><td {_TD} align='right'>{where}</td><td {_TD}>{plan}</td></tr>")
        head = _ths((L("股票", "Stock"), L("现价", "Price"), L("今日", "Today"), L("占比", "Weight"), L("浮动盈亏", "Unrealised"),
                     L("阶段", "Stage"), L("离低点 / 颈线", "To low / neckline"), L("我的计划", "My plan")), (1, 2, 3, 4, 6))
        out.append(f'<table cellspacing="0" width="100%"><tr>{head}</tr>{"".join(rows)}</table>')
        out.append(_note(L("“阶段”后面的 n/4 = 计入评级的 4 项检验里成立几项。“离低点 / 颈线”和计划里括号中的百分比，都是那个价位相对现价的位置：−5% = 在现价下方 5%。"
                           "买入位要等止跌形态成立才提醒。",
                           "n/4 after the stage = how many of the four counting tests hold. 'To low / neckline' and the percentages in the plan say where that level is against "
                           "the price: −5% = 5% under it. A buy level is only announced once the stop-falling pattern is formed.")))
        out.append(f'<p style="margin:6px 0 0 10px; font-size:9pt;">{_go("page:briefing", L("每日简报（规则检查、计划全文）→", "Daily briefing (rule check, full plans) →"))}{_SEP}'
                   f'{_go("page:bases", L("筑底跟踪 →", "Base tracker →"))}</p>')
    out.append(disclaimer_html())
    return "".join(out)


_LVL = {"ok": (T.GREEN, "✓"), "warn": (T.AMBER, "!"), "high": (T.RED, "✕"), "info": (T.BLUE, "i")}


def pretrade_html(checks, symbol: str, side: str, qty: float, px: float) -> str:
    worst = "high" if any(c.level == "high" for c in checks) else "warn" if any(c.level == "warn" for c in checks) else "ok"
    verdict = {"high": (L("先停一下：有明显的情绪化 / 违反计划的迹象", "Pause first: clear signs of emotional trading / breaking your plan"), T.RED),
               "warn": (L("有几处需要想清楚", "A few points to think through"), T.AMBER),
               "ok": (L("没有发现情绪化交易的迹象", "No signs of emotional trading found"), T.GREEN)}[worst]
    out = [f'<p style="margin:6px 0; font-size:12pt; font-weight:bold; color:{verdict[1]};">{verdict[0]}</p>',
           _note(L(f"假设：{'买入' if side == 'BUY' else '卖出'} {qty:g} 股 {esc(symbol)} @ {T.price(px)}"
                 f"（约 {T.money(qty * px, decimals=0)}）",
                 f"Assumption: {'buy' if side == 'BUY' else 'sell'} {qty:g} shares of {esc(symbol)} @ {T.price(px)}"
                 f" (about {T.money(qty * px, decimals=0)})"), T.TEXT)]
    for c in checks:
        col, mark = _LVL.get(c.level, _LVL["info"])
        out.append(f'<table cellspacing="0" cellpadding="0" width="100%" style="margin:6px 0;"><tr>'
                   f'<td width="26" align="center" valign="top" style="padding-top:8px;">{_span(mark, col, True)}</td>'
                   f'<td bgcolor="{T.PANEL}" style="padding:8px 12px;"><b>{esc(c.title)}</b>'
                   f'<p style="margin:3px 0; color:{T.SUB}; line-height:145%;">{esc(c.detail)}</p></td></tr></table>')
    out.append(_note(L("这只是一次检查，本程序不会下单。真正的决定和操作在你的券商那里完成。", "This is only a check; the program does not place orders. The actual decision and order happen at your broker."), T.AMBER))
    return "".join(out)


def sources_html(snap: Snapshot | None) -> str:
    if snap is None:
        return _note(L("还没有同步过。", "Not synced yet."))
    col = {"ok": T.GREEN, "off": T.AMBER, "error": T.RED}
    rows = []
    for name, (state, msg) in snap.sources.items():
        rows.append(f'<p style="margin:3px 0;">{_span("●", col.get(state, T.DIM))} {esc(msg)}</p>')
    if not any(n.startswith(("ibkr", "robinhood")) for n in snap.sources):
        rows.append(_note(L("没有启用任何券商数据源：行情是 Yahoo 的真实数据，持仓来自 watchlist.yaml 里手动填写的数量", "No broker data source is enabled: quotes are real Yahoo data, and positions come from the quantities entered by hand in watchlist.yaml")
                          + (L("——目前还是程序自带的示例数字，请改成你自己的，或连接 IBKR / 导入 Robinhood CSV。", " (currently still the sample numbers that ship with the program; change them to your own, or connect IBKR / import a Robinhood CSV).")
                             if snap.sample_holdings else L("。", "."))))
    rows.append(_note(L(f"上次刷新 {time.strftime('%H:%M:%S', time.localtime(snap.ts))}　·　成交记录 {snap.n_trades} 笔"
                        f"{'（演示数据）' if snap.demo_trades else ''}",
                        f"Last refresh {time.strftime('%H:%M:%S', time.localtime(snap.ts))}  ·  {snap.n_trades} trade records"
                        f"{' (demo data)' if snap.demo_trades else ''}")))
    return "".join(rows)


def bases_html(snap, pal: T.Palette, opened: set | None = None) -> str:
    """Base tracker: where every tracked stock is between a decline and a recovery, the tests, the depth data, the journal."""
    from .. import insight
    from ..quant import base as qb
    bases = getattr(snap, "bases", None) or {}
    f_s, w_s, n_s = qb.STUDY["solid"]
    f_w, w_w, n_w = qb.STUDY["weak"]
    f_a, _, n_a = qb.STUDY["all"]
    out = [_note(L("每只持仓、以及写了买入计划但还没持仓的股票，处在<b>左侧下跌 → 止跌观察 → 筑底中 → 右侧突破</b>的哪一步，按固定公式用<b>已收盘</b>的日线判断；每一步变化都记在下面的“记录”里并提醒。"
                   "关键位（50 / 200 日线、20 / 60 / 252 日收盘低点、支撑区、52 周高点）的破位和突破盘中就报。只是信号，不是买卖建议。",
                   "Where each holding, and each stock you wrote a buy plan for without holding it, is in <b>left-side decline → stop → basing → right-side breakout</b>, judged by fixed formulas on <b>finished</b> daily bars; each step is "
                   "logged below and raises an alert. Breaks of key levels (50 / 200-day averages, 20 / 60 / 252-day closing lows, support zones, the 52-week high) are "
                   "reported intraday. Signals only, not recommendations."), T.AMBER)]
    if not bases:
        return "".join(out) + _note(L("还没有可跟踪的股票（需要至少 130 个交易日的日线）。", "Nothing to track yet (at least 130 daily bars are needed)."))
    para = lambda t, c=T.TEXT, m=10: f'<p style="margin:2px 0 2px {m}px; color:{c};">{esc(t)}</p>'
    stage_col = {"falling": pal.down, "stopped": T.AMBER, "basing": T.AMBER, "right": pal.up, "none": T.SUB}
    grade_col = {"solid": pal.up, "weak": T.SUB}

    rows = []
    waiting = {p.symbol for p in (getattr(snap, "plans", None) or []) if not p.held and p.building}
    for sym, b in bases.items():
        st = (getattr(snap, "stock_levels", None) or {}).get(sym)
        ev = ""
        why = (f' <span style="color:{T.DIM}; font-size:8.5pt;">{L("未持仓 · 有买入计划", "not held · buy plan")}</span>') if sym in waiting else ""
        if st is not None and st.broken:
            ev = _span(L("跌破 ", "below ") + esc(L("、", ", ").join(x.name for x in st.broken[:2])), pal.down)
        elif st is not None and st.reclaimed:
            ev = _span(L("站上 ", "above ") + esc(L("、", ", ").join(x.name for x in st.reclaimed[:2])), pal.up)
        graded = b.stage in ("basing", "right")
        neck = f"{insight.num(b.neck)}{_br(insight.gap(b.neck, b.close))}" if b.neck == b.neck and b.stage != "none" else "—"
        rows.append(f"<tr><td {_TD}><b>{esc(sym)}</b>{why}</td><td {_TD}>{_span(esc(b.label), stage_col[b.stage], True)}</td>"
                    f"<td {_TD} align='right'>{insight.num(b.close)}</td>"
                    f"<td {_TD} align='right'>{insight.num(b.low)}{_br(f'{b.low_date:%m-%d}' + L('，', ', ') + insight.gap(b.low, b.close))}</td>"
                    f"<td {_TD} align='right'>-{max(b.drop_pct, 0.0):.0f}%</td><td {_TD} align='right'>{neck}</td>"
                    f"<td {_TD}>{(_span(f'{b.core}/4 ' + esc(b.grade_text), grade_col[b.grade], True)) if graded else _span('—', T.DIM)}</td><td {_TD}>{ev}</td></tr>")
    head = "".join(f"<th {_TH}>{x}</th>" for x in (L("股票", "Stock"), L("阶段", "Stage"), L("收盘", "Close"), L("这一轮低点", "Low of the decline"),
                                                    L("自高点", "From peak"), L("颈线", "Neckline"), L("真假检验", "True-or-false"), L("今天的关键位", "Key levels today")))
    out.append(_h(L("现在的阶段", "Stage now"), L("按最近一个已收盘的交易日", "as of the last finished session")))
    out.append(f'<table cellspacing="0" width="100%"><tr>{head}</tr>{"".join(rows)}</table>')

    full = list(getattr(snap, "base_log", None) or [])[::-1][:40]
    all_log = opened is None or "bases:log" in opened
    log = full if all_log else full[:12]
    out.append(_h(L("记录", "Journal"), L("阶段变化与关键位的破位 / 突破，新的在前", "stage changes and breaks of key levels, newest first")))
    side = {"left": (L("左侧", "left"), pal.down), "right": (L("右侧", "right"), pal.up), "base": (L("筑底", "base"), T.AMBER)}
    if not log:
        out.append(_note(L("还没有记录。程序从现在开始跟踪，之后每一步变化都会记在这里。", "Nothing logged yet. Tracking starts now; every later step is logged here.")))
    for j in log:
        tag, col = side.get(j.get("side"), side["base"])
        px = j.get("price")
        price_text = f"　{insight.num(px)}" if px is not None else ""
        out.append(f'<p style="margin:2px 0 2px 10px;"><span style="color:{T.SUB};">{esc(str(j.get("date")))}</span>　{_span(esc(tag), col, True)}　{esc(str(j.get("title")))}'
                   f'<span style="color:{T.SUB};">{esc(price_text)}</span></p>')
    if opened is not None and len(full) > 12:
        out.append(f'<p style="margin:4px 0 2px 10px; font-size:9pt;">'
                   + _go("toggle:bases:log", L("只看最近 12 条", "latest 12 only") if all_log else L(f"显示全部 {len(full)} 条", f"show all {len(full)}")) + "</p>")

    out.append(_h(L("逐只明细", "Each stock"), L("阶段、真假检验、隔夜跳空、深度数据", "stage, tests, overnight gap, depth data")
                  + (L("；点一只展开", "; click one to open") if opened is not None else "")))
    depth = getattr(snap, "stock_depth", None) or {}
    gaps = getattr(snap, "stock_gaps", None) or {}
    for sym, b in bases.items():
        body = []
        for x in insight.base_lines(b):
            body.append(para(insight.tidy(x)))
        if b.stage in ("stopped", "basing", "right"):
            for x in insight.base_tests(b):
                x = insight.tidy(x)
                col = pal.up if x.lstrip().startswith("✓") else T.SUB if x.lstrip().startswith(("✗", "—")) else T.TEXT
                body.append(para(x, col, 10 if x.startswith("·") else 24))
        elif b.stage == "falling":
            body.append(para(L("· 还在创新低，真假检验要等低点守住 5 个交易日以后才有意义。", "· Still making new lows; the tests only mean something once the low has held five sessions."), T.SUB))
        for x in (gaps.get(sym) or [])[:-1]:              # the last line (how to read a gap) is said once, below
            body.append(para(insight.tidy(x).replace("· ", L("· 隔夜跳空：", "· Overnight gap: "), 1) if x is gaps[sym][0] else insight.tidy(x), T.SUB, 10))
        for x in depth.get(sym) or []:
            body.append(para(x, T.SUB, 10 if x.startswith("·") else 24))
        head = f'<b>{esc(sym)}　{_span(esc(b.label), stage_col[b.stage], True)}</b>'
        if opened is not None and b.stage in ("basing", "right"):
            head += f'　{_span(f"{b.core}/4 " + esc(b.grade_text), grade_col[b.grade])}'
            if b.failing:
                head += f'<span style="color:{T.SUB};">{L("　不成立：", "  not met: ")}{esc(L("、", ", ").join(b.failing))}</span>'
        out.append(_fold(f"base:{sym}", head, "".join(body), opened, margin="12px 0 2px 0" if opened is None else "6px 0 2px 0"))

    how = []
    for x in (
        L("隔夜跳空 = 开盘价 ÷ 前一交易日收盘价 − 1，包含盘后、夜盘、盘前的全部变动，和这只股票自己近 5 年的跳空比大小。它说明隔夜这一段有多不寻常，不说明当天往哪边走："
          "104 只美股 2015–2026 年的统计里，不论跳空大小，当天反向走的都在 51%–53%，接近抛硬币。",
          "Overnight gap = open ÷ previous close − 1: everything from after-hours, the night session and pre-market, ranked against this stock's own gaps of the last five years. "
          "It says how unusual the overnight move is, not which way the session goes: on 104 US stocks, 2015–2026, the session moved against the gap in 51–53 % of the cases whatever its size."),
        L("低点 = 最近 60 个交易日的最低价；高点 = 低点之前 120 个交易日的最高价。跌幅 ≥15% 且 ≥4 个 ATR 才算一轮需要筑底的下跌。",
          "Low = the lowest low of the last 60 sessions; peak = the highest high of the 120 sessions before it. Only a fall of ≥15 % and ≥4 ATR counts as a decline that needs a base."),
        L("左侧·仍在下跌：最近 5 个交易日内创过新低。止跌观察：低点守住 5 天以上，但还没有“反弹 ≥1.5 ATR 再回踩 ≥1 ATR”。筑底中：有了反弹高点（颈线）和回踩低点。右侧突破：收盘站上颈线。",
          "Left side, still falling: a new low within the last 5 sessions. Stop under watch: the low has held 5+ sessions without a rally of ≥1.5 ATR and a pull-back of ≥1 ATR. "
          "Basing: there is a rally high (the neckline) and a retest low. Right side: a close above the neckline."),
        L("作废：收盘跌破这一轮低点 = 筑底失败（假筑底），重新计数；突破后收盘跌破回踩低点 = 突破失效，要重新收盘站上颈线才算再次突破。",
          "Void: a close under the low = the base has failed (a false base) and the count restarts; after a breakout, a close under the retest low = the breakout is lost until a new close above the neckline."),
        L(f"真假检验的依据：对 104 只美股 2015–2026 年的 {n_a} 次筑底突破逐一统计，平均 {f_a * 100:.0f}% 在 42 个交易日内又跌破低点。计入评级的 4 项里成立 3 项以上（较可靠，{n_s} 次）失败 {f_s * 100:.0f}%，"
          f"只成立 0–2 项（证据不足，{n_w} 次）失败 {f_w * 100:.0f}%、守住 {(1 - f_w) * 100:.0f}%，12 年里每一年都是前者更低。评级低不等于假突破：后来大涨（63 个交易日涨 20% 以上）的突破里有 {qb.WEAK_AMONG_WINNERS * 100:.0f}% 当时是“证据不足”。放量突破、缩量回踩、RSI 底背离、涨跌日量比、站上下降趋势线（包括放量站上），在同一份统计里扣除离低点远近后失败率几乎没有差别，所以只列出来供参考。",
          f"Basis of the tests: every one of {n_a} breakouts from a base on 104 US stocks, 2015–2026, was counted; {f_a * 100:.0f}% fell under the low again within 42 sessions. With 3 or 4 of the four "
          f"counting tests (solid, n = {n_s}) {f_s * 100:.0f}% failed; with 0 to 2 (weak, n = {n_w}) {f_w * 100:.0f}% failed and {(1 - f_w) * 100:.0f}% held, and solid was lower in each of the twelve years. A weak grade is not a false breakout: {qb.WEAK_AMONG_WINNERS * 100:.0f}% of the breakouts that later rose 20% or more in 63 sessions were graded weak. Breakout volume, a light-volume "
          "retest, RSI divergence, the up / down volume ratio and a close above the downtrend line (on volume or not) made almost no difference in the same count, "
          "taken at the same distance from the low, so they are listed for reference only."),
        L("局限：样本是今天的大公司（已经退市的不在内），门槛也是在这份样本上定的；评级只说明“低点再被跌破”的比例，不预测能涨多少。较可靠的筑底仍有五分之一失败。",
          "Limits: the sample is today's large companies (delisted ones are missing) and the thresholds were set on it; the grade speaks only to how often the low was broken again, not to how far "
          "the price rises. One solid base in five still failed."),
        L("完整公式在 src/stockdesk/quant/base.py 顶部，统计可用 scripts/study_base.py 重跑。", "The full formulas are at the top of src/stockdesk/quant/base.py; scripts/study_base.py reruns the count.")):
        how.append(para(x, T.SUB))
    out.append(_fold("bases:how", f'<span style="font-size:11.5pt; font-weight:bold;">{L("怎么判断的", "How it is judged")}</span>', "".join(how), opened,
                     margin="16px 0 6px 0"))
    return "".join(out)
