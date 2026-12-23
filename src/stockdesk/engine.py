"""Orchestration: sync (read-only) -> cache -> analyse -> one immutable Snapshot for the UI."""
from __future__ import annotations

import logging
import math
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable

import pandas as pd

from . import brief, briefing, congress, credentials, depth, flow, funds, insight, liquidity, notify, paths, plans, playbook, pmstock, treasury
from .adapters import congress as congress_src
from .adapters.base import AdapterError, AdapterUnavailable, BrokerAdapter, OnHold, RateLimited, Rejected
from .adapters.ibkr_cp import IbkrClientPortalAdapter
from .adapters.ibkr_flex import BAD_TOKEN, LOCKED, IbkrFlexAdapter
from .adapters.ibkr_tws import IbkrTwsAdapter
from .adapters.polymarket import PolymarketAdapter, for_watchlist
from .adapters.robinhood_csv import RobinhoodCsvAdapter
from .adapters.robinhood_unofficial import RobinhoodUnofficialAdapter
from .adapters.semianalysis import SemiAnalysisAdapter
from .adapters.yahoo import YahooAdapter
from .behavior import detectors
from .behavior.demo import make_demo_trades
from .config import Config
from .i18n import L
from .models import Alert, BrokerData, MarketOdds, NewsItem, Position, Trade
from .quant import base as qbase
from .quant import gaps as qgaps
from .quant import keylevels, optimizer, scenario, stopfall
from .quant import range_trading as rt
from .quant.analysis import Analysis, analyze
from .quant.bottom import LABELS as bottom_labels
from .quant.indicators import atr
from .quant.bottom import BottomState, bottom_state
from .quant.reference import RefState, compare
from .quant.risk import Concentration, concentration
from .store import Store
from .watchlist import Watchlist

log = logging.getLogger(__name__)


@dataclass
class TickerView:
    symbol: str
    price: float = float("nan")
    prev_close: float = float("nan")
    day_chg: float = 0.0
    day_pct: float = 0.0
    qty: float = 0.0
    avg_cost: float = 0.0
    value: float = 0.0
    upl: float = 0.0
    upl_pct: float = 0.0
    day_pnl: float = 0.0
    weight: float = 0.0
    spark: list[float] = field(default_factory=list)
    target: float | None = None
    stop: float | None = None
    levels_src: str = ""          # "user" | "auto" | ""
    progress: float | None = None  # 0 = at stop, 1 = at target
    low52: float = float("nan")
    high52: float = float("nan")
    source: str = ""
    currency: str = "USD"
    fx: float = 1.0               # local currency -> USD; value / upl / day_pnl are in USD
    note: str = ""
    auto: bool = False
    analysis: Analysis | None = None
    bars: pd.DataFrame | None = None
    news: list[NewsItem] = field(default_factory=list)
    odds: list[MarketOdds] = field(default_factory=list)
    plan: dict = field(default_factory=dict)


@dataclass
class Snapshot:
    fast: dict = field(default_factory=dict)       # today's fast checks near key levels: {"checks", "fetches", "limited"}
    ts: float = 0.0
    tickers: list[TickerView] = field(default_factory=list)
    total_value: float = 0.0
    total_cost: float = 0.0
    total_upl: float = 0.0
    day_pnl: float = 0.0
    day_pct: float = 0.0
    cash: float | None = None
    equity: float = 0.0
    equity_known: bool = False     # False = equity is just the sum of positions (cash unknown)
    mode: str = L("演示", "Demo")
    sources: dict[str, tuple[str, str]] = field(default_factory=dict)   # name -> (state, message)
    conc: Concentration | None = None
    opt: optimizer.OptResult | None = None
    alerts: list[Alert] = field(default_factory=list)
    new_alerts: list[Alert] = field(default_factory=list)
    news: list[NewsItem] = field(default_factory=list)
    odds: list[MarketOdds] = field(default_factory=list)
    market_ok: bool = True
    market_msg: str = ""
    demo_trades: bool = False
    sample_holdings: bool = False  # manual holdings are still the demo numbers from watchlist.sample.yaml
    n_trades: int = 0
    trades: list[Trade] = field(default_factory=list)
    briefing: briefing.Briefing | None = None
    refs: dict[str, RefState] = field(default_factory=dict)       # listing -> home-market comparison
    plans: list[plans.PlanStatus] = field(default_factory=list)   # the user's own written plans
    bottoms: dict[str, BottomState] = field(default_factory=dict)  # symbol -> bottoming check
    flow: flow.FlowReport | None = None                           # unusual-activity scan
    indices: dict[str, keylevels.IndexState] = field(default_factory=dict)   # market indices and their key levels
    vix: dict | None = None                                       # {price, chg, pct}
    congress: congress.CongressReport | None = None               # trades disclosed by members of Congress
    playbook: playbook.Playbook | None = None                     # drawdown rungs, their record, the user's own actions
    rates: dict | None = None                                     # Treasury yields and recent auctions
    depth: dict | None = None                                     # S&P depth from free data (activity, spread, option walls)
    funds: dict | None = None                                     # hedge-fund positioning and filings (CFTC / FINRA / SEC)
    pm: dict | None = None                                        # Polymarket markets on the watched stocks and large bets (pmstock.py)
    bases: dict[str, qbase.Base] = field(default_factory=dict)    # symbol -> stage of its base (quant/base.py)
    stock_levels: dict[str, keylevels.IndexState] = field(default_factory=dict)   # symbol -> key levels and today's breaks
    base_log: list[dict] = field(default_factory=list)            # journal of stage changes and breaks, newest last
    stock_depth: dict[str, list[str]] = field(default_factory=dict)   # symbol -> depth-data lines
    stock_gaps: dict[str, list[str]] = field(default_factory=dict)    # symbol -> the overnight gap of the latest session

    def get(self, symbol: str) -> TickerView | None:
        return next((t for t in self.tickers if t.symbol == symbol), None)


def qbase_side(event: str) -> str:
    """Which side of the base an event belongs to, for the journal."""
    return "right" if event in ("breakout",) else "left" if event in ("failed", "resumed", "decline", "lost") else "base"


def snap_symbols(snap) -> set[str]:
    return {v.symbol for v in getattr(snap, "tickers", None) or []}


