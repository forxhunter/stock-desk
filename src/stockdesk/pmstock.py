"""Polymarket bets on the watched stocks themselves: a daily record of the odds, and large bets (read-only).

Polymarket lists markets on single stocks: daily "Up or Down", weekly and monthly closing ranges, price
levels to be hit, market capitalisation at year end. Each carries the stock's ticker as a tag, so the
markets of one stock are ``GET https://gamma-api.polymarket.com/events?tag_slug=<ticker>&closed=false``
(public, no key). Trades come from the public Data API v2: ``/v2/trades?condition=<id,...>`` (up to 20
markets per request), each with the wallet, side, outcome, size (shares) and price (0-1, the implied
probability); the amount in USDC is size x price.

These markets are small: in 2026-12 the daily Up or Down market of a large stock traded tens to a few
thousand dollars a day, the year-end market-cap market of the largest one about a million in all. That is
why the general scan in flow.py (single trades of $10,000 and more across all of Polymarket) never sees
them, and why "large" here is relative to the market:

  bet  = the trades of one wallet on one side of one outcome of one market inside ``window_hours``
  big  when its amount >= max(``big_usd``, ``share_pct`` % of the market's 24-hour volume)
  warn when it is also >= ``warn_usd``; a buy at a price above ``extreme_price`` (cashing in a near
       certain outcome) is left out

Record: every scan keeps the probability of the first outcome of each market, one entry per market per
day (the latest of the day), for ``keep_days`` days.

Prediction markets are bets, thin ones are easy to move with little money, and they are not a forecast.
Nothing here trades: the program reads public quotes only.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from urllib.parse import quote

from .adapters.base import AdapterError, HttpGet, get_json, http_get
from .i18n import L

GAMMA = "https://gamma-api.polymarket.com"
DATA = "https://data-api.polymarket.com/v2"

DEFAULTS = {"enabled": True, "scan_minutes": 15, "window_hours": 24, "big_usd": 1000.0, "share_pct": 10.0,
            "warn_usd": 5000.0, "extreme_price": 0.95, "keep_days": 90, "max_pages": 4, "email_min_severity": "warn"}

KINDS = (("up-or-down", L("当日涨跌", "Up or down")), ("hit-price", L("触及价位", "Price hit")),
         ("multi-strikes", L("收盘区间", "Close range")), ("market-cap", L("市值", "Market cap")))


def settings(cfg: dict | None) -> dict:
    return {**DEFAULTS, **{k: v for k, v in (cfg or {}).items() if v is not None}}


def _f(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _jlist(v) -> list:
    if isinstance(v, list):
        return v
    try:
        x = json.loads(v or "[]")
        return x if isinstance(x, list) else []
    except (TypeError, ValueError):
        return []


@dataclass
class Market:
    symbol: str
    cid: str
    question: str
    event: str                      # event slug, for the link
    title: str
    kind: str                       # one of KINDS' keys, or ""
    outcomes: list[str]
    prob: float                     # price of the first outcome
    volume: float
    volume_24h: float
    end: str                        # ISO date
    token: str = ""                 # first outcome's token, for the price history

    @property
    def url(self) -> str:
        return f"https://polymarket.com/event/{self.event}"


@dataclass
class Bet:
    symbol: str
    cid: str
    question: str
    event: str
    wallet: str
    name: str
    side: str                       # BUY | SELL
    outcome: str
    usd: float
    shares: float
    price: float                    # average price paid / received
    first: int                      # unix seconds
    last: int
    trades: int
    threshold: float
    severity: str = "info"
    end: str = ""
    volume_24h: float = 0.0

    @property
    def id(self) -> str:
        return f"odds:bet:{self.cid[:18]}:{self.wallet[:12]}:{self.side}:{self.outcome}:{time.strftime('%Y%m%d', time.gmtime(self.first))}"


def _kind(tags: list[str], title: str) -> str:
    for k, _ in KINDS:
        if k in tags:
            return k
    t = title.lower()
    return "market-cap" if "market cap" in t else ""


def fetch_markets(symbol: str, getter: HttpGet = http_get) -> list[Market]:
    """Open markets tagged with the ticker (limit 50: larger pages are only served compressed)."""
    events = get_json(getter, f"{GAMMA}/events?tag_slug={quote(symbol.lower())}&closed=false&limit=50")
    out = []
    for e in events if isinstance(events, list) else []:
        tags = [str(t.get("slug") or "") for t in e.get("tags") or [] if isinstance(t, dict)]
        if symbol.lower() not in tags:
            continue
        for m in e.get("markets") or []:
            if m.get("closed") or not m.get("conditionId"):
                continue
            outs, px, toks = _jlist(m.get("outcomes")), _jlist(m.get("outcomePrices")), _jlist(m.get("clobTokenIds"))
            if not outs or not px:
                continue
            out.append(Market(symbol, str(m["conditionId"]), str(m.get("question") or "").strip(), str(e.get("slug") or ""),
                              str(e.get("title") or "").strip(), _kind(tags, str(e.get("title") or "")), [str(o) for o in outs],
                              _f(px[0]),
                              _f(m.get("volumeNum", m.get("volume"))), _f(m.get("volume24hr")),
                              str(m.get("endDateIso") or (m.get("endDate") or "")[:10]), str(toks[0]) if toks else ""))
    return out


def fetch_trades(cids: list[str], since: int, getter: HttpGet = http_get, max_pages: int = 4) -> list[dict]:
    """Trades on these markets (at most 20 per request) from ``since`` (unix seconds) on, newest first."""
    rows: list[dict] = []
    for i in range(0, len(cids), 20):
        url0 = f"{DATA}/trades?condition={','.join(cids[i:i + 20])}&limit=500"
        cursor = None
        for _ in range(max_pages):
            d = get_json(getter, url0 + (f"&cursor={quote(cursor)}" if cursor else ""))
            page = (d or {}).get("data") or [] if isinstance(d, dict) else []
            rows += [t for t in page if int(_f(t.get("timestamp"))) >= since]
            cursor = ((d or {}).get("pagination") or {}).get("next_cursor") if isinstance(d, dict) else None
            if not page or not cursor or int(_f(page[-1].get("timestamp"))) < since:
                break
    return rows


def bets(trades: list[dict], markets: dict[str, Market], cfg: dict | None = None) -> list[Bet]:
    """Large bets: one wallet, one side of one outcome of one market, inside the window."""
    s = settings(cfg)
    groups: dict[tuple, list[dict]] = {}
    for t in trades:
        cid = str(t.get("condition_id") or "")
        price = _f(t.get("price"))
        if cid not in markets or price <= 0:
            continue
        side = str(t.get("side") or "").upper()
        if side == "BUY" and price > float(s["extreme_price"]):
            continue
        key = (cid, str(t.get("proxy_wallet") or ""), side, str(t.get("outcome") or ""))
        groups.setdefault(key, []).append(t)
    out = []
    for (cid, wallet, side, outcome), ts in groups.items():
        m = markets[cid]
        usd = sum(_f(t.get("size")) * _f(t.get("price")) for t in ts)
        shares = sum(_f(t.get("size")) for t in ts)
        thr = max(float(s["big_usd"]), float(s["share_pct"]) / 100.0 * m.volume_24h)
        if usd < thr:
            continue
        stamps = [int(_f(t.get("timestamp"))) for t in ts]
        name = str(ts[0].get("pseudonym") or ts[0].get("name") or "")
        out.append(Bet(m.symbol, cid, m.question, m.event, wallet, name if not name.startswith("0x") else "", side, outcome,
                       usd, shares, usd / shares if shares else 0.0, min(stamps), max(stamps), len(ts), thr,
                       "warn" if usd >= float(s["warn_usd"]) else "info", m.end, m.volume_24h))
    return sorted(out, key=lambda b: -b.usd)


def record(log: dict, markets: list[Market], day: str, keep_days: int = 90) -> dict:
    """``log``: {day: {cid: [symbol, question, prob, volume]}}; today's entry is replaced, old days dropped."""
    log = dict(log or {})
    log[day] = {m.cid: [m.symbol, m.question, round(m.prob, 4), round(m.volume)] for m in markets}
    for d in sorted(log)[:-keep_days]:
        log.pop(d, None)
    return log


