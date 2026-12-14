# Stock Desk

**A read-only stock desk for your Windows desktop: watchlist and portfolio widget, explainable quant signals, a Polymarket whale-bet / unusual-options scanner, and e-mail alerts.**

It sits on the edge of your screen, syncs your positions from IBKR or a Robinhood report, and tells you *why* it shows each signal: the inputs, the rule, and how that rule did in a backtest. It cannot trade: there is no order code in the repository, and a test fails the build if any appears.

English and Chinese interface · [中文说明](README.zh-CN.md)

![Desktop widget: positions, day change, stop-to-target progress, composite signal](assets/en/widget.png)

![Overview: the indices against their key levels, the alerts that need a look, every holding with its stage and plan](assets/en/overview.png)

![Unusual-activity scan: Polymarket large bets and unusual option volume, each with the rule it tripped](assets/en/scan.png)

![Ticker detail: chart, signal breakdown, risk levels, backtests](assets/en/detail.png)

![Daily briefing: position status, rule checks, what changed](assets/en/briefing.png)

*Holdings in the screenshots are the built-in demo data; quotes and the scan are public market data.*

## What it does

**On the desktop**

- Translucent, frameless widget that docks to a screen edge and tucks away. Per ticker: price, day change, position, unrealised P&L, sparkline, progress between your stop and target.
- Privacy button: hides quantities, cost and P&L when someone is looking at your screen.
- Click a ticker for candles with SMA / Bollinger / RSI / MACD, your own buys and sells, and the reasoning behind the signal.
- Analysis hub with a side bar in the order it is used. *Today*: an overview (the indices against their nearest key levels, the alerts of the last 36 hours that need a look, every holding with its stage and the distance to the levels of your plan) and the alert inbox (one row per alert, by day, narrowed by category, the full write-up on a click). Then *My holdings*, *Market* and *Setup*. Long pages keep their detail folded until you open it.

**Signals you can check**

- Composite signal from trend, momentum, relative strength vs SPY, drawdown and volatility. Every component is listed with its numbers.
- Seven rule backtests per ticker (next-day-open fills, costs, Wilson interval on the win rate, buy-and-hold next to it), including a range-trading rule that only switches on when the stock is actually moving sideways.
- Volume-confirmed bottoming check: six price conditions and three volume conditions, each shown as pass or fail.
- Base tracker for every holding, and for every watched stock you wrote a buy plan for without holding it: left-side decline, stop, basing, right-side breakout of the neckline, a breakout that is lost and a base that fails, each logged and alerted, with breaks of key levels on both sides. A base is graded by the four tests that separated real bases from false ones in a count of 2,114 breakouts on 104 US stocks (`scripts/study_base.py` reruns it); the textbook confirmations that made no difference are shown for reference only. Each alert also sets the overnight gap (open against the previous close: after-hours, any night session and pre-market together) against the stock's own gaps, with what its sessions did after gaps alike. Alerts carry depth data: volume at price from 15-minute bars, option walls and put / call ratios, short volume, short interest, insider trades and 13F changes, each with its delay.
- Support zones, ATR stops, three independent position-size caps, and a portfolio optimiser (risk parity, minimum volatility, maximum Sharpe, mean-variance).

**Unusual-activity scan, every 10 minutes**

- **Polymarket**: large bets (one trade ≥ $50k), one wallet piling into one side, one-sided flow, bets that are large relative to the market's volume, one-hour price jumps. Sports are skipped, and so are 95 %+ "yield" bets, which carry little information.
- **Polymarket markets on your own stocks** (found by ticker tag: daily up / down, price hits, closing ranges, market cap): the odds recorded once a day, and a bet flagged when one wallet puts at least $1,000 and 10 % of the market's 24-hour volume on one side within a day. These markets are small, which is why the general scan above never sees them.
- **System liquidity**: EFFR and SOFR against the Fed's ceiling, overnight reverse repo, standing repo use and the Treasury's cash account (New York Fed and Treasury public data), with an alert when overnight funding is tight. In the 2015–2026 count none of these figures told real bases from false ones or the next month of the S&P 500, so they are background and never change a grade.
- **Options**: contracts trading several times their open interest with real premium behind them.
- **Futures**: index, bond, oil, gold and VIX moves beyond two standard deviations.
- Markets that mention a stock on your watchlist are ranked first. Each hit lists the rule it tripped and a short note on how to read it.