class Engine:
    def __init__(self, cfg: Config | None = None, store: Store | None = None,
                 watchlist: Watchlist | None = None, market=None,
                 code_prompt: Callable[[str], str] | None = None):
        paths.ensure_dirs()
        self.cfg = cfg or Config.load()
        self.store = store or Store(paths.DB_PATH)
        self.watchlist = watchlist or Watchlist()
        self.market = market or YahooAdapter()
        self.code_prompt = code_prompt
        self._daily: dict[str, pd.DataFrame] = {}
        self._intraday: dict[str, pd.DataFrame] = {}
        self._hist_at = 0.0
        self._broker_at = 0.0
        self._broker: dict[str, BrokerData] = {}
        self._status: dict[str, tuple[str, str]] = {}
        self._rh_unofficial: RobinhoodUnofficialAdapter | None = None
        self._backoff_until = 0.0
        self._market_msg = ""
        self._news: list[NewsItem] = self.store.load_news()
        self._odds: list[MarketOdds] = [MarketOdds(**d) for d in self.store.get_meta("polymarket:odds", []) or []]
        self._flow = flow.FlowReport.from_dict(self.store.get_meta("flow:report", None))
        self._flow_parts: dict[str, tuple[list, list]] = {}
        self._long: dict[str, pd.DataFrame] = {}          # decades of daily bars for the indices
        self._opt_spot: dict[str, float] = {}             # stock price that came with the option chain
        self._long_try = 0.0
        self._idx_bars: dict[str, pd.DataFrame] = {}
        self._idx_past: dict[tuple, keylevels.IndexState | None] = {}
        self._building: Snapshot | None = None
        self._cg: congress.CongressReport | None = None
        self._sf_cache: dict[tuple, tuple] = {}            # (symbol, last bar, bars, last close) -> (pattern, its record)
        self._studies: dict[str, tuple] = {}              # symbol -> (key, drawdown study of the index)
        self._rates: dict | None = self.store.get_meta("rates:report", None)
        self._depth: dict | None = self.store.get_meta("depth:spx", None)
        self._funds: dict | None = self.store.get_meta("funds:report", None)
        self._pm: dict | None = self.store.get_meta("pmstock:report", None)
        self._stock_opts: dict = self.store.get_meta("depth:stocks", {}) or {}     # symbol -> option summary
        self._intr_long: dict[str, pd.DataFrame] = {}     # 60 days of 15-minute bars for the tracked stocks
        self._intr_long_at = 0.0
        self._base_cache: dict[tuple, object] = {}
        self._book: dict = {}                             # the user's playbook file
        self._books: dict[str, playbook.IndexBook] = {}
        self._cg_bars: dict[str, pd.DataFrame] = {}       # price history of the stocks members traded
        self._cg_missing: set[str] = set()                # tickers already looked up in the local cache
        self._senate_send = None                          # tests replace the Senate site with a function
        self.snapshot = Snapshot()

    # ------------------------------------------------------------------ brokers
    def _adapters(self) -> list[BrokerAdapter]:
        c, out = self.cfg, []
        if c.get("sources.ibkr_tws.enabled"):
            out.append(IbkrTwsAdapter(c.get("sources.ibkr_tws.host", "127.0.0.1"), c.get("sources.ibkr_tws.port", 7497),
                                      c.get("sources.ibkr_tws.client_id", 47), c.get("sources.ibkr_tws.timeout", 4)))
        if c.get("sources.ibkr_cp.enabled"):
            out.append(IbkrClientPortalAdapter(c.get("sources.ibkr_cp.base_url", "https://localhost:5000/v1/api")))
        if c.get("sources.ibkr_flex.enabled"):
            out.append(IbkrFlexAdapter(credentials.get_secret(credentials.KEY_FLEX_TOKEN),
                                       c.get("sources.ibkr_flex.query_id", "")))
        if c.get("sources.robinhood_unofficial.enabled"):
            user = c.get("sources.robinhood_unofficial.username", "")
            if self._rh_unofficial is None or self._rh_unofficial.username != user:
                self._rh_unofficial = RobinhoodUnofficialAdapter(
                    user, lambda: credentials.get_secret(credentials.KEY_RH_PASSWORD), self.code_prompt,
                    bool(c.get("sources.robinhood_unofficial.store_session", False)))
            out.append(self._rh_unofficial)
        if c.get("sources.robinhood_csv.enabled") and RobinhoodCsvAdapter(paths.RH_IMPORT_DIR).files():
            out.append(RobinhoodCsvAdapter(paths.RH_IMPORT_DIR))
        return out

    def _min_interval(self, name: str) -> float:
        if name == "ibkr_flex":   # Flex is rate limited by IBKR; do not hammer it
            return float(self.cfg.get("sources.ibkr_flex.min_interval_minutes", 30)) * 60
        return 0.0

    def _flex_hold(self, a: BrokerAdapter, force: bool) -> None:
        """Do not ask IBKR again with a token it has refused.

        Five refusals lock the service for about two hours, on every machine and for a new token too, and one more
        try with the old token locks it again. So an expired token is not used until it has been replaced, and a
        locked service is asked every 20 minutes (or when the user refreshes by hand).
        """
        h = self.store.get_meta("flex:hold", None)
        if not isinstance(a, IbkrFlexAdapter) or not h or h["token"] != a.token_mark():
            return
        if h["code"] in BAD_TOKEN:
            raise OnHold(L("Flex 令牌已过期或无效，换上新令牌之前不再请求", "The Flex token has expired or is invalid; not asking again until it is replaced"))
        if not force and time.time() < h["until"]:
            raise OnHold(L("IBKR 因失败次数过多暂时锁定了 Flex（约 2 小时），稍后自动重试", "IBKR has locked Flex after too many failed attempts (about 2 hours); will retry automatically"))

    def sync_brokers(self, force: bool = False) -> None:
        adapters = self._adapters()
        active = {a.name for a in adapters}
        for name in list(self._status):
            if name not in active and name not in ("yahoo", "semianalysis", "polymarket", "email", "flow", "congress", "remote", "rates", "funds"):
                self._status.pop(name, None)
                self._broker.pop(name, None)
        if not force and time.time() - self._broker_at < float(self.cfg.get("sources.broker_refresh_seconds", 300)):
            return
        self._broker_at = time.time()
        for a in adapters:
            age = self.store.meta_age(f"broker:{a.name}")
            if not force and a.name in self._broker and age is not None and age < self._min_interval(a.name):
                continue
            try:
                self._flex_hold(a, force)
                data = a.fetch()
                self._broker[a.name] = data
                self.store.set_meta(f"broker:{a.name}", {
                    "positions": [asdict(p) for p in data.positions], "cash": data.cash,
                    "net_liquidation": data.net_liquidation})
                notes = L("；", "; ").join(getattr(a, "notes", []) or [])
                self._status[a.name] = ("ok", L(f"{a.label}：已同步 {len(data.positions)} 个持仓"
                                                f"{'、' + str(len(data.trades)) + ' 笔成交' if data.trades else ''}"
                                                f"{'。' + notes if notes else ''}",
                                                f"{a.label}: synced {len(data.positions)} position(s)"
                                                f"{', ' + str(len(data.trades)) + ' trade(s)' if data.trades else ''}"
                                                f"{'. ' + notes if notes else ''}"))
            except AdapterError as e:
                if isinstance(a, IbkrFlexAdapter) and isinstance(e, Rejected) and e.code in (*BAD_TOKEN, LOCKED):
                    self.store.set_meta("flex:hold", {"token": a.token_mark(), "code": e.code, "until": time.time() + 1200})
                cached = self.store.get_meta(f"broker:{a.name}")
                state = "off" if isinstance(e, AdapterUnavailable) else "error"
                msg = L(f"{a.label}：{e}", f"{a.label}: {e}")
                if cached and a.name not in self._broker:
                    self._broker[a.name] = BrokerData(
                        positions=[Position(**p) for p in cached.get("positions", [])],
                        cash=cached.get("cash"), net_liquidation=cached.get("net_liquidation"))
                if a.name in self._broker:
                    msg += L("（显示的是上次同步的持仓）", " (showing the positions from the last sync)")
                self._status[a.name] = (state, msg)
                if not isinstance(e, OnHold):
                    log.warning("broker %s unavailable: %s", a.name, e)
            except Exception as e:  # never let a broker problem kill the refresh loop
                self._status[a.name] = ("error", L(f"{a.label}：内部错误 {type(e).__name__}", f"{a.label}: internal error {type(e).__name__}"))
                log.exception("broker %s failed", a.name)

        # persist executions: one trade source per broker to avoid double counting
        ibkr_src = next((n for n in ("ibkr_flex", "ibkr_tws", "ibkr_cp") if self._broker.get(n) and self._broker[n].trades), None)
        rh_src = next((n for n in ("robinhood_unofficial", "robinhood_csv") if self._broker.get(n) and self._broker[n].trades), None)
        real: list[Trade] = []
        for src in (ibkr_src, rh_src):
            if src:
                real.extend(self._broker[src].trades)
        if rh_src == "robinhood_csv":      # rebuilt from files each time: drop rows the files no longer contain
            self.store.prune_trades("rhcsv:", [t.id for t in self._broker[rh_src].trades])
        if real:
            self.store.delete_demo_trades()
            self.store.upsert_trades(real)

    def _broker_positions(self) -> list[Position]:
        """One position source per broker (TWS > Client Portal > Flex; unofficial RH > CSV)."""
        out: list[Position] = []
        for group in (("ibkr_tws", "ibkr_cp", "ibkr_flex"), ("robinhood_unofficial", "robinhood_csv")):
            src = next((n for n in group if n in self._broker), None)
            if src:
                out.extend(self._broker[src].positions)
        return out

    # ------------------------------------------------------------------ currencies / foreign listings
    @staticmethod
    def _fx_symbol(currency: str) -> str:
        return f"{currency}USD=X"

    def _currencies(self, positions: dict[str, Position]) -> dict[str, str]:
        """symbol -> quote currency: config (market.currencies) first, then what the broker reported."""
        out = {s: (p.currency or "USD").upper() for s, p in positions.items()}
        out.update({s: str(c).upper() for s, c in (self.cfg.get("market.currencies", {}) or {}).items()})
        return out

    def _references(self) -> dict[str, dict]:
        """listing -> {symbol, currency, ratio, name} from market.reference (only for watched symbols)."""
        out = {}
        known = set(self.watchlist.symbols())
        for sym, r in (self.cfg.get("market.reference", {}) or {}).items():
            if sym in known and isinstance(r, dict) and r.get("symbol"):
                out[sym] = {"symbol": str(r["symbol"]), "currency": str(r.get("currency", "USD")).upper(),
                            "ratio": float(r.get("ratio", 1.0) or 1.0), "name": str(r.get("name", r["symbol"]))}
        return out

    def _fx_series(self, currency: str) -> pd.Series | None:
        df = self._daily.get(self._fx_symbol(currency)) if currency != "USD" else None
        return df["close"] if df is not None and len(df) else None

    def _fx_rate(self, currency: str) -> float | None:
        if currency == "USD":
            return 1.0
        df = self._daily.get(self._fx_symbol(currency))
        return float(df["close"].iloc[-1]) if df is not None and len(df) else None

    def _fetch(self, kind: str, symbols: list[str], *args) -> dict[str, pd.DataFrame]:
        """Call the market adapter with the data source's own symbols (market.symbol_map)."""
        smap = self.cfg.get("market.symbol_map", {}) or {}
        back = {smap.get(s, s): s for s in symbols}
        got = getattr(self.market, kind)(list(back), *args)
        return {back[k]: df for k, df in got.items() if k in back}

    # ------------------------------------------------------------------ market data
    def _load_market(self, symbols: list[str], force: bool = False) -> None:
        now = time.time()
        ttl = float(self.cfg.get("app.history_ttl_minutes", 30)) * 60
        self._warm(symbols)
        if now < self._backoff_until and not force:
            self._market_msg = L("行情源限流中，暂用本地缓存", "Quote source is rate-limiting; using the local cache for now")
            return
        need_hist = force or now - self._hist_at > ttl or any(s not in self._daily for s in symbols)
        hist_age = self.store.meta_age("yahoo:history_at")
        if need_hist and not force and self._hist_at == 0 and hist_age is not None and hist_age < ttl \
                and all(s in self._daily for s in symbols):
            need_hist, self._hist_at = False, now - hist_age
        try:
            if need_hist:
                hist = self._fetch("history", symbols, self.cfg.get("app.history_period", "5y"))
                for s, df in hist.items():
                    self._daily[s] = df
                    self.store.save_bars(s, "1d", df)
                if hist:
                    self._hist_at = now
                    self.store.set_meta("yahoo:history_at", now)
            intr = self._fetch("intraday", symbols)
            for s, df in intr.items():
                self._intraday[s] = df
                self.store.save_bars(s, "15m", df)
                if s in self._daily:               # today's daily bar follows the latest intraday bars, every cycle
                    try:
                        self._daily[s] = self.merge_today(s, self._daily[s], df)
                    except Exception:
                        log.exception("merging today's bar failed for %s", s)
            if not intr:
                raise AdapterUnavailable(L("行情源没有返回数据", "The quote source returned no data"))
            self._market_msg = ""
            self._status["yahoo"] = ("ok", L("Yahoo 行情：正常", "Yahoo quotes: OK"))
        except RateLimited as e:
            self._backoff_until = now + 600
            self._fast_limited(now)
            self._market_msg = L(f"{e}，10 分钟后重试，暂用本地缓存", f"{e}; retrying in 10 minutes, using the local cache for now")
            self._status["yahoo"] = ("error", self._market_msg)
        except AdapterError as e:
            self._market_msg = L(f"{e}，暂用本地缓存", f"{e}; using the local cache for now")
            self._status["yahoo"] = ("off", self._market_msg)
            log.warning("market data: %s", e)

    def _warm(self, symbols: list[str]) -> None:
        """Bars from the local cache for symbols not in memory yet; today's daily bar follows the cached intraday bars."""
        for s in [s for s in symbols if s not in self._daily]:
            df = self.store.load_bars(s, "1d")
            if not df.empty:
                self._daily[s] = df
            intr = self.store.load_bars(s, "15m")
            if not intr.empty:
                self._intraday[s] = intr
                if s in self._daily:
                    try:
                        self._daily[s] = self.merge_today(s, self._daily[s], intr)
                    except Exception:
                        log.exception("merging today's bar failed for %s", s)

    @staticmethod
    def exchange_tz(sym: str) -> str:
        for suffix, tz in ((".KS", "Asia/Seoul"), (".KQ", "Asia/Seoul"), (".T", "Asia/Tokyo"), (".HK", "Asia/Hong_Kong"),
                           (".SS", "Asia/Shanghai"), (".SZ", "Asia/Shanghai"), (".TW", "Asia/Taipei"), (".L", "Europe/London"),
                           (".F", "Europe/Berlin"), (".DE", "Europe/Berlin"), (".PA", "Europe/Paris"), (".AS", "Europe/Amsterdam")):
            if sym.upper().endswith(suffix):
                return tz
        return "America/New_York"

    @classmethod
    def merge_today(cls, sym: str, daily: pd.DataFrame, intr: pd.DataFrame) -> pd.DataFrame:
        """``daily`` with its last session rebuilt from the intraday bars of that day (price, high, low and the volume
        traded so far), so checks that read daily bars see the latest quote instead of a copy up to half an hour old."""
        if intr is None or not len(intr) or daily is None or not len(daily):
            return daily
        idx = intr.index.tz_localize("UTC").tz_convert(cls.exchange_tz(sym))
        day = idx[-1].date()
        today = intr[idx.date == day]
        if not len(today):
            return daily
        stamp = pd.Timestamp(day)
        row = {"open": float(today["open"].iloc[0]), "high": float(today["high"].max()), "low": float(today["low"].min()),
               "close": float(today["close"].iloc[-1]), "volume": float(today["volume"].sum())}
        if stamp > daily.index[-1]:
            return pd.concat([daily, pd.DataFrame([row], index=[stamp])])
        if stamp == daily.index[-1]:
            out = daily.copy()
            out.loc[stamp, ["high", "low", "close", "volume"]] = [
                max(row["high"], float(out["high"].iloc[-1])), min(row["low"], float(out["low"].iloc[-1])), row["close"],
                max(row["volume"], float(out["volume"].iloc[-1]))]
            return out
        return daily

    @staticmethod
    def _session_stats(intr: pd.DataFrame | None, daily: pd.DataFrame | None):
        """(last price, previous close, sparkline points) from intraday bars, falling back to daily."""
        price = prev = float("nan")
        spark: list[float] = []
        if intr is not None and len(intr):
            idx = intr.index.tz_localize("UTC").tz_convert("America/New_York")
            days = pd.Series(idx.date, index=intr.index)
            last_day = days.iloc[-1]
            today = intr[days == last_day]
            before = intr[days < last_day]
            price = float(today["close"].iloc[-1])
            spark = [float(x) for x in today["close"]]
            if len(before):
                prev = float(before["close"].iloc[-1])
                if len(spark) < 6:
                    spark = [float(x) for x in before["close"].iloc[-20:]] + spark
            if daily is not None and len(daily) >= 2:
                d_last = daily.index[-1].date()
                dprev = float(daily["close"].iloc[-2] if d_last >= last_day else daily["close"].iloc[-1])
                if math.isnan(prev):
                    prev = dprev
        elif daily is not None and len(daily) >= 2:
            price, prev = float(daily["close"].iloc[-1]), float(daily["close"].iloc[-2])
            spark = [float(x) for x in daily["close"].iloc[-30:]]
        return price, prev, spark

    # ------------------------------------------------------------------ research
    def aliases(self) -> dict[str, list[str]]:
        table = self.cfg.get("aliases", {}) or {}
        return {s: list(table.get(s, [])) for s in self.watchlist.symbols()}

    def research_due(self) -> bool:
        sa = self.cfg.get("research.semianalysis.enabled") and (
            (self.store.meta_age("semianalysis:at") or 1e12) > float(self.cfg.get("research.semianalysis.min_interval_minutes", 60)) * 60)
        pm = self.cfg.get("research.polymarket.enabled") and (
            (self.store.meta_age("polymarket:at") or 1e12) > float(self.cfg.get("research.polymarket.min_interval_minutes", 15)) * 60)
        key = ",".join(sorted(self.watchlist.symbols()))
        changed = self.store.get_meta("research:symbols") != key
        return bool(sa or pm or changed)

    def refresh_research(self, force: bool = False) -> None:
        c = self.cfg
        watch = self.aliases()
        key = ",".join(sorted(watch))
        changed = self.store.get_meta("research:symbols") != key
        if c.get("research.semianalysis.enabled"):
            age = self.store.meta_age("semianalysis:at")
            if force or changed or age is None or age > float(c.get("research.semianalysis.min_interval_minutes", 60)) * 60:
                validators = {} if (changed or force) else (self.store.get_meta("semianalysis:validators", {}) or {})
                ad = SemiAnalysisAdapter(c.get("research.semianalysis.feeds", []), watch,
                                         max_items=int(c.get("research.semianalysis.max_items", 40)),
                                         validators=validators)
                try:
                    items = ad.fetch()
                    if items:
                        self.store.upsert_news(items)
                    self.store.set_meta("semianalysis:validators", ad.validators)
                    self._news = self.store.load_news()
                    self._status["semianalysis"] = ("ok", L(f"SemiAnalysis RSS：正常（缓存 {len(self._news)} 篇）", f"SemiAnalysis RSS: OK ({len(self._news)} articles cached)"))
                except AdapterError as e:
                    self._status["semianalysis"] = ("off", L(f"SemiAnalysis RSS：{e}（显示缓存内容）", f"SemiAnalysis RSS: {e} (showing cached content)"))
                except Exception as e:
                    self._status["semianalysis"] = ("error", L(f"SemiAnalysis RSS：内部错误 {type(e).__name__}", f"SemiAnalysis RSS: internal error {type(e).__name__}"))
                    log.exception("semianalysis failed")
                self.store.set_meta("semianalysis:at", time.time())
        if c.get("research.polymarket.enabled"):
            age = self.store.meta_age("polymarket:at")
            if force or changed or age is None or age > float(c.get("research.polymarket.min_interval_minutes", 15)) * 60:
                ad = PolymarketAdapter(c.get("research.polymarket.keywords", []), c.get("research.polymarket.slugs", []),
                                       per_keyword=int(c.get("research.polymarket.per_keyword", 3)),
                                       min_volume=float(c.get("research.polymarket.min_volume", 10000)),
                                       auto_ticker_search=bool(c.get("research.polymarket.auto_ticker_search", True)),
                                       exclude=c.get("research.polymarket.exclude", []) or [],
                                       macro=bool(c.get("research.polymarket.show_macro", True)))
                try:
                    self._odds = ad.fetch(watch)
                    self.store.set_meta("polymarket:odds", [asdict(o) for o in self._odds])
                    extra = L(f"，{len(ad.errors)} 个关键词失败", f", {len(ad.errors)} keyword(s) failed") if ad.errors else ""
                    self._status["polymarket"] = ("ok", L(f"Polymarket：正常（{len(self._odds)} 个市场{extra}）", f"Polymarket: OK ({len(self._odds)} markets{extra})"))
                except AdapterError as e:
                    self._status["polymarket"] = ("off", L(f"Polymarket：{e}（显示缓存内容）", f"Polymarket: {e} (showing cached content)"))
                except Exception as e:
                    self._status["polymarket"] = ("error", L(f"Polymarket：内部错误 {type(e).__name__}", f"Polymarket: internal error {type(e).__name__}"))
                    log.exception("polymarket failed")
                self.store.set_meta("polymarket:at", time.time())
        self.store.set_meta("research:symbols", key)

    # ------------------------------------------------------------------ unusual-activity scan
    def flow_due(self) -> bool:
        if not self.cfg.get("flow.enabled", True):
            return False
        age = self.store.meta_age("flow:at")
        return age is None or age > float(self.cfg.get("flow.scan_minutes", 10)) * 60

    def _option_chains(self, symbols: list[str], expiries: int) -> dict:
        import yfinance as yf
        out = {}
        for sym in symbols:
            try:
                tk = yf.Ticker(sym)
                chain = {}
                for exp in list(tk.options or [])[:expiries]:
                    oc = tk.option_chain(exp)
                    chain[exp] = (oc.calls, oc.puts)
                    px = (getattr(oc, "underlying", None) or {}).get("regularMarketPrice")
                    if px:
                        self._opt_spot[sym] = float(px)
                if chain:
                    out[sym] = chain
            except Exception as e:                       # no listed options, or Yahoo said no
                log.info("option chain unavailable for %s: %s", sym, type(e).__name__)
        return out

    def _scan_levels(self) -> dict:
        """Key levels for the indices in the scan: the user's own (with name and source) and the CTA trend estimates."""
        out: dict[str, list] = {}
        for sym, rows in (self._index_cfg().get("levels") or {}).items():
            for r in rows or []:
                if isinstance(r, dict) and r.get("level") is not None:
                    out.setdefault(sym, []).append((str(r.get("name") or f"{float(r['level']):,.0f}"), float(r["level"]), str(r.get("source") or "")))
                else:
                    try:
                        out.setdefault(sym, []).append((f"{float(r):,.0f}", float(r), ""))
                    except (TypeError, ValueError):
                        pass
        for sym, st in (self.snapshot.indices or {}).items():
            for lv in st.levels:
                if lv.kind == "mom":
                    out.setdefault(sym, []).append((lv.name, lv.value, ""))
        return out

    def _option_spot(self, symbols: list[str]) -> dict[str, dict]:
        """What is known about each stock behind an option chain: price, realised volatility, 52-week range."""
        out = {}
        for sym in symbols:
            d: dict = {}
            bars = self._daily.get(sym)
            if bars is not None and len(bars) >= 30:
                c = bars["close"].astype(float)
                rv = float(c.pct_change().tail(20).std()) * math.sqrt(252)
                d = {"price": float(c.iloc[-1]), "vol20": rv if rv == rv else None,
                     "high252": float(c.tail(252).max()), "low252": float(c.tail(252).min())}
                intr = self._intraday.get(sym)
                if intr is not None and len(intr):
                    d["price"] = float(intr["close"].iloc[-1])
            if self._opt_spot.get(sym):
                d["price"] = self._opt_spot[sym]
            if d.get("price"):
                out[sym] = d
        return out

    def scan_flow(self, force: bool = False) -> flow.FlowReport:
        """Large Polymarket bets, unusual option volume and futures moves (read-only, public data)."""
        s = flow.settings(self.cfg.get("flow", {}) or {})
        watch = self.aliases()
        now = time.time()
        rep = flow.FlowReport(ts=now)
        parts = self._flow_parts
        if s["polymarket"].get("enabled", True):
            try:
                trades = flow.fetch_trades(min_usd=float(s["polymarket"]["min_usd"]))
                cut = now - float(s["polymarket"]["recent_minutes"]) * 60
                slugs = list(dict.fromkeys(str(t.get("event_slug")) for t in trades
                                           if float(t.get("timestamp") or 0) >= cut and t.get("event_slug")))
                events = flow.fetch_events(slugs) if slugs else {}
                parts["polymarket"] = flow.scan_polymarket(trades, events, watch, s["polymarket"], now)
                self._status["flow"] = ("ok", L(f"异动扫描：正常（每 {int(self.cfg.get('flow.scan_minutes', 10))} 分钟，"
                                                f"本次看了 {len(trades)} 笔 Polymarket 大单）",
                                                f"Unusual-activity scan: OK (every {int(self.cfg.get('flow.scan_minutes', 10))} minutes, "
                                                f"looked at {len(trades)} large Polymarket orders this time)"))
            except AdapterError as e:
                rep.errors.append(L(f"Polymarket：{e}", f"Polymarket: {e}"))
                self._status["flow"] = ("off", L(f"异动扫描：Polymarket {e}（显示上次结果）", f"Unusual-activity scan: Polymarket {e} (showing the last result)"))
            except Exception as e:
                rep.errors.append(L(f"Polymarket：内部错误 {type(e).__name__}", f"Polymarket: internal error {type(e).__name__}"))
                log.exception("polymarket flow scan failed")
        else:
            parts.pop("polymarket", None)
        if s["futures"].get("enabled", True):
            try:
                bars = self.market.history(list(s["futures"]["symbols"]), "2y")
                parts["futures"] = flow.scan_futures(bars, s["futures"], now, self._scan_levels())
            except Exception as e:
                rep.errors.append(L(f"期货：{type(e).__name__}", f"Futures: {type(e).__name__}"))
                log.exception("futures scan failed")
        else:
            parts.pop("futures", None)
        if s["options"].get("enabled", True):
            age = self.store.meta_age("flow:options_at")
            if "options" not in parts and self._flow.ts and age is not None:      # new process: reuse the last result
                parts["options"] = (self._flow.by("options"),
                                    [n.partition("|")[2] for n in self._flow.notes if n.startswith("options|")])
            if force or "options" not in parts or age is None or age > float(s["options"]["interval_minutes"]) * 60:
                try:
                    syms = [x for x in self.watchlist.symbols() if x.isalpha()]
                    syms += [x for x in s["options"]["extra_symbols"] if x not in syms]
                    try:
                        spx = self.snapshot.indices.get("^GSPC").price if self.snapshot.indices.get("^GSPC") else None
                        d = depth.fetch(spx)
                        if d:
                            self._depth = {**d, "ts": now}
                            self.store.set_meta("depth:spx", self._depth)
                    except Exception:
                        log.exception("depth failed")
                    chains = self._option_chains(syms, int(s["options"]["expiries"]))
                    try:                               # what each stock's own options show (walls, put / call, implied volatility)
                        spots = self._option_spot(list(chains))
                        got = {sym: {**d, "ts": now} for sym, ch in chains.items()
                               if (d := depth.stock_options(ch, (spots.get(sym) or {}).get("price") or 0.0))}
                        if got:
                            self._stock_opts = {**self._stock_opts, **got}
                            self.store.set_meta("depth:stocks", self._stock_opts)
                    except Exception:
                        log.exception("stock option depth failed")
                    parts["options"] = flow.scan_options(chains, s["options"], set(self.watchlist.symbols()), now,
                                                         self._option_spot(list(chains)))
                    self.store.set_meta("flow:options_at", now)
                except Exception as e:
                    rep.errors.append(L(f"期权：{type(e).__name__}", f"Options: {type(e).__name__}"))
                    log.exception("options scan failed")
        else:
            parts.pop("options", None)
        for name in ("polymarket", "options", "futures"):
            items, notes = parts.get(name, ([], []))
            rep.items += items
            rep.notes += [f"{name}|{n}" for n in notes]
        self._flow = rep
        self.store.set_meta("flow:report", rep.to_dict())
        self.store.set_meta("flow:at", now)
        return rep

    # ------------------------------------------------------------------ Treasury yields and auctions
    def rates_due(self) -> bool:
        if not self.cfg.get("rates.enabled", True):
            return False
        age = self.store.meta_age("rates:at")
        return age is None or age > float(self.cfg.get("rates.scan_minutes", 60)) * 60

    def scan_rates(self, getter=None) -> dict | None:
        """The Treasury's daily par curve and auction results (official public data)."""
        kw = {"getter": getter} if getter is not None else {}
        try:
            y = time.localtime().tm_year
            curve = treasury.fetch_curve(y - 1, **kw) + treasury.fetch_curve(y, **kw)
            auctions = treasury.assess(treasury.parse(treasury.fetch_auctions(**kw, size=80)), curve)
            rep = {"ts": time.time(), "summary": treasury.curve_summary(curve), "auctions": [a.to_dict() for a in auctions[-12:]],
                   "ten": [[r["date"], r["10 Yr"]] for r in curve if r.get("10 Yr") is not None]}
            lc = self.cfg.get("rates.liquidity", {}) or {}
            if lc.get("enabled", True):
                try:
                    rep["liquidity"] = liquidity.summary(liquidity.fetch(**kw), lc)
                except AdapterError as e:
                    rep["liquidity"] = (self._rates or {}).get("liquidity")
                    rep["liquidity_error"] = str(e)
            self._rates = rep
            self.store.set_meta("rates:report", rep)
            self._status["rates"] = ("ok", L(f"美债数据：正常（收益率曲线到 {rep['summary']['date'] if rep['summary'] else '—'}，最近拍卖 {auctions[-1].date if auctions else '—'}）",
                                             f"Treasury data: OK (curve to {rep['summary']['date'] if rep['summary'] else '—'}, latest auction {auctions[-1].date if auctions else '—'})"))
        except AdapterError as e:
            self._status["rates"] = ("off", L(f"美债数据：{e}（显示上次结果）", f"Treasury data: {e} (showing the last result)"))
        except Exception as e:
            self._status["rates"] = ("error", L(f"美债数据：内部错误 {type(e).__name__}", f"Treasury data: internal error {type(e).__name__}"))
            log.exception("rates failed")
        self.store.set_meta("rates:at", time.time())
        return self._rates

    def _ten_cfg(self) -> dict:
        c = self.cfg.get("rates.ten_year", {}) or {}
        return {"enabled": bool(c.get("enabled", True)) and bool(self.cfg.get("rates.enabled", True)),
                "above": float(c.get("above", 5.0)), "below": float(c.get("below", 4.8))}

    def _ten_year(self) -> dict | None:
        """The 10-year switch: the Treasury's closes, then the live ^TNX quote; the state is kept between runs."""
        c = self._ten_cfg()
        closes = (self._rates or {}).get("ten")
        if not c["enabled"] or not closes:
            return None
        live = None
        intr = self._intraday.get("^TNX")
        if intr is not None and len(intr):
            live = (f"{intr.index[-1].tz_localize('UTC').tz_convert('America/New_York'):%Y-%m-%d}", float(intr["close"].iloc[-1]))
        prev = self.store.get_meta("rates:ten", None)
        if prev and (prev.get("above"), prev.get("below")) != (c["above"], c["below"]):
            prev = None                                     # other levels: replay from the closes
        st = treasury.ten_state(closes, prev, live, c["above"], c["below"])
        if st and st != prev:
            self.store.set_meta("rates:ten", st)
        return st

    def _ten_alerts(self, t: dict | None) -> list[Alert]:
        if not t or not t.get("since"):
            return []
        recent = time.strftime("%Y-%m-%d", time.localtime(time.time() - 4 * 86400))
        if not t["on"] and (not t.get("was") or t["since"] < recent):
            return []
        line, tail = treasury.ten_line(t), L("数据来自美国财政部每日收益率（收盘）和 ^TNX（盘中）。门槛是你定的，减多少由你决定；不是预测，也不是买卖建议。",
                                             "Data: the Treasury's daily yields (close) and ^TNX (intraday). The levels are yours and so is how much to cut; not a prediction and not a recommendation.")
        if t["on"]:
            title = L(f"10 年期美债收益率高于 {t['above']:g}%：按你的规则，降低风险", f"10-year Treasury yield above {t['above']:g}%: your rule says reduce risk")
            mean = L("长端利率高，会压低股票估值，高估值的成长 / 科技股受影响最大；国债也更有吸引力，资金可能从股票流出。",
                     "High long rates weigh on stock valuations, most of all on highly valued growth / tech stocks, and make bonds a stronger rival for money.")
            rule = L(f"解除条件：跌破 {t['below']:g}%。在 {t['below']:g}%–{t['above']:g}% 之间警告不变，避免来回反复。",
                     f"It clears below {t['below']:g}%. Between {t['below']:g}% and {t['above']:g}% the warning stays, so it does not flip back and forth.")
        else:
            title = L(f"10 年期美债收益率跌破 {t['below']:g}%：风险解除", f"10-year Treasury yield below {t['below']:g}%: the warning is cleared")
            mean = L("长端利率对股票估值的压力减轻。但如果利率是因为衰退担忧急跌，股票不一定受益，要一起看大盘。",
                     "Less pressure from long rates on valuations. If yields fell on recession worries, stocks need not benefit: read it together with the index.")
            rule = L(f"再次升破 {t['above']:g}% 会重新警告。", f"A rise above {t['above']:g}% turns the warning on again.")
        return [Alert(f"rates:ten:{'on' if t['on'] else 'off'}:{t['since']}", "rates", "", "high" if t["on"] else "warn", title,
                      "\n".join([line, L("意味着：", "What it means: ") + mean, rule, treasury.ten_basis(t), tail]),
                      {"brief": [line, L("意味着：", "What it means: ") + mean, rule]})]

    def _rates_alerts(self, snap: Snapshot) -> list[Alert]:
        rep = self._rates
        if not rep or not self.cfg.get("rates.enabled", True):
            return []
        ten = self._ten_year()
        snap.rates = {**rep, "ten_state": ten}
        out: list[Alert] = self._ten_alerts(ten)
        cut = time.strftime("%Y-%m-%d", time.localtime(time.time() - 4 * 86400))
        for d in rep.get("auctions") or []:
            if d.get("date", "") < cut or d.get("verdict") == "normal" and not self.cfg.get("rates.alert_normal", False):
                continue
            a = treasury.Auction(**d)
            lines = treasury.auction_lines(a)
            title = L(f"美债拍卖{treasury.VERDICT[a.verdict]}：{a.term} 收益率 {a.high:.3f}%，倍数 {a.btc:.2f}",
                      f"Treasury auction {treasury.VERDICT[a.verdict]}: {a.term} at {a.high:.3f}%, bid-to-cover {a.btc:.2f}")
            body = "\n".join(lines + ([L("判断依据：", "Basis: ") + L("；", "; ").join(a.reasons)] if a.reasons else [])
                             + [treasury.curve_line(rep.get("summary")),
                                L("数据来自美国财政部（TreasuryDirect 拍卖结果、每日收益率曲线）。尾差为估算，见 treasury.py 顶部说明。不是预测，也不是买卖建议。",
                                  "Data from the US Treasury (TreasuryDirect auction results, daily par curve). The tail is an estimate, see the top of treasury.py. "
                                  "Not a prediction and not a recommendation.")])
            out.append(Alert(f"rates:auction:{a.cusip}:{a.date}", "rates", "", "warn" if a.verdict != "normal" else "info", title, body,
                             {"brief": lines[1:] + ([treasury.curve_line(rep.get("summary"))] if rep.get("summary") else [])}))
        lq = rep.get("liquidity") or {}
        for key, sev in lq.get("warn") or []:
            day = lq.get("srf_date") if key == "srf" else lq.get("sofr_date", lq.get("date")) if key == "sofr" else lq.get("tga_date")
            title = {"sofr": L(f"资金面偏紧：SOFR 比美联储利率上限高 {lq.get('sofr_top_bp', 0):+d}bp", f"Funding tight: SOFR {lq.get('sofr_top_bp', 0):+d}bp above the Fed's ceiling"),
                     "srf": L(f"银行在用美联储常备回购：5 天内最多一天 ${lq.get('srf_max5', 0):,.1f}bn", f"Banks used the Fed's standing repo: up to ${lq.get('srf_max5', 0):,.1f}bn a day in 5 days"),
                     "drain": L(f"财政部现金账户 + 逆回购 20 个交易日抽走 ${lq.get('drain20', 0):,.0f}bn", f"Treasury cash + reverse repo drained ${lq.get('drain20', 0):,.0f}bn in 20 sessions")}[key]
            body = "\n".join([liquidity.line(lq), L("意味着：", "What it means: ") + liquidity.MEANING[key], liquidity.BASIS,
                              L("数据来自纽约联储和美国财政部，晚一个工作日。不是预测，也不是买卖建议。",
                                "Data from the New York Fed and the US Treasury, one business day old. Not a prediction and not a recommendation.")])
            out.append(Alert(f"rates:liq:{key}:{day}", "rates", "", sev, title, body,
                             {"brief": [liquidity.line(lq), L("意味着：", "What it means: ") + liquidity.MEANING[key]]}))
        s = rep.get("summary") or {}
        big = [k for k in ("10 Yr", "30 Yr") if abs(s.get(k + " chg") or 0) >= float(self.cfg.get("rates.move_bp", 10))]
        if big:
            k = big[0]
            title = L(f"美债 {k.replace(' Yr', ' 年')}期收益率单日 {s[k + ' chg']:+.0f}bp 到 {s[k]:.2f}%",
                      f"{k.replace(' Yr', '-year')} Treasury yield {s[k + ' chg']:+.0f}bp in a day to {s[k]:.2f}%")
            up = s[k + " chg"] > 0
            mean = (L("长端利率急升，通常压制高估值股票（成长 / 科技）的估值", "A sharp rise in long rates usually weighs on highly valued (growth / tech) stocks")
                    if up else L("长端利率急降，多见于避险或增长担忧", "A sharp fall in long rates is usually flight to safety or growth worries"))
            out.append(Alert(f"rates:move:{k}:{s['date']}", "rates", "", "warn", title,
                             treasury.curve_line(s) + "\n" + mean, {"brief": [treasury.curve_line(s), L("意味着：", "What it means: ") + mean]}))
        return out

    # ------------------------------------------------------------------ Polymarket bets on the watched stocks
    def _pm_cfg(self) -> dict:
        return pmstock.settings(self.cfg.get("pmstock", {}) or {})

    def pm_due(self) -> bool:
        c = self._pm_cfg()
        if not c["enabled"]:
            return False
        age = self.store.meta_age("pmstock:at")
        return age is None or age > float(c["scan_minutes"]) * 60

    def _pm_symbols(self) -> list[str]:
        """Held stocks first (they need not be on the watchlist), then the watchlist, then the two index funds."""
        held = [p.symbol for p in self._broker_positions() if p.qty]
        return list(dict.fromkeys(funds.us_symbols(held) + funds.us_symbols(self.watchlist.symbols()) + ["SPY", "QQQ"]))

    def scan_pm(self, getter=None) -> dict | None:
        """Polymarket markets tagged with each watched ticker, the day's odds on record, and large bets."""
        kw = {"getter": getter} if getter is not None else {}
        c = self._pm_cfg()
        try:
            rec = self.store.get_meta("pmstock:log", {}) or {}
            ms, bs, rec, errors = pmstock.scan(self._pm_symbols(), rec, c, **kw)
            self.store.set_meta("pmstock:log", rec)
            rep = pmstock.to_dict(ms, bs, time.time(), errors)
            rep["summary"] = pmstock.summary(ms)
            self._pm = rep
            self.store.set_meta("pmstock:report", rep)
            self._status["pmstock"] = ("ok", L(f"Polymarket 个股盘口：正常（{len({m.symbol for m in ms})} 只股票、{len(ms)} 个市场，24 小时大额 {len(bs)} 笔）",
                                               f"Polymarket stock markets: OK ({len({m.symbol for m in ms})} stocks, {len(ms)} markets, {len(bs)} large bet(s) in 24 hours)"))
        except AdapterError as e:
            self._status["pmstock"] = ("off", L(f"Polymarket 个股盘口：{e}（显示上次结果）", f"Polymarket stock markets: {e} (showing the last result)"))
        except Exception as e:
            self._status["pmstock"] = ("error", L(f"Polymarket 个股盘口：内部错误 {type(e).__name__}", f"Polymarket stock markets: internal error {type(e).__name__}"))
            log.exception("pmstock failed")
        self.store.set_meta("pmstock:at", time.time())
        return self._pm

    def _pm_alerts(self) -> list[Alert]:
        rep = self._pm
        c = self._pm_cfg()
        if not rep or not c["enabled"]:
            return []
        _, bs = pmstock.from_dict(rep)
        cut = time.time() - float(c["window_hours"]) * 3600
        out = []
        for b in bs:
            if b.last < cut:
                continue
            line = pmstock.bet_line(b)
            act = L("押", "bet on") if b.side == "BUY" else L("卖出", "sold")
            title = L(f"{b.symbol} Polymarket 大额下注：{act}“{b.outcome}”约 ${b.usd:,.0f}", f"{b.symbol} Polymarket large bet: {act} '{b.outcome}' for about ${b.usd:,.0f}")
            body = "\n".join([line, L(f"判断：同一钱包 {int(c['window_hours'])} 小时内在同一市场同一方向累计不少于 ${b.threshold:,.0f}（取 ${float(c['big_usd']):,.0f} 和该市场 24 小时成交的 {float(c['share_pct']):.0f}% 中较大的）。",
                                         f"Rule: one wallet, one side of one market, at least ${b.threshold:,.0f} within {int(c['window_hours'])} hours (the larger of ${float(c['big_usd']):,.0f} "
                                         f"and {float(c['share_pct']):.0f}% of the market's 24-hour volume)."),
                               L("个股预测市场很小，几千美元就能明显推动价格；这是下注，不是预测，也不是买卖建议。",
                                 "Single-stock prediction markets are small and a few thousand dollars moves them; this is a bet, not a forecast and not a recommendation."),
                               b.event and f"https://polymarket.com/event/{b.event}" or ""])
            out.append(Alert(b.id, "odds", b.symbol, b.severity, title, body.strip(), {"brief": [line]}))
        return out

    # ------------------------------------------------------------------ hedge funds and large holders (public records)
    def funds_due(self) -> bool:
        if not self.cfg.get("funds.enabled", True):
            return False
        age = self.store.meta_age("funds:at")
        return age is None or age > float(self.cfg.get("funds.scan_minutes", 60)) * 60

    def _part_due(self, key: str, hours: float) -> bool:
        age = self.store.meta_age(f"funds:at:{key}")
        return age is None or age > hours * 3600

    def scan_funds(self, getter=None, post=None, today=None) -> dict | None:
        """CFTC positioning, FINRA short data and SEC filings; each part on its own schedule (they are published that slowly)."""
        kw = {"getter": getter} if getter is not None else {}
        today = today or datetime.now().date()
        rep = dict(self._funds or {})
        errors: dict = dict(rep.get("errors") or {})
        held = [p.symbol for p in self._broker_positions() if p.qty]
        syms, back = funds.with_proxies(held + list(self.watchlist.symbols()), self.cfg.get("funds.proxies", {}) or {})
        rep["proxies"], rep["held"] = back, funds.us_symbols(held)      # held stocks need not be on the watchlist
        tracked = list(dict.fromkeys(syms + ["SPY", "QQQ"]))

        def run(key, hours, fn):
            if not self._part_due(key, hours):
                return
            try:
                fn()
                errors.pop(key, None)
            except AdapterError as e:
                errors[key] = str(e)
            except Exception as e:
                errors[key] = L(f"内部错误 {type(e).__name__}", f"internal error {type(e).__name__}")
                log.exception("funds %s failed", key)
            self.store.set_meta(f"funds:at:{key}", time.time())

        def cftc():
            rep["cftc"] = funds.cftc_positions(funds.fetch_cftc(**kw), today)

        def shvol():
            cache = self.store.get_meta("funds:shvol", {}) or {}
            if set(tracked) - set(cache.get("_syms", [])):
                cache = {"_syms": tracked, "_none": []}
            days, none = {k: v for k, v in cache.items() if not k.startswith("_")}, set(cache.get("_none", []))
            d, have = today, 0
            for _ in range(110):                  # newest first, until 66 trading days are in hand (60 for the base + 5)
                k = d.isoformat()
                if k in days:
                    have += 1
                elif d.weekday() < 5 and k not in none:
                    r = funds.fetch_shvol(d, tracked, **kw)
                    if r is not None:
                        days[k] = r
                        have += 1
                    elif (today - d).days >= 2:
                        none.add(k)               # a holiday: do not ask again
                if have >= 66:
                    break
                d -= timedelta(days=1)
            keep = sorted(days)[-70:]
            self.store.set_meta("funds:shvol", {"_syms": tracked, "_none": sorted(none)[-60:], **{k: days[k] for k in keep}})
            days = {k: days[k] for k in keep}
            rep["shvol"] = {s: st for s in tracked if (st := funds.shvol_stats(days, s))}

        def short_int():
            p = {"post": post} if post is not None else {}
            out = {}
            failed = []
            for s in tracked:
                try:
                    si = funds.short_interest(funds.fetch_short_interest(s, today, **p))
                except AdapterError:
                    failed.append(s)
                    si = (rep.get("si") or {}).get(s)          # keep the last good figure
                if si:
                    out[s] = si
            rep["si"] = out
            if failed and len(failed) == len(tracked):
                raise AdapterError(L("FINRA 空头仓位读取失败", "FINRA short interest could not be read"))

        def crowd():
            bars = self.market.history(["GVIP", "SPY"], "6mo")
            g, s = bars.get("GVIP"), bars.get("SPY")
            if g is None or s is None or g.empty or s.empty:
                raise AdapterError(L("没有取到 GVIP / SPY 行情", "No GVIP / SPY quotes"))
            rep["crowd"] = funds.crowd(g["close"], s["close"])

        contact = str(self.cfg.get("funds.sec_contact", "") or "").strip()
        sec = funds.Sec(contact, **kw)

        def issuers():
            cik = dict(funds.CIK)
            if contact and set(syms) - set(cik):
                try:
                    cik.update(sec.tickers())
                except (AdapterError, ValueError, KeyError):
                    pass
            cache = self.store.get_meta("funds:f4cache", {}) or {}
            ins, hold = [], []
            cut4, cut13 = (today - timedelta(days=int(self.cfg.get("funds.insider_days", 30)))).isoformat(), (today - timedelta(days=120)).isoformat()
            for s in syms:
                if s not in cik:
                    continue
                for f in sec.submissions(cik[s]):
                    if f["form"] == "4" and f["filed"] >= cut4:
                        if contact and f["acc"] not in cache:
                            try:
                                cache[f["acc"]] = funds.parse_form4(sec.doc(cik[s], f["acc"], f["doc"].split("/")[-1]))
                            except (AdapterError, Exception):
                                cache[f["acc"]] = {"owner": "", "role": "", "plan": False, "tx": [], "error": True}
                        ins.append({"symbol": s, "filed": f["filed"], "acc": f["acc"], "cik": cik[s], **(cache.get(f["acc"]) or {"tx": []})})
                    elif f["form"] in funds.HOLDER_FORMS and f["filed"] >= cut13:
                        if contact and f["acc"] not in cache:
                            try:
                                cache[f["acc"]] = funds.parse_holder(sec.doc(cik[s], f["acc"], f["doc"].split("/")[-1]))
                            except (AdapterError, Exception):
                                cache[f["acc"]] = {"error": True}
                        hold.append({"symbol": s, "form": f["form"], "filed": f["filed"], "acc": f["acc"], "cik": cik[s], **(cache.get(f["acc"]) or {})})
            live = {x["acc"] for x in ins + hold}
            self.store.set_meta("funds:f4cache", {k: v for k, v in cache.items() if k in live})
            rep["insiders"], rep["holders"] = ins, hold

        def f13():
            cusips = {s: c for s in syms + ["SPY", "QQQ"] if (c := (self.cfg.get("funds.cusips", {}) or {}).get(s) or funds.CUSIP.get(s))}
            want = sorted(set(cusips.values()))
            budget = int(self.cfg.get("funds.max_13f_per_scan", 8))
            filings, pending = {}, 0
            for cik in funds.FUNDS:
                subs = [f for f in sec.submissions(cik) if f["form"] == "13F-HR"]
                pick, seen = [], set()
                for f in subs:
                    if f["period"] not in seen:
                        seen.add(f["period"])
                        pick.append(f)
                    if len(pick) == 2:
                        break
                got = []
                for f in pick:
                    key = f"funds:13f:{f['acc']}"
                    c = self.store.get_meta(key, None)
                    if not c or sorted(c.get("cusips", [])) != want:
                        if budget <= 0:
                            pending += 1
                            continue
                        budget -= 1
                        name = funds.infotable_name(sec.files(cik, f["acc"]))
                        rows = funds.parse_13f(sec.doc(cik, f["acc"], name), want) if name else {}
                        c = {"period": f["period"], "filed": f["filed"], "cusips": want, "rows": rows}
                        self.store.set_meta(key, c)
                    got.append(c)
                if got:
                    filings[cik] = got
            rep["f13"] = funds.compare_13f(filings, cusips)
            rep["f13_pending"] = pending
            rep["f13_missing"] = [s for s in syms if s not in cusips]
            if pending:
                rep["_f13_again"] = True

        run("cftc", 6, cftc)
        run("shvol", 3, shvol)
        if self.cfg.get("funds.crowd", True) and hasattr(self.market, "history"):
            run("crowd", 6, crowd)
        run("si", 12, short_int)
        run("issuers", float(self.cfg.get("funds.issuers_minutes", 30)) / 60, issuers)
        if contact:
            run("f13", 12, f13)
            if rep.pop("_f13_again", False):      # more filings left: due again at the next scan
                self.store.set_meta("funds:at:f13", time.time(), updated=time.time() - 12 * 3600)
        rep.update({"ts": time.time(), "errors": errors, "sec_ready": bool(contact), "today": today.isoformat()})
        self._funds = rep
        self.store.set_meta("funds:report", rep)
        self.store.set_meta("funds:at", time.time())
        bad = L("；", "; ").join(f"{k} {v}" for k, v in errors.items())
        cf = (rep.get("cftc") or [{}])[0].get("date", "—")
        msg = L(f"对冲基金数据：CFTC 截至 {cf}" + ("" if contact else "；SEC 部分（13F、内部人内容）未开启：需要在 data/config.yaml 填 funds.sec_contact")
                + (f"；出错：{bad}" if bad else ""),
                f"Fund data: CFTC as of {cf}" + ("" if contact else "; SEC parts (13F, insider details) off: fill in funds.sec_contact in data/config.yaml")
                + (f"; errors: {bad}" if bad else ""))
        self._status["funds"] = ("error" if len(errors) >= 3 else "ok", msg)
        return rep

    def _funds_alerts(self, snap: Snapshot) -> list[Alert]:
        rep = self._funds
        if not rep or not self.cfg.get("funds.enabled", True):
            return []
        today = datetime.now().date()
        out: list[Alert] = []
        tail = L("数据来自 CFTC / FINRA / SEC 的公开记录，有延迟（见上）。只是信号，不是买卖建议。",
                 "Data from public CFTC / FINRA / SEC records, delayed (see above). A signal only, not a recommendation.")
        hi, lo = float(self.cfg.get("funds.cftc_extreme", 95)), 100 - float(self.cfg.get("funds.cftc_extreme", 95))
        for p in rep.get("cftc") or []:
            line, read = funds.cftc_line(p, today), funds.cftc_reading(p)
            if p["rank"] >= hi or p["rank"] <= lo:
                side = L("最偏多", "most long") if p["rank"] >= hi else L("最偏空", "most short")
                title = L(f"对冲基金在{p['name']}上的仓位到了近 3 年{side}的一端（{p['rank']:.0f}% 分位）",
                          f"Hedge funds' {p['name']} position at the {side} end of 3 years ({p['rank']:.0f}th percentile)")
                out.append(Alert(f"funds:cftc:{p['code']}:{p['date']}", "funds", "", "warn" if p["kind"] == "equity" else "info", title,
                                 "\n".join([line, L("怎么看：", "How to read it: ") + read, tail]),
                                 {"brief": [line, L("意味着：", "What it means: ") + read]}))
            elif p.get("change") is not None and p["change_sd"] and abs(p["change"]) >= 2 * p["change_sd"] and p["kind"] == "equity":
                title = L(f"对冲基金一周内在{p['name']}上{'大幅加多' if p['change'] > 0 else '大幅加空'} {abs(p['change']):,.0f} 张",
                          f"Hedge funds {'added longs' if p['change'] > 0 else 'added shorts'} of {abs(p['change']):,.0f} {p['name']} contracts in a week")
                out.append(Alert(f"funds:cftcmove:{p['code']}:{p['date']}", "funds", "", "info", title,
                                 "\n".join([line, L(f"一周变化是近 3 年周变化标准差的 {abs(p['change']) / p['change_sd']:.1f} 倍。", f"The weekly change is {abs(p['change']) / p['change_sd']:.1f}x the 3-year standard deviation of weekly changes."), tail]),
                                 {"brief": [line]}))
        for s, st in (rep.get("shvol") or {}).items():
            if st["z"] >= float(self.cfg.get("funds.shvol_z", 2.5)) and s in snap_symbols(snap):
                line = funds.shvol_line(s, st, today)
                out.append(Alert(f"funds:shvol:{s}:{st['date']}", "funds", s, "info", L(f"{s} 卖空成交占比明显高于平时", f"{s} short-sale share of volume well above usual"),
                                 "\n".join([line, L("场外卖空成交里有做市商的正常卖空，只有和自身平时相比的偏离才有参考价值；它不是空头仓位。", "Off-exchange short volume includes market makers' routine short sales; only the departure from the stock's own average means anything. It is not short interest."), tail]),
                                 {"brief": [line]}))
        for s, si in (rep.get("si") or {}).items():
            if si["change_pct"] >= float(self.cfg.get("funds.si_jump_pct", 20)) and s in snap_symbols(snap):
                line = funds.si_line(s, si, today)
                out.append(Alert(f"funds:si:{s}:{si['date']}", "funds", s, "info", L(f"{s} 空头仓位比上期增加 {si['change_pct']:.0f}%", f"{s} short interest up {si['change_pct']:.0f}% on the previous report"),
                                 "\n".join([line, tail]), {"brief": [line]}))
        cut = (today - timedelta(days=14)).isoformat()
        min_buy = float(self.cfg.get("funds.insider_buy_usd", 100000))
        for f in rep.get("insiders") or []:
            t = [x for x in f.get("tx") or [] if x["code"] in ("P", "S")]
            if not t or max(x["date"] for x in t) < cut:
                continue
            usd = sum(x["shares"] * x["price"] for x in t)
            line = funds.insider_line(f["symbol"], f, today)
            if t[0]["code"] == "P" and usd >= min_buy:
                out.append(Alert(f"funds:f4:{f['acc']}", "funds", f["symbol"], "warn", L(f"{f['symbol']} 内部人公开市场买入约 ${usd / 1e6:,.2f}M", f"{f['symbol']} insider open-market buy of about ${usd / 1e6:,.2f}M"),
                                 "\n".join([line, L("内部人用自己的钱在公开市场买入比卖出少见得多（卖出常因税务、分散持股或预设计划），所以买入更值得注意。", "Insiders buying with their own money is much rarer than selling (sales are often for taxes, diversification or pre-set plans), so buys say more."), tail]),
                                 {"brief": [line]}))
            elif t[0]["code"] == "S" and usd >= float(self.cfg.get("funds.insider_sell_usd", 5e6)) and not f.get("plan"):
                out.append(Alert(f"funds:f4:{f['acc']}", "funds", f["symbol"], "info", L(f"{f['symbol']} 内部人卖出约 ${usd / 1e6:,.1f}M（非预设计划）", f"{f['symbol']} insider sale of about ${usd / 1e6:,.1f}M (not a pre-set plan)"),
                                 "\n".join([line, tail]), {"brief": [line]}))
        for h in rep.get("holders") or []:
            if h["filed"] < cut or h["form"].endswith("/A"):
                continue
            line = funds.holder_line(h["symbol"], h, today)
            act = "13D" in h["form"]
            out.append(Alert(f"funds:13dg:{h['acc']}", "funds", h["symbol"], "warn" if act else "info",
                             L(f"{h['symbol']} 有人越过 5% 持股并报送 {'13D（可能谋求影响公司）' if act else '13G（被动持股）'}",
                               f"{h['symbol']}: a holder crossed 5 % and filed {'13D (may seek influence)' if act else '13G (passive)'}"),
                             "\n".join([line, tail]), {"brief": [line]}))
        f13 = rep.get("f13") or {}
        for s, v in f13.items():
            if not v.get("period") or s not in snap_symbols(snap) or not v["rows"]:
                continue
            line = funds.f13_line(s, v, today)
            out.append(Alert(f"funds:13f:{s}:{v['period']}", "funds", s, "info", L(f"{s} 对冲基金季度持仓变化（截至 {v['period']}）", f"{s} hedge funds' quarterly holdings (as of {v['period']})"),
                             "\n".join([line, L("13F 只报多头，且晚 6 周以上，说明的是上个季度的方向，不是现在的仓位。", "13F shows longs only and is 6+ weeks old: it tells last quarter's direction, not today's positions."), tail]),
                             {"brief": [line]}))
        return out

    # ------------------------------------------------------------------ trades disclosed by members of Congress
    def congress_due(self) -> bool:
        if not self.cfg.get("congress.enabled", True):
            return False
        if self._cg is None:                      # a new process: rebuild from the local cache first
            return True
        age = self.store.meta_age("congress:at")
        wait = 120 if self.store.get_meta("congress:backlog", 0) else float(self.cfg.get("congress.scan_minutes", 60)) * 60
        return age is None or age > wait

    def _congress_fetch(self, s: dict, getter=None) -> None:
        """Read the official index and up to ``docs_per_scan`` reports that are not in the local store yet."""
        kw = {"getter": getter} if getter is not None else {}
        if self.store.get_meta("congress:parser") != congress_src.PARSER:
            self.store.clear_congress()
            self.store.set_meta("congress:parser", congress_src.PARSER)
        known = self.store.congress_known()
        todo: list = []
        for year in congress_src.years(int(s["years_back"])):
            if year != time.localtime().tm_year and (self.store.meta_age(f"congress:index:{year}") or 1e12) < 86400:
                todo += [congress_src.Filing(**f) for f in self.store.get_meta(f"congress:todo:{year}", []) or []
                         if f"house:{f['doc_id']}" not in known]
                continue
            fil = congress_src.house_index(year, **kw)
            new = [f for f in fil if f"house:{f.doc_id}" not in known]
            self.store.set_meta(f"congress:index:{year}", len(fil))
            self.store.set_meta(f"congress:todo:{year}", [vars(f) for f in new])
            todo += new
        senate, stopped = None, None
        sc = dict(self.cfg.get("congress.senate", {}) or {})
        if sc.get("enabled") and sc.get("agree_terms"):          # the user has read and accepted the site's terms
            senate = congress_src.SenateEfd(send=self._senate_send)
            try:
                if (self.store.meta_age("congress:index:senate") or 1e12) < float(s["scan_minutes"]) * 60 - 60:
                    todo += [congress_src.Filing(**f) for f in self.store.get_meta("congress:todo:senate", []) or []
                             if f"senate:{f['doc_id']}" not in known]
                else:
                    first = date(min(congress_src.years(int(s["years_back"]))), 1, 1)
                    new = [f for f in senate.filings(first) if f"senate:{f.doc_id}" not in known]
                    self.store.set_meta("congress:index:senate", len(new))
                    self.store.set_meta("congress:todo:senate", [vars(f) for f in new])
                    todo += new
            except AdapterError as e:                 # the Senate site is down or changed: the House still gets read
                stopped, senate = AdapterError(L(f"参议院站点：{e}", f"Senate site: {e}")), None
                todo = [f for f in todo if f.chamber != "senate"]
        todo.sort(key=lambda f: f.filed, reverse=True)
        done = 0
        for f in todo[: int(s["docs_per_scan"])]:
            try:
                rows = senate.trades(f) if f.chamber == "senate" and senate is not None else congress_src.house_trades(f, **kw)
                self.store.save_congress_doc(f, "scan" if rows is None else "ok", rows or [])
            except (AdapterUnavailable, RateLimited) as e:
                stopped = e                        # the site is not answering (or the PDF reader is missing): next cycle
                break
            except AdapterError:
                self.store.save_congress_doc(f, "error", [])
            except Exception:                      # one odd report must not stop the queue
                log.exception("reading a disclosure failed")
                self.store.save_congress_doc(f, "error", [])
            done += 1
            if s["pause_seconds"] and getter is None:
                time.sleep(float(s["pause_seconds"]))
        self.store.set_meta("congress:backlog", max(0, len(todo) - done))
        if stopped is not None:
            raise stopped

    def _congress_prices(self, s: dict, tickers: list[str], fetch: bool) -> None:
        """Price history of the traded stocks: from the local cache, refreshed in batches about once a day."""
        for sym in tickers:
            if sym not in self._cg_bars and sym not in self._cg_missing:
                df = self.store.load_bars(sym, "1d_cg")
                if df.empty:
                    self._cg_missing.add(sym)
                else:
                    self._cg_bars[sym] = df
        if time.time() < self._backoff_until:
            return
        seen = self.store.get_meta("congress:prices", {}) or {}
        now = time.time()
        ttl = float(s["price_ttl_hours"]) * 3600
        stale = sorted((x for x in tickers if (now - float(seen.get(x, 0)) > ttl if fetch else x not in seen)),
                       key=lambda x: float(seen.get(x, 0)))        # between scans: only stocks never looked up
        if not stale:
            return
        size = int(s["price_batch"])
        try:
            for k in range(int(s["price_batches"])):
                chunk = stale[k * size:(k + 1) * size]
                if not chunk:
                    break
                got = self.market.history(chunk, str(s["price_period"]))
                for sym in chunk:
                    seen[sym] = now
                    df = got.get(sym)
                    if df is not None and len(df):
                        self._cg_bars[sym] = df
                        self._cg_missing.discard(sym)
                        self.store.save_bars(sym, "1d_cg", df)
        except RateLimited:
            self._backoff_until = now + 600
        except AdapterError as e:
            log.warning("congress prices: %s", e)
        self.store.set_meta("congress:prices", seen)

    def scan_congress(self, force: bool = False, getter=None) -> congress.CongressReport:
        """New disclosures, prices of the traded stocks, and every member's record (public records, read-only)."""
        s = congress.settings(self.cfg.get("congress", {}) or {})
        age = self.store.meta_age("congress:at")
        wait = 120 if self.store.get_meta("congress:backlog", 0) else float(s["scan_minutes"]) * 60
        fetch = force or age is None or age > wait
        errors: list[str] = []
        if fetch:
            try:
                self._congress_fetch(s, getter)
            except AdapterError as e:
                errors.append(str(e))
            except Exception as e:
                errors.append(L(f"内部错误 {type(e).__name__}", f"internal error {type(e).__name__}"))
                log.exception("congress fetch failed")
            self.store.set_meta("congress:at", time.time())
        since = f"{min(congress_src.years(int(s['years_back'])))}-01-01"
        trades = self.store.load_congress_trades(since)
        kinds = set(s["asset_types"])
        tickers = sorted({congress.ysym(t["ticker"]) for t in trades
                          if t.get("ticker") and t.get("asset_type") in kinds and t.get("side") in ("buy", "sell")})
        self._congress_prices(s, tickers, fetch)
        bench = self._daily.get(self.cfg.get("app.benchmark", "SPY"))
        rep = congress.build_report(trades, self._cg_bars, bench, s, set(self.watchlist.symbols()), now=time.time())
        if not self.store.get_meta("congress:backlog", 0):
            # over a thousand price histories (about 100 MB) for a scan that runs once an hour: read them from the
            # local store each time. While reports are queued the scan runs every two minutes, so they are kept.
            self._cg_bars, self._cg_missing = {}, set()
        docs = self.store.congress_docs(since)
        rep.since, rep.errors = since, errors
        rep.docs, rep.scans = sum(1 for d in docs if d["status"] == "ok"), sum(1 for d in docs if d["status"] == "scan")
        rep.senate = bool(self.cfg.get("congress.senate.enabled") and self.cfg.get("congress.senate.agree_terms"))
        rep.backlog = int(self.store.get_meta("congress:backlog", 0) or 0)
        log_ = list(self.store.get_meta("congress:changes", []) or [])
        if not rep.backlog and rep.members:          # ratings only mean something once the history has been read
            prev = self.store.get_meta("congress:tiers", None)
            if isinstance(prev, dict):
                new = congress.tier_changes(prev, rep.members)
                if new:
                    log_ = (new + log_)[:80]
                    self.store.set_meta("congress:changes", log_)
            self.store.set_meta("congress:tiers", {m.key: m.tier for m in rep.members})
        rep.changes = log_
        self._cg = rep
        if errors:
            self._status["congress"] = ("off", L(f"议员交易：{errors[0]}（显示已缓存的内容）", f"Congress trades: {errors[0]} (showing cached content)"))
        else:
            more = L(f"，还有 {rep.backlog} 份在排队读取", f", {rep.backlog} more queued") if rep.backlog else ""
            sen = sum(1 for d in docs if d["status"] == "ok" and d["chamber"] == "senate")
            self._status["congress"] = ("ok", L(f"议员交易：正常（已读取 {rep.docs} 份申报：众议院 {rep.docs - sen}、参议院 {sen}{more}；"
                                                f"{rep.scans} 份扫描件无法读取）",
                                                f"Congress trades: OK ({rep.docs} reports read: House {rep.docs - sen}, Senate {sen}{more}; "
                                                f"{rep.scans} scanned reports unreadable)"))
        return rep

    def _congress_alerts(self, snap: Snapshot) -> list[Alert]:
        """A new report by a member with an accurate record, or one that trades a stock on the watchlist."""
        rep = self._cg
        if rep is None or not self.cfg.get("congress.enabled", True) or rep.backlog:
            return []                              # ratings are only meaningful once the history has been read
        days = int(self.cfg.get("congress.consensus_days", 90))
        main = next(iter(snap.indices), None)
        out = []
        for note in rep.filings:
            m = rep.score(f"{note.chamber}:{note.member}")
            sev = congress.severity(note, m, rep.scope)
            if sev is None:
                continue
            try:
                extra = insight.flow_extra(note.watch, snap.tickers, snap.indices, snap.vix, self._idx_bars.get(main)) if note.watch else []
                title, body = congress.alert_text(note, rep, extra, days)
            except Exception:
                log.exception("congress write-up failed")
                continue
            out.append(Alert(f"cg:{note.doc}", "congress", note.watch[0] if note.watch else "", sev, title, body,
                             {"member": note.member, "tier": m.tier if m else "", "tickers": [c.ticker for c in note.calls][:20],
                              "brief": brief.congress_note(note, m, congress.TIER.get(m.tier, "") if m else "")}))
        return out

    def _flow_alerts(self) -> list[Alert]:
        if not self.cfg.get("flow.enabled", True) or not self._flow.ts:
            return []
        out = []
        snap = self._building
        cap = int(self.cfg.get("flow.polymarket_per_day", 3))
        day = time.strftime("%Y%m%d")
        seen = self.store.get_meta("flow:pm_day", {}) or {}
        today = list(seen.get(day, []))
        picks = []
        for i in sorted(flow.alert_items(self._flow, self.cfg.get("flow", {}) or {}), key=lambda i: -i.score):
            if i.source == "polymarket":
                if i.key not in today:
                    if len(today) >= cap:
                        continue
                    today.append(i.key)
            picks.append(i)
        if today != seen.get(day, []):
            self.store.set_meta("flow:pm_day", {day: today})
        for i in picks:
            extra = []
            if snap is not None and (i.tickers or i.source in ("options", "futures")):
                main = next(iter(snap.indices), None)
                try:
                    extra = insight.flow_extra(i.tickers, snap.tickers, snap.indices, snap.vix, self._idx_bars.get(main))
                except Exception:
                    log.exception("flow write-up failed")
            title, body = flow.alert_text(i, extra)
            out.append(Alert(f"flow:{i.key}", "flow", i.tickers[0] if i.tickers else "", i.severity, title, body,
                             {"source": i.source, "score": i.score, "amount": i.amount, "brief": brief.flow_item(i)}))
        return out

    # ------------------------------------------------------------------ main refresh
    def refresh(self, force: bool = False) -> Snapshot:
        self.watchlist.load()
        self.sync_brokers(force)
        positions = self.watchlist.merge_positions(self._broker_positions())
        idx = self._index_symbols()
        self._load_market(self._market_symbols(positions), force)
        if idx:
            self._load_long(list(idx))
        self._load_profiles(self._base_symbols(positions))
        snap = self.build_snapshot(positions)
        return snap

    def _market_symbols(self, positions: dict[str, Position]) -> list[str]:
        """Every symbol a refresh needs bars for: the watchlist, the benchmark, currencies, home listings, indices."""
        symbols = self.watchlist.symbols()
        bench = self.cfg.get("app.benchmark", "SPY")
        fx = {self._fx_symbol(c) for c in self._currencies(positions).values() if c != "USD"}
        for ref in self._references().values():
            fx.add(ref["symbol"])
            if ref["currency"] != "USD":
                fx.add(self._fx_symbol(ref["currency"]))
        try:                               # a plan may be written in the prices of another stock
            fx |= {str(p["follow"]).upper() for p in plans.load().values() if p.get("follow")}
        except Exception:
            log.exception("reading plans failed")
        idx = self._index_symbols()
        return sorted(set(symbols) | {bench} | fx | set(idx) | ({"^VIX"} if idx else set())
                      | ({"^TNX"} if self._ten_cfg()["enabled"] else set()))

    def build_snapshot(self, positions: dict[str, Position] | None = None) -> Snapshot:
        if positions is None:
            positions = self.watchlist.merge_positions(self._broker_positions())
        cfg = self.cfg
        bench_sym = cfg.get("app.benchmark", "SPY")
        bench = self._daily.get(bench_sym)
        bench_close = bench["close"] if bench is not None and len(bench) else None
        q = dict(cfg.get("quant", {}) or {})
        snap = Snapshot(ts=time.time(), sources=dict(self._status), market_msg=self._market_msg,
                        market_ok=not self._market_msg)

        views: list[TickerView] = []
        prices: dict[str, float] = {}
        currencies = self._currencies(positions)
        no_fx: list[str] = []
        for item in self.watchlist.items:
            sym = item.symbol
            daily = self._daily.get(sym)
            price, prev, spark = self._session_stats(self._intraday.get(sym), daily)
            pos = positions.get(sym)
            if math.isnan(price) and pos and pos.market_price:
                price = pos.market_price
            v = TickerView(symbol=sym, price=price, prev_close=prev, spark=spark, note=item.note, auto=item.auto,
                           bars=daily, plan={"stop": item.stop, "target": item.target, "max_pct": item.max_pct})
            v.currency = currencies.get(sym, "USD")
            rate = self._fx_rate(v.currency)
            if rate is None:
                no_fx.append(sym)
            v.fx = rate or 1.0
            if not math.isnan(price):
                prices[sym] = price
                if not math.isnan(prev) and prev:
                    v.day_chg, v.day_pct = price - prev, (price / prev - 1) * 100
            if pos and pos.qty:
                v.qty, v.avg_cost, v.source = pos.qty, pos.avg_cost, pos.source
                if not math.isnan(price):
                    v.value = pos.qty * price * v.fx
                    v.upl = (price - pos.avg_cost) * pos.qty * v.fx
                    v.upl_pct = (price / pos.avg_cost - 1) * 100 if pos.avg_cost else 0.0
                    v.day_pnl = v.day_chg * pos.qty * v.fx
            if daily is not None and len(daily):
                tail = daily["close"].tail(252)
                v.low52, v.high52 = float(tail.min()), float(tail.max())
            views.append(v)

        snap.total_value = sum(v.value for v in views)
        snap.total_cost = sum(v.qty * v.avg_cost * v.fx for v in views)
        snap.total_upl = sum(v.upl for v in views)
        snap.day_pnl = sum(v.day_pnl for v in views)
        base = snap.total_value - snap.day_pnl
        snap.day_pct = snap.day_pnl / base * 100 if base > 0 else 0.0
        netliq = [b.net_liquidation for b in self._broker.values() if b.net_liquidation]
        cash = [b.cash for b in self._broker.values() if b.cash is not None]
        snap.cash = sum(cash) if cash else None
        manual_equity = float(cfg.get("app.account_equity", 0) or 0)
        snap.equity = max(sum(netliq), snap.total_value) if netliq else (manual_equity or snap.total_value)
        snap.equity_known = bool(netliq or manual_equity)

        for v in views:
            v.weight = v.value / snap.equity if snap.equity else 0.0
            if v.bars is not None and len(v.bars) >= 60:
                try:
                    v.analysis = analyze(v.symbol, v.bars, bench_close, qty=v.qty, avg_cost=v.avg_cost,
                                         equity=snap.equity / v.fx, position_value=v.value / v.fx, cfg=q,
                                         benchmark=bench_sym, price=None if math.isnan(v.price) else v.price)
                except Exception:
                    log.exception("analysis failed for %s", v.symbol)
            lv = v.analysis.levels if v.analysis else None
            user_stop, user_target = v.plan.get("stop"), v.plan.get("target")
            v.stop = user_stop or (lv.stop if lv else None)
            v.target = user_target or (lv.target if lv else None)
            v.levels_src = "user" if (user_stop or user_target) else ("auto" if lv else "")
            if v.qty and v.stop and v.target and v.target > v.stop and not math.isnan(v.price):
                v.progress = (v.price - v.stop) / (v.target - v.stop)
            v.news = [n for n in self._news if v.symbol in n.tickers][:6]
            v.odds = [o for o in self._odds if v.symbol in o.tickers]
        snap.tickers = views

        enabled_brokers = [n for n in self._status if n.startswith(("ibkr", "robinhood"))]
        live = [n for n in enabled_brokers if self._status[n][0] == "ok"]
        snap.mode = ("IBKR" if any(n.startswith("ibkr") for n in live) else "") + \
                    ("+RH" if any(n.startswith("robinhood") for n in live) else "")
        snap.mode = snap.mode.strip("+") or (L("券商离线", "Broker offline") if enabled_brokers else L("演示", "Demo"))
        snap.sample_holdings = self.watchlist.has_sample_holdings()

        snap.conc = concentration({v.symbol: v.value for v in views if v.value > 0},
                                  q.get("max_position_pct", 25.0), q.get("top3_warn_pct", 60.0))
        try:
            closes = pd.DataFrame({v.symbol: v.bars["close"] for v in views
                                   if v.bars is not None and len(v.bars) >= 120})
            snap.opt = optimizer.optimize(closes, float(q.get("optimizer_max_weight", 0.35)),
                                          int(q.get("optimizer_lookback_days", 504))) if closes.shape[1] >= 2 else None
        except Exception:
            log.exception("optimizer failed")

        snap.news = list(self._news)
        snap.odds = for_watchlist(self._odds, self.watchlist.symbols(),
                                  bool(cfg.get("research.polymarket.show_macro", True)))
        self._index_states(snap)
        snap.fast = dict((self.store.get_meta("fast:stats", {}) or {}).get(time.strftime("%Y-%m-%d"), {}) or {})
        self._building = snap
        try:
            self._extra_alerts = (self._index_alerts(snap) + self._bases(snap, positions) + self._bottoming(snap) + self._plan_alerts(snap)
                                  + self._range_alerts(snap) + self._flow_alerts() + self._congress_alerts(snap)
                                  + self._rates_alerts(snap) + self._funds_alerts(snap) + self._pm_alerts())
        finally:
            self._building = None
        self._playbook(snap)
        if not self.cfg.get("rates.enabled", True):
            snap.rates = None
        elif not snap.rates:
            snap.rates = self._rates
        snap.depth = self._depth
        snap.funds = self._funds if self.cfg.get("funds.enabled", True) else None
        snap.pm = self._pm if self._pm_cfg()["enabled"] else None
        snap.flow = self._flow if self.cfg.get("flow.enabled", True) else None
        snap.congress = self._cg if self.cfg.get("congress.enabled", True) else None
        self._behaviour(snap, positions, prices)
        self._email(snap)
        for v in views:
            ref = self._references().get(v.symbol)
            rb = self._daily.get(ref["symbol"]) if ref else None
            if ref is None or rb is None or v.bars is None:
                continue
            try:
                ra = analyze(ref["symbol"], rb, None, cfg=q) if len(rb) >= 60 else None
                st = compare(v.symbol, v.bars, ref["symbol"], rb, self._fx_series(v.currency),
                             self._fx_series(ref["currency"]), ratio=ref["ratio"],
                             price=None if math.isnan(v.price) else v.price, name=ref["name"],
                             currency=v.currency, ref_currency=ref["currency"], analysis=ra)
                if st is not None:
                    snap.refs[v.symbol] = st
            except Exception:
                log.exception("reference comparison failed for %s", v.symbol)
        try:
            snap.briefing = briefing.build(snap, self.store, dict(cfg.get("briefing", {}) or {}),
                                           float(q.get("max_position_pct", 25.0)),
                                           float(q.get("rebalance_min_trade_pct", 1.0)))
            if no_fx:
                snap.briefing.notes.append(
                    L(f"{'、'.join(no_fx)} 没有取到汇率，市值暂按 1:1 计入美元，占比不准。",
                      f"No exchange rate for {', '.join(no_fx)}; market value is counted 1:1 in USD for now, "
                      "so the weights are not exact."))
        except Exception:
            log.exception("briefing failed")
        self.snapshot = snap
        return snap

    def _bottoming(self, snap: Snapshot) -> list[Alert]:
        """Rule-based bottoming check for the watched symbols; an alert once per base."""
        c = dict(self.cfg.get("alerts.bottoming", {}) or {})
        if not c.get("enabled", True):
            return []
        refs = self._references()
        names = {r["symbol"]: r["name"] for r in refs.values()}
        symbols = [str(s) for s in (c.get("symbols") or [])] or \
            [s for pair in ((k, r["symbol"]) for k, r in refs.items()) for s in pair]
        symbols += [s for s in snap.bases if s not in symbols]          # every stock the base tracker follows
        out: list[Alert] = []
        for sym in dict.fromkeys(symbols):          # first all states, so an alert can mention the peers
            bars = self._daily.get(sym)
            if bars is None or not len(bars):
                continue
            try:
                st = bottom_state(bars, c)
            except Exception:
                log.exception("bottoming check failed for %s", sym)
                continue
            if st.ok:
                snap.bottoms[sym] = st
        need_of = {str(k).upper(): set(v or []) for k, v in (c.get("require") or {}).items()}
        for sym, st in snap.bottoms.items():
            need = need_of.get(sym.upper(), set())
            if st.triggered and all(ok for k, ok, _ in st.checks if k in need):
                label = L(f"{sym}（{names[sym]}）", f"{sym} ({names[sym]})") if sym in names else sym
                lines = [L(f"{label} 出现有成交量确认的筑底信号：价格条件 {st.score}/6 成立（门槛 {st.min_score}），"
                           f"成交量条件 {st.vol_score}/3 成立（门槛 {st.min_vol_score}）。",
                           f"{label}: bottoming signal with volume confirmation: price conditions {st.score}/6 met "
                           f"(threshold {st.min_score}), volume conditions {st.vol_score}/3 met (threshold {st.min_vol_score})."),
                         L(f"收盘 {st.close:,.2f}（{st.asof:%Y-%m-%d}），距 52 周高点 {st.drawdown_pct:.1f}%，"
                           f"这一轮的低点 {st.base_low:,.2f}（{st.base_low_date:%m-%d}）。",
                           f"Close {st.close:,.2f} ({st.asof:%Y-%m-%d}), {st.drawdown_pct:.1f}% below the 52-week high, "
                           f"low of this leg {st.base_low:,.2f} ({st.base_low_date:%m-%d}).")]
                lines += [L(f"{'✓' if ok else '✗'} {bottom_labels[k]}：{d}", f"{'✓' if ok else '✗'} {bottom_labels[k]}: {d}")
                          for k, ok, d in st.checks]
                if need:
                    lines.append(L("你为这只股票额外要求的条件（都已成立）：" + "、".join(bottom_labels.get(k, k) for k in sorted(need)),
                                   "Extra conditions you required for this stock (all met): " + ", ".join(bottom_labels.get(k, k) for k in sorted(need))))
                peers = [L(f"{o}：{snap.bottoms[o].summary}", f"{o}: {snap.bottoms[o].summary}")
                         + (L("（也已达到门槛）", " (threshold also met)") if snap.bottoms[o].triggered else "")
                         for o in dict.fromkeys(symbols) if o != sym and o in snap.bottoms]
                if peers:
                    lines.append(L("同时盯着的其它股票 — " + "；".join(peers[:6]) + "。",
                                   "Other stocks being watched — " + "; ".join(peers[:6]) + "."))
                if sym in snap.bases and snap.bases[sym].stage != "none":
                    lines += [insight.head("筑底阶段与真假检验", "The base and the true-or-false tests")] + \
                        [insight.tidy(x) for x in insight.base_lines(snap.bases[sym]) + insight.base_tests(snap.bases[sym])]
                v = snap.get(sym)
                main = next(iter(snap.indices), None)
                try:
                    lines += insight.bottom_extra(
                        sym, st, self._daily.get(sym), day_pct=v.day_pct if v is not None and not math.isnan(v.price) else None,
                        analysis=v.analysis if v is not None else None, indices=snap.indices, vix=snap.vix,
                        index_bars=self._idx_bars.get(main),
                        usd=self._currencies({}).get(sym, v.currency if v is not None else "USD") == "USD")
                except Exception:
                    log.exception("bottoming write-up failed for %s", sym)
                lines.append(L("这是按固定规则统计的形态信号，不是预测：历史上这类信号出现后既有继续上涨的，也有再创新低的。"
                               "如果收盘跌破上面这个低点，这次信号就作废。",
                               "This is a pattern signal counted by fixed rules, not a prediction: historically this kind of signal "
                               "has been followed both by further gains and by new lows. If the close falls below the low "
                               "above, this signal is void."))
                out.append(Alert(f"bottom:{sym}:{st.base_low_date:%Y%m%d}", "bottoming", sym, "warn",
                                 L(f"筑底信号：{label}", f"Bottoming signal: {label}"), "\n".join(lines),
                                 {"score": st.score, "vol_score": st.vol_score, "base_low": st.base_low, "brief": brief.bottom(sym, st, need)}))
        return out

    # ------------------------------------------------------------------ base tracker: every held stock and every buy plan, both sides
    def _base_cfg(self) -> dict:
        return dict(self.cfg.get("alerts.base", {}) or {})

    def _buy_plans(self, watch: list[str]) -> dict[str, str]:
        """Watched stocks with a plan to buy -> the stock its levels are written in ("" = the stock itself).

            a plan to buy:  kind = build, or buy_below is filled in and kind is not reduce

        The neckline and the low of the base are steps of such a plan (add above the one, void under the other), so
        the tracker follows these stocks whether or not they are held."""
        out: dict[str, str] = {}
        try:
            for sym, p in plans.load().items():
                kind = str(p.get("kind") or "")
                if sym in watch and kind != "reduce" and (kind == "build" or p.get("buy_below")):
                    out[sym] = str(p.get("follow") or "").upper()
        except Exception:
            log.exception("reading plans failed")
        return out

    def _base_symbols(self, positions: dict[str, Position] | None = None) -> list[str]:
        """The stocks the base tracker follows: everything held (the whole watchlist when nothing is, or by setting),
        and the watched stocks with a buy plan that are not held (``alerts.base.plans``)."""
        c = self._base_cfg()
        if not c.get("enabled", True):
            return []
        if positions is None:
            positions = self.watchlist.merge_positions(self._broker_positions())
        watch = list(self.watchlist.symbols())
        held = [s for s in watch if positions.get(s) is not None and positions[s].qty]
        syms = watch if str(c.get("scope", "holdings")) == "watchlist" or not held else held
        syms = list(syms)
        planned = self._buy_plans(watch) if c.get("plans", True) else {}
        syms += [s for s in planned if s not in syms]    # a buy plan for a stock that is not held (yet)
        for k, r in self._references().items():          # the home listing of a tracked stock
            if k in syms:
                syms.append(r["symbol"])
        syms += [f for f in planned.values() if f]       # ... and the stock a buy plan's levels are written in
        syms += [str(x) for x in (c.get("symbols") or [])]
        return [x for x in dict.fromkeys(syms) if x and not x.startswith("^")]

    def _load_profiles(self, symbols: list[str], fetch: bool = True) -> None:
        """60 days of 15-minute bars for the tracked stocks (volume at price), refreshed about once an hour."""
        c = self._base_cfg()
        if not symbols or not c.get("profile", True) or not hasattr(self.market, "intraday_long"):
            return
        now = time.time()
        for s in symbols:                                   # a new process starts from the local cache
            if s not in self._intr_long:
                df = self.store.load_bars(s, "15m_long")
                if not df.empty:
                    self._intr_long[s] = df
        if self._intr_long_at == 0:
            age = self.store.meta_age("base:profile_at")
            self._intr_long_at = now - age if age is not None else 0.0
        if now - self._intr_long_at < float(c.get("profile_minutes", 60)) * 60 and all(x in self._intr_long for x in symbols):
            return
        if not fetch or now < self._backoff_until:
            return
        self._intr_long_at = now
        try:
            got = self._fetch("intraday_long", symbols)
            self._intr_long.update(got)
            for s, df in got.items():
                self.store.save_bars(s, "15m_long", df)
            if got:
                self.store.set_meta("base:profile_at", now)
        except AdapterError as e:
            log.info("volume profile bars unavailable: %s", e)
        except Exception:
            log.exception("volume profile bars failed")

    def _finished(self, sym: str, bars: pd.DataFrame) -> tuple[pd.DataFrame | None, bool]:
        """(``bars`` up to the last finished session, whether a later, unfinished bar exists)."""
        fin = self._final_close(sym)
        if fin is None:
            return None, False
        if fin[1] < bars.index[-1]:
            return bars.loc[:fin[1]], True
        return bars, False

    def _depth_lines(self, sym: str, price: float, since=None) -> list[str]:
        try:
            return insight.depth_lines(sym, price, profile=depth.volume_profile(self._intr_long.get(sym), price),
                                       options=self._stock_opts.get(sym),
                                       funds_rep=self._funds if self.cfg.get("funds.enabled", True) else None, since=since)
        except Exception:
            log.exception("depth lines failed for %s", sym)
            return []

    @staticmethod
    def _level_cfg(c: dict) -> dict:
        return {"ma": list(c.get("ma") or [50, 200]), "lows": list(c.get("lows") or [20, 60]), "drawdowns": [], "momentum": [],
                "zones": True, "high": 252, "min_hold": int(c.get("min_hold", 10))}

    # ---- fast check: between two full runs, fresh prices for the stocks that sit next to a key level ----
    def _fast_cfg(self) -> dict:
        c = dict(self._base_cfg().get("fast") or {})
        return {"enabled": bool(c.get("enabled", True)), "near_atr": float(c.get("near_atr", 0.5)),
                "bar_minutes": float(c.get("bar_minutes", 45)), "backoff_minutes": float(c.get("backoff_minutes", 30))}

    def _fast_count(self, what: str, now: float | None = None) -> None:
        day = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
        stats = dict(self.store.get_meta("fast:stats", {}) or {})
        today = dict(stats.get(day) or {})
        today[what] = int(today.get(what, 0)) + 1
        stats[day] = today
        self.store.set_meta("fast:stats", {k: stats[k] for k in sorted(stats)[-7:]})

    def _fast_limited(self, now: float) -> None:
        """The quote source refused a request: no fast checks for a while (the full runs go on as before)."""
        try:
            self.store.set_meta("fast:backoff", now + self._fast_cfg()["backoff_minutes"] * 60)
            self._fast_count("limited", now)
        except Exception:
            log.exception("recording the rate limit failed")

    def _cached_brokers(self) -> None:
        """Positions as of the last broker sync, without calling any broker."""
        for a in self._adapters():
            cached = self.store.get_meta(f"broker:{a.name}")
            if cached and a.name not in self._broker:
                self._broker[a.name] = BrokerData(positions=[Position(**p) for p in cached.get("positions", [])],
                                                  cash=cached.get("cash"), net_liquidation=cached.get("net_liquidation"))

    def near_levels(self, positions: dict[str, Position] | None = None, now: float | None = None) -> dict[str, dict]:
        """Tracked stocks whose market is trading and whose last price is within ``near_atr`` x ATR(14) of a key level.

            trading:  the newest cached 15-minute bar started less than ``bar_minutes`` ago
            near:     min over the key levels K of |price - K| <= near_atr x ATR(14)

        A 10-minute move is about ATR x sqrt(10 / 390) = 0.16 ATR, so the default 0.5 ATR is three such moves:
        a stock further away than that is very unlikely to cross the level before the next full run."""
        f, c = self._fast_cfg(), self._base_cfg()
        now = now or time.time()
        kcfg = self._level_cfg(c)
        out: dict[str, dict] = {}
        for sym in self._base_symbols(positions):
            bars, intr = self._daily.get(sym), self._intraday.get(sym)
            if bars is None or len(bars) < 130 or intr is None or not len(intr):
                continue
            age = now - pd.Timestamp(intr.index[-1]).timestamp()
            if not -3600 < age <= f["bar_minutes"] * 60:
                continue
            try:
                bars = self.merge_today(sym, bars, intr)
                st = keylevels.state(sym, bars, kcfg, name=sym, live=True)
                a = float(atr(bars["high"], bars["low"], bars["close"]).iloc[-1])
            except Exception:
                log.exception("near-level check failed for %s", sym)
                continue
            if not st or not st.levels or not a > 0:
                continue
            lv = min(st.levels, key=lambda x: abs(x.value - st.price))
            dist = abs(lv.value - st.price) / a
            if dist <= f["near_atr"]:
                out[sym] = {"price": st.price, "level": lv.name, "value": lv.value, "atr": dist}
        return out

    def fast_check(self, now: float | None = None) -> dict:
        """One cheap pass between two full runs. Reads only the local cache to decide; asks the quote source for
        fresh intraday bars of the stocks next to a key level, and only then rebuilds the alerts (and mails new ones).
        Nothing is fetched when no stock is near a level, when its market is closed or after a rate limit."""
        f, c = self._fast_cfg(), self._base_cfg()
        res: dict = {"near": {}, "fetched": 0, "limited": False, "alerts": [], "snap": None}
        if not f["enabled"] or not c.get("enabled", True) or not c.get("intraday", True):
            return res
        now = now or time.time()
        if now < float(self.store.get_meta("fast:backoff", 0) or 0):
            return res
        self.watchlist.load()
        self._cached_brokers()
        positions = self.watchlist.merge_positions(self._broker_positions())
        self._warm(self._market_symbols(positions))
        near = res["near"] = self.near_levels(positions, now)
        self._fast_count("checks", now)
        if not near:
            return res
        try:
            intr = self._fetch("intraday", sorted(near))
        except RateLimited:
            self._fast_limited(now)
            res["limited"] = True
            log.warning("fast check: the quote source is rate-limiting; pausing fast checks for %.0f minutes", f["backoff_minutes"])
            return res
        except AdapterError as e:
            log.info("fast check: no quotes (%s)", e)
            return res
        self._fast_count("fetches", now)
        for s, df in intr.items():
            self._intraday[s] = df
            self.store.save_bars(s, "15m", df)
            if s in self._daily:
                try:
                    self._daily[s] = self.merge_today(s, self._daily[s], df)
                except Exception:
                    log.exception("merging today's bar failed for %s", s)
        res["fetched"] = len(intr)
        if not intr:
            return res
        idx = self._index_symbols()
        if idx:
            self._load_long(list(idx), fetch=False)
        self._load_profiles(self._base_symbols(positions), fetch=False)
        before = {a.id for a in self.store.load_alerts(include_hidden=True)}
        snap = res["snap"] = self.build_snapshot(positions)
        res["alerts"] = [a.id for a in snap.alerts if a.id not in before]
        return res

    BASE_SEVERITY = {"failed": "high", "resumed": "warn", "decline": "warn", "breakout": "warn", "lost": "warn",
                     "undercut": "info", "stopped": "info", "neckline": "info"}

    def _bases(self, snap: Snapshot, positions: dict[str, Position] | None = None) -> list[Alert]:
        """Stage of every tracked stock's base, with a journal entry and an alert for each step: left-side breaks,
        the stop, the neckline, the right-side breakout, a breakout that is lost and a base that fails."""
        c = self._base_cfg()
        if not c.get("enabled", True):
            return []
        bench = self._daily.get(self.cfg.get("app.benchmark", "SPY"))
        memo = dict(self.store.get_meta("base:memo", {}) or {})
        journal = list(self.store.get_meta("base:log", []) or [])
        n_log = len(journal)
        known = {j.get("id") for j in journal[-200:]}
        kcfg = self._level_cfg(c)
        main = next(iter(snap.indices), None)
        out: list[Alert] = []
        for sym in self._base_symbols(positions):
            bars = self._daily.get(sym)
            if bars is None or len(bars) < 130:
                continue
            v = snap.get(sym)
            ccy = v.currency if v is not None else self._currencies({}).get(sym, "USD" if "." not in sym else "")
            usd = ccy == "USD" and "." not in sym
            price = v.price if v is not None and not math.isnan(v.price) else float(bars["close"].iloc[-1])
            day = v.day_pct if v is not None and not math.isnan(v.price) else None
            common = dict(bars=bars, day_pct=day, analysis=v.analysis if v is not None else None, indices=snap.indices, vix=snap.vix,
                          index_bars=self._idx_bars.get(main), usd=usd)
            try:
                fin, live = self._finished(sym, bars)
                if fin is None or len(fin) < 130:
                    continue
                key = ("base", sym, fin.index[-1], len(fin))
                b = self._base_cache.get(key)
                if b is None:
                    if len(self._base_cache) > 400:
                        self._base_cache.clear()
                    b = self._base_cache[key] = qbase.state(fin, bench["close"] if usd and bench is not None else None, c)
            except Exception:
                log.exception("base state failed for %s", sym)
                continue
            if not b.ok:
                continue
            snap.bases[sym] = b
            lines = self._depth_lines(sym, price, b.low_date)
            snap.stock_depth[sym] = lines
            gl, gb = [], ""
            gc = dict(c.get("gap") or {})
            if gc.get("enabled", True):
                try:                                  # the latest session's open against the previous close: known from the open on
                    key = ("gap", sym, bars.index[-1], len(bars), float(bars["close"].iloc[-1]))
                    g = self._base_cache.get(key)
                    if g is None:
                        g = self._base_cache[key] = qgaps.state(bars, gc)
                    gl, gb = insight.gap_lines(g, live), insight.gap_brief(g)
                except Exception:
                    log.exception("overnight gap failed for %s", sym)
            if gl:
                snap.stock_gaps[sym] = gl
            prev = memo.get(sym)
            asof = f"{b.asof:%Y-%m-%d}"
            if prev is None:                  # first sight of this stock: log the steps of the last sessions, without alerts
                bb = bench["close"] if usd and bench is not None else None
                for k in range(min(int(c.get("backfill", 60)), len(fin) - 130), 0, -1):
                    try:
                        past = qbase.state(fin.iloc[:len(fin) - k], bb, c)
                    except Exception:
                        log.exception("base backfill failed for %s", sym)
                        break
                    if not past.ok:
                        continue
                    evs, nxt = qbase.step(prev, past)
                    for ev in evs:
                        aid = f"base:{sym}:{ev}:{past.asof:%Y%m%d}"
                        if aid not in known:
                            journal.append({"id": aid, "date": f"{past.asof:%Y-%m-%d}", "symbol": sym, "event": ev,
                                            "title": insight.tidy(insight.base_title(ev, sym)), "price": past.close, "low": past.low,
                                            "neck": None if past.neck != past.neck else past.neck, "grade": past.grade, "core": past.core,
                                            "side": qbase_side(ev), "past": True})
                            known.add(aid)
                    prev = nxt
            if prev is None or prev.get("asof") != asof:                 # one step per finished session
                evs, nxt = qbase.step(prev, b)
                for ev in evs:
                    aid = f"base:{sym}:{ev}:{b.asof:%Y%m%d}"
                    try:
                        rec = qbase.record(fin, bench["close"] if usd and bench is not None else None, c, grade=b.grade) if ev == "breakout" else None
                        title, body = insight.base_alert(sym, b, ev, prev=prev, rec=rec, price=price, depth=lines, gaps=gl, **common)
                        short = brief.base_event(sym, b, ev, insight.base_first(sym, b, ev, prev), gb)
                    except Exception:
                        log.exception("base write-up failed for %s", sym)
                        continue
                    out.append(Alert(aid, "bottoming", sym, self.BASE_SEVERITY[ev], title, body,
                                     {"event": ev, "stage": b.stage, "grade": b.grade, "core": b.core, "low": b.low, "brief": short}))
                    if aid not in known:
                        journal.append({"id": aid, "date": asof, "symbol": sym, "event": ev, "title": title, "price": b.close, "low": b.low,
                                        "neck": None if b.neck != b.neck else b.neck, "grade": b.grade, "core": b.core, "side": qbase_side(ev)})
                        known.add(aid)
                memo[sym] = nxt
            if live and not c.get("intraday", True):
                continue
            try:                                                        # key levels: left-side breaks, right-side reclaims
                key = ("lvl", sym, bars.index[-1], len(bars), float(bars["close"].iloc[-1]), live)
                st = self._base_cache.get(key)
                if st is None:
                    st = self._base_cache[key] = keylevels.state(sym, bars, kcfg, name=sym, live=live) or False
            except Exception:
                log.exception("stock levels failed for %s", sym)
                continue
            if not st:
                continue
            snap.stock_levels[sym] = st
            rng = v.analysis.range if v is not None and v.analysis is not None and v.analysis.ok else None
            for direction, hits in (("down", st.broken), ("up", st.reclaimed)):
                if not hits:
                    continue
                seen_at: set = set()                      # two rules at one price (20- and 60-day low) are one level
                hits = [x for x in hits if not (round(x.value, 4) in seen_at or seen_at.add(round(x.value, 4)))]
                top = max(x.weight for x in hits)
                sev = ("info" if top < 2 else "warn" if (direction == "up" or live or top < 3) else "high")
                aid = f"lvl:{sym}:{direction}:{st.asof:%Y%m%d}"
                try:
                    title, body = insight.stock_break(sym, st, direction, hits, b=b, hold=kcfg["min_hold"], depth=lines, rng=rng, gaps=gl, **common)
                    short = brief.stock_break(sym, st, direction, hits, b, gb)
                except Exception:
                    log.exception("stock break write-up failed for %s", sym)
                    continue
                out.append(Alert(aid, "bottoming", sym, sev, title, body,
                                 {"direction": direction, "levels": [x.key for x in hits], "price": st.price, "brief": short}))
                if aid not in known:
                    journal.append({"id": aid, "date": f"{st.asof:%Y-%m-%d}", "symbol": sym, "event": "break_" + direction, "title": title,
                                    "price": st.price, "low": b.low, "neck": None, "grade": b.grade, "core": b.core,
                                    "side": "left" if direction == "down" else "right"})
                    known.add(aid)
        if memo != (self.store.get_meta("base:memo", {}) or {}):
            self.store.set_meta("base:memo", memo)
        if len(journal) != n_log:
            journal = sorted(journal, key=lambda j: str(j.get("date")))[-400:]
            self.store.set_meta("base:log", journal)
        snap.base_log = journal
        return out

    def _follow_info(self, snap: Snapshot, sym: str, v: TickerView, plan: dict) -> dict:
        """Price, name and currency of the stock a plan's levels are written in (plan field ``follow``)."""
        follow = str(plan.get("follow") or "").upper()
        if not follow:
            return {}
        fv = snap.get(follow)
        px = fv.price if fv is not None and not math.isnan(fv.price) else None
        if px is None:
            fb = self._daily.get(follow)
            px = float(fb["close"].iloc[-1]) if fb is not None and len(fb) else None
        ref = self._references().get(sym)
        paired = ref is not None and ref["symbol"].upper() == follow
        fccy = ref["currency"] if paired else self._currencies({}).get(follow, fv.currency if fv is not None else "USD")
        r_f, r_l = self._fx_rate(fccy), self._fx_rate(v.currency)
        to_local = (ref["ratio"] if paired else 1.0) * r_f / r_l if r_f and r_l else None
        return {"follow_price": px, "follow_name": ref["name"] if paired else follow, "follow_ccy": fccy,
                "to_local": to_local}

    def _plan_alerts(self, snap: Snapshot) -> list[Alert]:
        """Status of the user's own plans; an alert when the price reaches a level they wrote down."""
        out: list[Alert] = []
        try:
            trades = self.store.load_trades(include_demo=False)
            for sym, plan in plans.load().items():
                v = snap.get(sym)
                if v is None:
                    continue
                st = plans.status(sym, plan, price=v.price, weight_pct=v.weight * 100, qty=v.qty, trades=trades,
                                  ccy=v.currency, last_close=self._final_close(str(plan.get("follow") or sym).upper()),
                                  **self._follow_info(snap, sym, v, plan))
                snap.plans.append(st)
                sf = rec = None
                tag = ""
                if self.cfg.get("alerts.stop_fall.require_for_buy", True) and st.buy_levels:
                    sf, rec, tag = self._buy_gate(sym, st)
                if st.steps_reached:                    # the user's rule: once the fall has stopped, pause the staged trim
                    try:
                        who = st.follow or sym
                        sp, sp_rec = self._stopfall(who, self._daily.get(who), record=True)
                        if sp.ok and sp.formed:
                            body = L(f"{who} 的止跌形态已成立（这一轮低点 {plans.fmt_px(sp.low)}，{sp.low_date:%m-%d}）。你在计划里写的是：止跌形态成立时暂停分步减仓、重新评估。"
                                     f"已到过的减仓价：{' / '.join(plans.fmt(x) for x, _ in st.steps_reached)}。",
                                     f"The stop-falling pattern is formed on {who} (low of this leg {plans.fmt_px(sp.low)}, {sp.low_date:%m-%d}). Your plan says: when the pattern "
                                     f"is formed, pause the staged trim and reassess. Steps already reached: {' / '.join(plans.fmt(x) for x, _ in st.steps_reached)}.")
                            body += "\n" + insight.tidy("\n".join([insight.head("止跌形态", "The stop-falling pattern")] + insight.stopfall_lines(sp, sp_rec)))
                            out.append(Alert(f"plan:{sym}:pause:{sp.low_date:%Y%m%d}", "plan_level", sym, "warn",
                                             L(f"止跌形态成立，按你的计划暂停减仓：{sym}", f"Stop-falling pattern formed; your plan says pause the trim: {sym}"),
                                             body + L("\n规则是你自己在计划里写的；程序只负责提醒，不会下单。",
                                                      "\nThe rule is one you wrote in your plan; the program only reminds you and never places orders."),
                                             {"key": "pause", "level": sp.low, "brief": [
                                                 L(f"{who} 止跌形态成立（低点 {plans.fmt_px(sp.low)}，{sp.low_date:%m-%d}）", f"Stop-falling pattern on {who} (low {plans.fmt_px(sp.low)}, {sp.low_date:%m-%d})"),
                                                 L("你的规则：止跌形态成立时暂停分步减仓、重新评估", "Your rule: pause the staged trim and reassess when the pattern forms"),
                                                 L(f"作废位：收盘跌破 {plans.fmt_px(sp.low)}", f"Void below {plans.fmt_px(sp.low)}")]}))
                    except Exception:
                        log.exception("plan pause check failed for %s", sym)
                for key, level, title, text in st.events:
                    try:
                        text = self._plan_text(snap, sym, st, key, level, text, sf if key == "buy" else None, rec)
                    except Exception:
                        log.exception("plan write-up failed for %s", sym)
                    out.append(Alert(f"plan:{sym}:{key}:{level:.10g}" + (tag if key == "buy" else ""), "plan_level", sym,
                                     "high" if key in ("exit", "step") else "warn", title,
                                     text + L("\n价位是你自己在计划里写的；程序只负责提醒，不会下单。",
                                              "\nThe levels are ones you wrote in your plan; the program only reminds you and never places orders."),
                                     {"key": key, "level": level, "brief": brief.plan(key, level, st, text)}))
        except Exception:
            log.exception("plans failed")
        return out

    def _final_close(self, sym: str, now: pd.Timestamp | None = None) -> tuple | None:
        """(close, date) of the last finished session of ``sym``: today's bar only counts once its market has closed."""
        bars = self._daily.get(sym)
        if bars is None or not len(bars):
            return None
        now = now if now is not None else pd.Timestamp.now(tz="UTC").tz_localize(None)
        hours = 7.0 if sym.endswith((".KS", ".KQ", ".T", ".HK", ".SS", ".SZ", ".TW")) else 17.0 if "." in sym else 21.5    # UTC, with a margin
        last = bars.index[-1]
        k = -1 if now >= last + pd.Timedelta(hours=hours) else -2
        if len(bars) < -k:
            return None
        return float(bars["close"].iloc[k]), bars.index[k]

    def _stopfall(self, sym: str, bars: pd.DataFrame | None, long: pd.DataFrame | None = None, record: bool = False):
        """(stop-falling pattern on the latest bar, the record of the same signal in this series or None)."""
        if bars is None or len(bars) < 60:
            return stopfall.StopFall(), None
        p = dict(self.cfg.get("alerts.stop_fall", {}) or {})
        key = (sym, bars.index[-1], len(bars), float(bars["close"].iloc[-1]))
        hit = self._sf_cache.get(key)
        if hit is None or (record and hit[1] is None and hit[0].formed):
            st = hit[0] if hit is not None else stopfall.state(bars, p)
            rec = None
            if record and st.formed:
                try:
                    rec = stopfall.record(keylevels.join(long, bars) if long is not None else bars, p)
                except Exception:
                    log.exception("stop-fall record failed for %s", sym)
            if len(self._sf_cache) > 300:
                self._sf_cache.clear()
            hit = self._sf_cache[key] = (st, rec)
        return hit

    def _buy_gate(self, sym: str, st) -> tuple:
        """A buy level is only announced once the fall has stopped: replaces the plan's "level reached" events for
        purchases by "level reached and stop-falling pattern formed", or by a note that it is still waited for."""
        who = st.follow or sym
        sf, rec = self._stopfall(who, self._daily.get(who), record=True)
        px = st.check_price
        events = [e for e in st.events if e[0] != "buy"]
        if px != px or not sf.ok:
            st.events = events
            if px == px and st.buy_reached:
                st.flags.append(("info", L("已到买入价位，但数据不足以判断止跌形态，暂不提醒。",
                                           "A buy level is reached, but there is not enough data to judge the stop-falling pattern; no alert yet.")))
            return sf, rec, ""
        unit = f" {st.level_ccy}" if st.follow and st.level_ccy else ""
        hit = [x for x in st.buy_levels if px <= x or (sf.low <= x and px <= x + 2 * sf.atr)]      # touched by this leg
        if hit and sf.formed:
            for x in hit:
                events.append(("buy", x,
                               L(f"买入价位出现止跌形态：{sym}" + (f"（按 {st.follow}）" if st.follow else ""),
                                 f"Stop-falling pattern at your buy level: {sym}" + (f" (by {st.follow})" if st.follow else "")),
                               L(f"{who} 现价 {plans.fmt_px(px)}{unit}，这一轮下跌的低点 {plans.fmt_px(sf.low)}（{sf.low_date:%m-%d}）到过你在计划里写下的买入价位 "
                                 f"{plans.fmt(x)}，并且止跌形态已成立。这只是提醒你的计划到了这一步，是否买、买多少由你决定。",
                                 f"{who} is at {plans.fmt_px(px)}{unit}; the low of this decline, {plans.fmt_px(sf.low)} ({sf.low_date:%m-%d}), reached the buy level "
                                 f"{plans.fmt(x)} written in your plan, and the stop-falling pattern is formed. This only reminds you that your plan has reached "
                                 "this step; whether to buy and how much is up to you.")))
        elif hit:
            lack = L("；", "; ").join(sf.missing)
            st.flags.append(("info", L(f"已到买入价位 {' / '.join(plans.fmt(x) for x in hit)}，但止跌形态还没有成立，暂不提醒。还缺：{lack}",
                                       f"Buy level {' / '.join(plans.fmt(x) for x in hit)} is reached, but the stop-falling pattern is not formed, so no alert yet. "
                                       f"Still missing: {lack}")))
        st.events = events
        return sf, rec, f":{sf.low_date:%Y%m%d}" if sf.low_date is not None else ""

    def _range_alerts(self, snap: Snapshot) -> list[Alert]:
        """The top of a trading range reached (sell-zone reminder); the bottom only with a stop-falling pattern."""
        c = dict(self.cfg.get("alerts.range", {}) or {})
        if not c.get("enabled", True):
            return []
        rp = {k: v for k, v in (self.cfg.get("quant.range", {}) or {}).items() if k != "enabled"}
        main = next(iter(snap.indices), None)
        plan_of = {p.symbol: p for p in snap.plans}
        out: list[Alert] = []
        for v in snap.tickers:
            a = v.analysis
            rg = a.range if a is not None and a.ok else None
            if rg is None or rg.status not in ("sell", "buy") or v.bars is None or math.isnan(v.price):
                continue
            edge = rg.status
            sf = rec_sf = None
            if edge == "buy":
                sf, rec_sf = self._stopfall(v.symbol, v.bars, record=True)
                if not (sf.ok and sf.formed):
                    continue                        # at the bottom of the range but still falling: nothing yet
                anchor = f"{sf.low_date:%Y%m%d}"
            else:
                if not c.get("sell", True):
                    continue
                last = self.store.get_meta(f"range:{v.symbol}:sell", None)      # one reminder per visit to the zone
                if isinstance(last, dict) and time.time() - float(last.get("at", 0)) < float(c.get("repeat_days", 7)) * 86400:
                    anchor = str(last.get("id"))
                else:
                    anchor = f"{v.bars.index[-1]:%Y%m%d}"
                    self.store.set_meta(f"range:{v.symbol}:sell", {"id": anchor, "at": time.time()})
            try:
                key = ("edge", v.symbol, v.bars.index[-1], len(v.bars), edge)
                if key not in self._sf_cache:
                    self._sf_cache[key] = (rt.edge_record(v.bars, rp, edge), None)
                title, body = insight.range_alert(
                    v.symbol, rg, edge, bars=v.bars, price=v.price, day_pct=v.day_pct, analysis=a, rec=self._sf_cache[key][0],
                    sf=sf, sf_rec=rec_sf, plan=plan_of.get(v.symbol), indices=snap.indices, vix=snap.vix,
                    index_bars=self._idx_bars.get(main), usd=v.currency == "USD")
            except Exception:
                log.exception("range write-up failed for %s", v.symbol)
                continue
            out.append(Alert(f"range:{v.symbol}:{edge}:{anchor}", "range", v.symbol, "warn", title, body,
                             {"edge": edge, "support": rg.support, "resistance": rg.resistance,
                              "brief": brief.range_edge(v.symbol, rg, edge, v.price, self._sf_cache[key][0])}))
        return out

    def _plan_text(self, snap: Snapshot, sym: str, st, key: str, level: float, text: str, stop=None, stop_rec=None) -> str:
        """The analysis under a plan-level alert, for the stock whose price the levels are written in."""
        who = st.follow or sym
        w = snap.get(who)
        bars = self._daily.get(who)
        day = None
        if w is not None and not math.isnan(w.price):
            day = w.day_pct
        elif bars is not None and len(bars) >= 2:
            day = (float(bars["close"].iloc[-1]) / float(bars["close"].iloc[-2]) - 1) * 100
        main = next(iter(snap.indices), None)
        flows = [i for i in (self._flow.items if self._flow.ts else []) if who in i.tickers or sym in i.tickers]
        ccy = (w.currency if w is not None else st.level_ccy) or "USD"
        return insight.plan_body(text, st, key, level, symbol=who, bars=bars, price=st.check_price, day_pct=day,
                                 analysis=w.analysis if w is not None else None, indices=snap.indices, vix=snap.vix,
                                 index_bars=self._idx_bars.get(main), bottom=snap.bottoms.get(who), flows=flows,
                                 usd=ccy == "USD", stop=stop, stop_rec=stop_rec)

    # ------------------------------------------------------------------ market indices and their key levels
    def _index_cfg(self) -> dict:
        return dict(self.cfg.get("alerts.index_levels", {}) or {})

    def _index_symbols(self) -> dict[str, str]:
        """symbol -> display name of the indices whose key levels are watched."""
        c = self._index_cfg()
        if not c.get("enabled", True):
            return {}
        raw = c.get("symbols") or keylevels.SYMBOLS
        items = raw.items() if isinstance(raw, dict) else ((s, None) for s in raw)
        return {str(s): str(n) if n else keylevels.NAMES.get(str(s), str(s)) for s, n in items}

    def _load_long(self, symbols: list[str], fetch: bool = True) -> None:
        """Decades of daily bars for the indices, for the record of earlier breaks; refreshed once a day."""
        for s in symbols:
            if s not in self._long:
                df = self.store.load_bars(s, "1d_long")
                if not df.empty:
                    self._long[s] = df
        now = time.time()
        age = self.store.meta_age("index:long_at")
        fresh = age is not None and age < 20 * 3600
        if (fresh and all(s in self._long for s in symbols)) or not fetch or now < self._backoff_until or now - self._long_try < 600:
            return
        self._long_try = now
        try:
            for s, df in self.market.history(symbols, "max").items():
                self._long[s] = df
                self.store.save_bars(s, "1d_long", df)
            self.store.set_meta("index:long_at", now)
        except AdapterError as e:
            log.warning("index history: %s", e)

    def _merged_index_bars(self, sym: str) -> tuple[pd.DataFrame | None, bool]:
        """(daily bars ending with the current session, is that session still open)."""
        daily = self._daily.get(sym)
        if daily is None or len(daily) < 130:
            return None, False
        intr = self._intraday.get(sym)
        if intr is None or not len(intr):
            return daily, False
        live = keylevels.session_live(intr.index[-1])
        idx = intr.index.tz_localize("UTC").tz_convert("America/New_York")
        day = idx[-1].date()
        today = intr[idx.date == day]
        stamp = pd.Timestamp(day)
        row = {"open": float(today["open"].iloc[0]), "high": float(today["high"].max()), "low": float(today["low"].min()),
               "close": float(today["close"].iloc[-1]), "volume": float(today["volume"].sum())}
        if stamp > daily.index[-1]:
            daily = pd.concat([daily, pd.DataFrame([row], index=[stamp])])
        elif stamp == daily.index[-1]:         # quotes are fetched every cycle, daily bars far less often
            daily = daily.copy()
            daily.loc[stamp, ["high", "low", "close", "volume"]] = [
                max(row["high"], float(daily["high"].iloc[-1])), min(row["low"], float(daily["low"].iloc[-1])),
                row["close"], max(row["volume"], float(daily["volume"].iloc[-1]))]
        return daily, live

    def _index_states(self, snap: Snapshot) -> None:
        c = self._index_cfg()
        levels = c.get("levels") or {}
        self._idx_bars, self._books = {}, {}
        names = self._index_symbols()
        if names and self.cfg.get("playbook.enabled", True):
            try:
                playbook.ensure_template(list(names))          # empty entries only: the actions are the user's to write
                self._book = playbook.load()
            except Exception:
                log.exception("playbook file")
                self._book = {}
        else:
            self._book = {}
        for sym, name in names.items():
            try:
                bars, live = self._merged_index_bars(sym)
                if bars is None:
                    continue
                st = keylevels.state(sym, bars, self._rung_cfg(c, sym), name=name, live=live, user_levels=levels.get(sym) or (),
                                     long=self._long.get(sym))
                if st is not None:
                    snap.indices[sym] = st
                    self._idx_bars[sym] = bars
            except Exception:
                log.exception("index levels failed for %s", sym)
        if self._book:
            try:
                first = playbook.build(snap.indices, {s: self._study(s) for s in snap.indices}, self._book)
                self._books = {ib.symbol: ib for ib in first.indices}
            except Exception:
                log.exception("playbook rungs failed")
        vd = self._daily.get("^VIX")
        if snap.indices and vd is not None and len(vd) >= 2:
            px, prev, _ = self._session_stats(self._intraday.get("^VIX"), vd)
            if not math.isnan(px) and not math.isnan(prev) and prev:
                snap.vix = {"price": px, "chg": px - prev, "pct": (px / prev - 1) * 100}

    def _rung_cfg(self, c: dict, sym: str) -> dict:
        """The key-level settings with the rungs of the user's playbook added to the drawdown lines."""
        mine = [float(r) for r in (self._book.get(sym) or {})]
        if not mine:
            return c
        base = [float(x) for x in keylevels.params(c)["drawdowns"]]
        return {**c, "drawdowns": sorted(set(base) | set(mine))}

    def _study(self, sym: str) -> scenario.Study:
        """What followed each drawdown rung in the index's own history (computed once per day of data)."""
        long, bars = self._long.get(sym), self._idx_bars.get(sym)
        if bars is None:
            return scenario.Study()
        full = keylevels.join(long, bars)
        key = (len(full), full.index[-1], float(full["close"].iloc[-1]))
        hit = self._studies.get(sym)
        if hit is None or hit[0] != key:
            c = full["close"].astype(float)
            hit = self._studies[sym] = (key, scenario.study(c[c.index >= "1950-01-01"]))
        return hit[1]

    def _playbook(self, snap: Snapshot) -> None:
        if not self._book or not snap.indices:
            return
        lines: dict[str, dict] = {}
        for p in snap.plans:
            if p.follow:
                continue                               # those levels are written in another stock's prices
            row = {}
            if p.exit_below:
                row[L("底线价", "bottom line")] = p.exit_below
            for x in p.buy_levels:
                row[L(f"买入价位 {plans.fmt(x)}", f"buy level {plans.fmt(x)}")] = x
            if row:
                lines[p.symbol] = row
        for v in snap.tickers:
            if v.plan.get("stop"):
                lines.setdefault(v.symbol, {})[L("止损价", "stop")] = float(v.plan["stop"])
        main = next(iter(snap.indices))
        try:
            snap.playbook = playbook.build(snap.indices, {s: self._study(s) for s in snap.indices}, self._book,
                                           snap.tickers, self._idx_bars.get(main), lines)
        except Exception:
            log.exception("playbook failed")

    def _index_alerts(self, snap: Snapshot) -> list[Alert]:
        """An alert when an index breaks a key level on its latest bar: intraday first, then once more when the
        close confirms it. Breaks of the previous sessions that still stand are listed in the text as context."""
        c = self._index_cfg()
        levels = c.get("levels") or {}
        hold = int(keylevels.params(c)["min_hold"])
        out: list[Alert] = []
        for sym, now in snap.indices.items():
            bars = self._idx_bars[sym]
            for k in range(int(c.get("lookback_days", 5)), 0, -1):
                key = (sym, bars.index[-1 - k])
                if key not in self._idx_past:
                    try:
                        self._idx_past[key] = keylevels.state(sym, bars.iloc[:-k], c, name=now.name, long=self._long.get(sym),
                                                              user_levels=levels.get(sym) or ())
                    except Exception:
                        log.exception("index levels failed for %s", sym)
                        self._idx_past[key] = None
                past = self._idx_past[key]
                for x in (past.broken if past is not None else []):
                    cur = now.level(x.key)
                    ref = cur.value if cur is not None and x.kind == "ma" else x.value
                    if x.weight >= 2 and now.price < ref:
                        now.recent.append((past.asof, x))
            if len(self._idx_past) > 200:
                self._idx_past.clear()
            if c.get("stop_fall", True) and (now.inforce is not None or now.ind.get("dd", 0) <= -float(c.get("stop_fall_min_drawdown", 5))):
                try:                                # it had broken down or fallen: say so when the fall has stopped
                    sf, rec = self._stopfall(sym, bars, self._long.get(sym), record=True)
                    if sf.ok and sf.formed and sf.formed_on is not None and (now.asof - sf.formed_on).days <= 7:
                        title, body = insight.index_stop_alert(now, sf, rec, others=snap.indices, vix=snap.vix)
                        out.append(Alert(f"idx:{sym}:stop:{sf.low_date:%Y%m%d}", "index_level", sym, "warn", title, body,
                                         {"direction": "stop", "low": sf.low, "price": now.price, "brief": brief.index_stop(now, sf, snap.vix)}))
                except Exception:
                    log.exception("index stop-fall failed for %s", sym)
            for direction, hits in (("down", now.broken), ("up", now.reclaimed)):
                if not hits or (direction == "up" and not c.get("up", True)) or not c.get("break_alerts", True):
                    continue
                top = hits[0]
                try:
                    mine = []
                    ib = self._books.get(sym)
                    if direction == "down" and ib is not None:
                        for x in hits:
                            if x.kind == "dd":
                                mine += playbook.rung_lines(ib, x.n)
                    title, body = insight.index_alert(now, direction, hits, others=snap.indices, vix=snap.vix,
                                                      views=snap.tickers, index_bars=bars, hold=hold, playbook=mine)
                    said = next((x.split("：", 1)[-1].split(": ", 1)[-1] for x in mine if "你在预案里写的是" in x or "your playbook says" in x), "")
                    short = brief.index_down(now, direction, hits, snap.vix, said, depth.line(self._depth) if sym == "^GSPC" else "")
                except Exception:
                    log.exception("index write-up failed for %s", sym)
                    continue
                major = top.weight >= 2
                sev = ("info" if direction == "up" else ("warn" if major else "info") if now.live
                       else ("high" if major else "warn"))
                out.append(Alert(f"idx:{sym}:{direction}:{now.asof:%Y%m%d}:" + (f"live:{top.key}" if now.live else "close"),
                                 "index_level", sym, sev, title, body,
                                 {"levels": [x.key for x in hits], "price": now.price, "direction": direction, "brief": short}))
        return out

    def mail_role_ok(self) -> bool:
        """Only one machine sends mail: the desktop ("local") or the always-on runner ("remote")."""
        want = str(self.cfg.get("notify.email.send_from", "local") or "local")
        return want == os.environ.get("STOCKDESK_ROLE", "local")

    def _email(self, snap: Snapshot) -> None:
        """Mail new alerts of the kinds the user opted into (each alert at most once)."""
        s = notify.settings(self.cfg.get("notify.email", {}))
        if not s["enabled"]:
            self._status.pop("email", None)
            return
        if not self.mail_role_ok():
            if os.environ.get("STOCKDESK_ROLE", "local") == "remote":
                msg = L("邮件提醒：目前由桌面电脑发送（在桌面电脑上运行 scripts/push_secrets.py 后改由本机发）",
                        "E-mail alerts: currently sent by the desktop computer (run scripts/push_secrets.py on the desktop to send from this machine instead)")
            else:
                other = self.cfg.get('remote.host', '') or L('另一台机器', 'another machine')
                msg = L(f"邮件提醒：由 {other} 发送（这台电脑不发，避免重复）",
                        f"E-mail alerts: sent by {other} (not by this computer, to avoid duplicates)")
            self._status["email"] = ("ok", msg)
            snap.sources = dict(self._status)
            return
        sent = set(self.store.get_meta("email:sent", []) or [])
        todo = [a for a in snap.alerts if a.kind in s["kinds"] and a.id not in sent and not a.demo]
        fs = flow.settings(self.cfg.get("flow", {}) or {})          # scan hits: only the strongest, a few per day
        day = time.strftime("%Y%m%d")
        quota = self.store.get_meta("email:flow_quota", {}) or {}
        left = max(0, int(fs["max_emails_per_day"]) - int(quota.get(day, 0)))
        ranks = {"info": 0, "warn": 1, "high": 2}
        flows = [a for a in todo if a.kind == "flow" and ranks.get(a.severity, 0) >= ranks.get(fs["email_min_severity"], 2)][:left]
        idx_min = ranks.get(str(self.cfg.get("alerts.index_levels.email_min_severity", "warn")), 1)
        cg_min = ranks.get(str(self.cfg.get("congress.email_min_severity", "warn")), 1)
        cg_left = max(0, int(self.cfg.get("congress.max_emails_per_day", 6)) - int(quota.get(f"cg{day}", 0)))
        cgs = [a for a in todo if a.kind == "congress" and ranks.get(a.severity, 0) >= cg_min][:cg_left]
        fd_min = ranks.get(str(self.cfg.get("funds.email_min_severity", "warn")), 1)
        bs_min = ranks.get(str(self.cfg.get("alerts.base.email_min_severity", "warn")), 1)
        pm_min = ranks.get(str(self._pm_cfg()["email_min_severity"]), 1)
        todo = [a for a in todo if a.kind not in ("flow", "congress") and not (a.kind == "funds" and ranks.get(a.severity, 0) < fd_min)
                and not (a.kind == "bottoming" and ranks.get(a.severity, 0) < bs_min)
                and not (a.kind == "odds" and ranks.get(a.severity, 0) < pm_min)
                and not (a.kind == "index_level" and ranks.get(a.severity, 0) < idx_min)] + flows + cgs
        if not todo:
            self._status.setdefault("email", ("ok", L(f"邮件提醒：已开启（发往 {s['to']}）", f"E-mail alerts: on (sending to {s['to']})")))
            return
        try:
            notify.send(s, *notify.alert_mail(todo, bool(self.cfg.get("notify.email.details", False))))
            self.store.set_meta("email:sent", sorted(sent | {a.id for a in todo})[-500:])
            if flows or cgs:
                self.store.set_meta("email:flow_quota", {day: int(quota.get(day, 0)) + len(flows),
                                                         f"cg{day}": int(quota.get(f"cg{day}", 0)) + len(cgs)})
            self._status["email"] = ("ok", L(f"邮件提醒：已发送 {len(todo)} 条到 {s['to']}", f"E-mail alerts: sent {len(todo)} to {s['to']}"))
        except notify.NotifyError as e:
            self._status["email"] = ("error", L(f"邮件提醒：{e}", f"E-mail alerts: {e}"))
            log.warning("email notification failed: %s", e)
        snap.sources = dict(self._status)

    def _behaviour(self, snap: Snapshot, positions: dict[str, Position], prices: dict[str, float]) -> None:
        b = dict(self.cfg.get("behavior", {}) or {})
        if not b.get("enabled", True):
            return
        trades = self.store.load_trades()
        real = [t for t in trades if not t.demo]
        if not real and b.get("demo_sample_trades", True) and snap.mode == L("演示", "Demo"):
            if not trades and self._daily:
                demo = make_demo_trades(self._daily, self.watchlist.symbols(), int(b.get("runup_days", 5)))
                self.store.upsert_trades(demo)
                trades = self.store.load_trades()
        elif real and len(real) != len(trades):
            self.store.delete_demo_trades()
            trades = real
        snap.n_trades, snap.demo_trades = len(trades), bool(trades) and all(t.demo for t in trades)
        snap.trades = trades
        th = {**b, "max_position_pct": self.cfg.get("quant.max_position_pct", 25.0),
              "risk_per_trade_pct": self.cfg.get("quant.risk_per_trade_pct", 1.0),
              "atr_stop_mult": self.cfg.get("quant.atr_stop_mult", 2.0)}
        plans = {v.symbol: v.plan for v in snap.tickers}
        try:
            found = detectors.detect(trades, self._daily, positions, prices, plans, self.store.load_wl_events(),
                                     th, snap.equity, fx={v.symbol: v.fx for v in snap.tickers})
        except Exception:
            log.exception("behaviour detection failed")
            found = []
        found = list(found) + list(getattr(self, "_extra_alerts", []))
        self.store.add_alerts(found)
        # conditions that no longer hold (e.g. oversize fixed) disappear from the panel
        live_ids = {a.id for a in found}
        visible = [a for a in self.store.load_alerts()
                   if a.id in live_ids or a.kind in ("chase", "panic", "revenge", "avg_down", "fomo_watch", "bottoming")]
        snap.alerts = visible
        snap.new_alerts = [a for a in visible if not a.notified]
        self.store.mark_notified([a.id for a in snap.new_alerts])

    # ------------------------------------------------------------------ user actions
    def add_symbol(self, raw: str) -> str | None:
        item = self.watchlist.add(raw)
        if not item:
            return None
        self.store.add_wl_event(item.symbol, "add")
        return item.symbol

    def remove_symbol(self, symbol: str) -> None:
        if self.watchlist.remove(symbol):
            self.store.add_wl_event(symbol, "remove")

    def set_plan(self, symbol: str, stop: float | None, target: float | None, max_pct: float | None) -> None:
        item = self.watchlist.get(symbol)
        if item and item.auto:           # make an auto-added broker holding a real watchlist entry
            item.auto = False
        self.watchlist.update(symbol, stop=stop, target=target, max_pct=max_pct)

    def pretrade(self, symbol: str, side: str, qty: float, price: float | None) -> tuple[list[detectors.Check], float]:
        bars = self._daily.get(symbol)
        if bars is None:
            try:
                bars = self.market.history([symbol], self.cfg.get("app.history_period", "5y")).get(symbol)
                if bars is not None:
                    self._daily[symbol] = bars
            except AdapterError:
                bars = None
        snap = self.snapshot
        prices = {v.symbol: v.price for v in snap.tickers if not math.isnan(v.price)}
        px = price or prices.get(symbol) or (float(bars["close"].iloc[-1]) if bars is not None and len(bars) else 0.0)
        positions = {v.symbol: Position(v.symbol, v.qty, v.avg_cost, v.source) for v in snap.tickers if v.qty}
        item = self.watchlist.get(symbol)
        plan = {"stop": item.stop, "target": item.target, "max_pct": item.max_pct} if item else {}
        b = dict(self.cfg.get("behavior", {}) or {})
        th = {**b, "max_position_pct": self.cfg.get("quant.max_position_pct", 25.0),
              "risk_per_trade_pct": self.cfg.get("quant.risk_per_trade_pct", 1.0),
              "atr_stop_mult": self.cfg.get("quant.atr_stop_mult", 2.0)}
        checks = detectors.pretrade_check(symbol, side, qty, px, bars, self.store.load_trades(), positions,
                                          prices, plan, th, snap.equity if snap.equity_known else 0.0)
        return checks, px