def history(log: dict, cid: str) -> list[tuple[str, float]]:
    return [(d, v[cid][2]) for d, v in sorted((log or {}).items()) if cid in v]


def summary(markets: list[Market], today: str | None = None) -> dict[str, dict]:
    """Per stock: the nearest daily Up-or-Down market not yet past its end date, and the totals."""
    today = today or time.strftime("%Y-%m-%d")
    out: dict[str, dict] = {}
    for m in markets:
        s = out.setdefault(m.symbol, {"n": 0, "volume_24h": 0.0, "updown": None})
        s["n"] += 1
        s["volume_24h"] += m.volume_24h
        if (m.kind == "up-or-down" and m.outcomes[:1] == ["Up"] and m.end >= today
                and (s["updown"] is None or m.end < s["updown"]["end"])):
            s["updown"] = {"end": m.end, "up": m.prob, "question": m.question, "volume": m.volume, "event": m.event}
    return out


def bet_line(b: Bet) -> str:
    when = time.strftime("%m-%d %H:%M", time.localtime(b.last))
    act = L("买入" if b.side == "BUY" else "卖出", "bought" if b.side == "BUY" else "sold")
    who = b.name or (b.wallet[:6] + "…" + b.wallet[-4:] if b.wallet else "?")
    return L(f"{b.symbol}：钱包 {who} 在“{b.question}”上{act}“{b.outcome}” 约 ${b.usd:,.0f}（{b.trades} 笔，均价 {b.price:.3f} = 隐含概率 {b.price * 100:.0f}%，最后一笔 {when}）；"
             f"该市场 24 小时成交 ${b.volume_24h:,.0f}，门槛 ${b.threshold:,.0f}，{b.end} 到期",
             f"{b.symbol}: wallet {who} {act} '{b.outcome}' on '{b.question}' for about ${b.usd:,.0f} ({b.trades} trade(s), average {b.price:.3f} = "
             f"{b.price * 100:.0f}% implied, last at {when}); the market traded ${b.volume_24h:,.0f} in 24 hours, threshold ${b.threshold:,.0f}, ends {b.end}")