**Discipline**

- Behaviour alerts on your own trades: chasing, panic selling, averaging down, revenge trades, oversized positions. Each comes with what happened after your own similar trades in the past.
- Pre-trade check: type the trade you are about to make and run it through the same rules.
- Your own plans: staged buy or trim levels, a target and a floor. You get an alert when the price reaches a level you wrote. A plan can follow another listing's prices (a GDR tracking its home share, for example).
- Daily briefing of what changed since the previous day.

**Alerts when you are away**

- **Index key-level breaks**: an alert when the S&P 500 or the Nasdaq closes below (or trades below, intraday) a 50 / 100 / 200-day average, a 20 / 60-day closing low, the 10 % / 20 % drawdown line, a support zone or a level you set. Intraday first, once more when the close confirms it.
- **Buy levels wait for the fall to stop.** A price that merely drops through a buy level in your plan, or to the bottom of a trading range, raises nothing. The alert comes when the stop-falling pattern is formed, defined by explicit formulas at the top of [`src/stockdesk/quant/stopfall.py`](src/stockdesk/quant/stopfall.py): a decline of at least 3 ATR into a new low, the low holding for three sessions, one reversal structure (1-2-3 bottom, 2B failed breakdown, a confirmed hammer / engulfing candle, or a follow-through day on higher volume) and a close back above a rising 5-day average. Each alert lists the four conditions with their numbers, the level that voids the pattern and how often the same signal failed in that series' own history. The indices get the same alert once they stop falling after a break.
- **Range top**: when a stock that is moving sideways reaches the top fifth of its range, a sell-zone reminder with the range, the level that turns it into a breakout, and what followed each earlier visit to that zone.
- **Market playbook**: for each further rung of an index's fall from its 52-week high (−10 %, −15 %, −20 % ...), the level, what followed that rung in the index's own history since 1950 (how often it went on to the next rung, how much further to the low, returns 3 and 12 months later) and what your holdings would roughly do by their betas. What to do at each rung is yours to write in `data/playbook.yaml`; the program quotes your words back when the rung is reached and never fills them in.
- **Congress trades**: reads the official Periodic Transaction Reports of the House of Representatives and, once you have accepted that site's terms yourself (`congress.senate.agree_terms`), of the Senate; judges every disclosed purchase and sale by what the stock did against the S&P 500 afterwards (a purchase is right if it beat the market, a sale if it lagged it), rates each member on that record with a Wilson interval and a minimum sample, and alerts you when a member with an accurate record files again or when anyone trades a stock on your watchlist. Each alert also shows the result of following only after the disclosure, which is all a reader could have had. Scanned paper filings (about one in eight) cannot be read and are only counted.
- **Alerts are write-ups, not one-liners.** Each one says what happened with the numbers, where the price stands now, the next key levels, what followed the same event in the index's own history (forward returns against an ordinary day, how often the level was regained within five sessions, the worst cases), what it means for each stock on your watchlist (beta, own averages, nearest support) and what to check next. Still signals, never advice.
- E-mail alerts for index breaks, bottoming signals, plan levels and strong scan hits, plus a daily signal digest. Mails contain signals only: no holdings, amounts or P&L.
- Optional headless runner for an always-on Linux box (cron). The desktop keeps it in sync and verifies it file by file, so alerts keep coming while the PC sleeps. Between two full runs it makes a fast check every two minutes that asks for a fresh price only for the stocks trading within 0.5 ATR of a key level, so a break is reported within minutes without loading the quote source all day; after a rate limit the fast checks pause for half an hour and the full runs carry on.

## Quick start

Windows 11, Python 3.11 or newer.

```bat
git clone https://github.com/forxhunter/stock-desk
cd stock-desk
setup.bat
StockDesk.bat
```

`setup.bat` creates a local `.venv` and installs the dependencies; nothing is installed globally. The first start is **demo mode**: real Yahoo quotes with sample holdings, no account needed. Edit `watchlist.yaml` with your own tickers, or connect a broker under *Analysis hub → Sources & settings*.

The interface follows your system language (English or Chinese). To choose one, use the language box on the settings page, set `app.language: en` or `zh` in `data/config.yaml`, or start with the environment variable `STOCKDESK_LANG=en`. Alert mails use the same language.

Run the tests with `.venv\Scripts\python.exe -m pytest -q`.

## Data sources

Everything is read-only, and each source is optional.

| Source | Used for | Access |
|---|---|---|
| Yahoo Finance (yfinance) | quotes, history, option chains, futures | no account |
| IBKR Flex Web Service | positions and a year of trades | official; token kept in Windows Credential Manager |
| IBKR TWS / Client Portal | live positions | official; connects in read-only mode, GET requests only |
| Robinhood account-activity report (CSV / XLSX) | trades, rebuilt positions | a file you export yourself, no credentials |
| Polymarket public APIs | odds for your tickers, large-trade scan | no account, no wallet |
| SemiAnalysis RSS | headlines matched to your tickers | public feed only |

## Safety

- **No trading.** No order, bet or transfer code exists, and `tests/test_engine_misc.py` scans the source to keep it that way.
- **Secrets never touch a file on the desktop.** Tokens and the mail authorisation code live in Windows Credential Manager via `keyring`.
- **Your data stays local.** `data/` (cache, settings, logs, imported reports) and `watchlist.yaml` are git-ignored.
- **Not investment advice.** Everything shown is a rule-based statistic on past prices. Past performance says nothing reliable about the future, and the app says so wherever it shows a number.

## Running the alerts on a server

Set `remote.host` in `data/config.yaml` to an ssh host you can log in to with a key, then:

```bat
.venv\Scripts\python.exe scripts\deploy_remote.py
.venv\Scripts\python.exe scripts\push_secrets.py
```

The first command installs the headless runner and a 10-minute cron job. The second moves the mail code and Flex token into a file only your account on that host can read, and makes the server the one that sends mail. `python -m stockdesk.headless digest` prints the daily digest without sending it.

## Limits worth knowing

- Windows 11 only for the desktop widget; the headless runner works on Linux. The comments in `config.default.yaml` are in Chinese.
- Yahoo data can be delayed by about 15 minutes and is occasionally rate-limited. Option volume is the day's running total, and it does not show whether the buyer or the seller initiated the trade.
- IBKR Flex and the Robinhood report import have been used against real accounts. The TWS, Client Portal and unofficial Robinhood adapters are covered only by mocked tests.
- The backtests use general default parameters and small samples. A large bet or a volume spike is a reason to look, not a conclusion.

## Configuration

Every threshold is documented in [`config.default.yaml`](config.default.yaml). Override any of them in `data/config.yaml`. The rules of the scan are at the top of [`src/stockdesk/flow.py`](src/stockdesk/flow.py), those of the bottoming check at the top of [`src/stockdesk/quant/bottom.py`](src/stockdesk/quant/bottom.py), and those of the index key levels at the top of [`src/stockdesk/quant/keylevels.py`](src/stockdesk/quant/keylevels.py) (settings under `alerts.index_levels`; add `^NDX` or `^SOX` there if you want them). The rating of members of Congress is described at the top of [`src/stockdesk/congress.py`](src/stockdesk/congress.py) (settings under `congress`). Those reports may not be used for commercial purposes, credit ratings or soliciting money (5 U.S.C. app. 105(c)).

## Built with

Python, [PySide6](https://doc.qt.io/qtforpython/), [pyqtgraph](https://github.com/pyqtgraph/pyqtgraph), pandas / numpy / scipy, [yfinance](https://github.com/ranaroussi/yfinance), [ib_async](https://github.com/ib-api-reloaded/ib_async), [keyring](https://github.com/jaraco/keyring).

## License

[MIT](LICENSE)