def to_dict(markets: list[Market], found: list[Bet], ts: float, errors: list[str]) -> dict:
    return {"ts": ts, "markets": [asdict(m) for m in markets], "bets": [asdict(b) for b in found], "errors": errors}


def from_dict(d: dict | None) -> tuple[list[Market], list[Bet]]:
    d = d or {}
    ms = []
    for x in d.get("markets") or []:
        try:
            ms.append(Market(**x))
        except TypeError:
            pass
    bs = []
    for x in d.get("bets") or []:
        try:
            bs.append(Bet(**x))
        except TypeError:
            pass
    return ms, bs


def scan(symbols: list[str], log: dict, cfg: dict | None = None, getter: HttpGet = http_get,
         now: float | None = None) -> tuple[list[Market], list[Bet], dict, list[str]]:
    """Markets of each stock, large bets inside the window, and the updated record."""
    s = settings(cfg)
    now = now or time.time()
    markets: list[Market] = []
    errors: list[str] = []
    ok = 0
    for sym in symbols:
        try:
            markets += fetch_markets(sym, getter)
            ok += 1
        except AdapterError as e:
            errors.append(f"{sym}: {e}")
    if symbols and not ok:
        raise AdapterError(errors[0] if errors else L("Polymarket 不可用", "Polymarket unavailable"))
    by_cid = {m.cid: m for m in markets}
    found: list[Bet] = []
    if by_cid:
        window = int(now - float(s["window_hours"]) * 3600)
        try:
            found = bets(fetch_trades(list(by_cid), window, getter, int(s["max_pages"])), by_cid, s)
        except AdapterError as e:
            errors.append(L(f"成交记录：{e}", f"trades: {e}"))
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    return markets, found, record(log, markets, day, int(s["keep_days"])), errors
