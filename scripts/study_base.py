"""Count what followed every breakout from a base, split by each true-or-false test of quant/base.py.

    python scripts/study_base.py                 download 12 years of daily bars for ~100 liquid US stocks, then count
    python scripts/study_base.py bars.pkl        reuse a download (the file is written on the first run)

Public daily bars only (Yahoo). The stock list is today's large, liquid names, so companies that failed
and were delisted are missing: the failure rates below are, if anything, too low. The figures quoted at
the top of src/stockdesk/quant/base.py and in ``base.STUDY`` come from this script.
"""
from __future__ import annotations

import pickle
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from stockdesk.quant import base  # noqa: E402

UNIVERSE = ("AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO AMD INTC MU TSM QCOM TXN AMAT LRCX KLAC ASML ORCL CRM ADBE NFLX CSCO IBM "
            "JPM BAC WFC GS MS C V MA PYPL XOM CVX COP SLB JNJ PFE MRK LLY UNH ABBV AMGN GILD WMT COST HD LOW NKE MCD SBUX DIS "
            "BA CAT DE GE UPS FDX F GM T VZ CMCSA PLTR SNOW UBER SHOP COIN ROKU ZM DOCU PTON NVO IONQ SMCI DELL WDC STX MRVL ARM "
            "BABA JD PDD NIO SE MELI TWLO OKTA CRWD NET DDOG ZS PANW ENPH FSLR MRNA BIIB REGN VRTX ISRG TMO DHR ABT MDT "
            "SPY QQQ").split()


def download(path: Path) -> dict:
    import yfinance as yf
    out = {}
    for i in range(0, len(UNIVERSE), 20):
        part = UNIVERSE[i:i + 20]
        df = yf.download(part, period="12y", interval="1d", auto_adjust=True, group_by="ticker", progress=False, threads=True)
        for s in part:
            try:
                d = df[s].dropna(subset=["Close"]).rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
            except KeyError:
                continue
            if len(d) > 300:
                d.index = d.index.tz_localize(None) if d.index.tz is not None else d.index
                out[s] = d
    path.write_bytes(pickle.dumps(out))
    return out


def line(name: str, g: pd.DataFrame) -> str:
    if not len(g):
        return f"{name:24s} n=   0"
    won = g.won.dropna()
    return (f"{name:24s} n={len(g):4d}  failed in 21 / 42 / 63 bars {g.fail21.mean() * 100:3.0f}% / {g.fail42.mean() * 100:3.0f}% / "
            f"{g.fail63.dropna().mean() * 100:3.0f}%   median 63-bar change {g.ret63.dropna().median() * 100:+5.1f}%   "
            f"+1.5 x risk first {won.mean() * 100:3.0f}%")


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("study_bars.pkl")
    bars = pickle.loads(path.read_bytes()) if path.exists() else download(path)
    spy = bars["SPY"]["close"]
    rows = []
    for s, df in bars.items():
        if s in ("SPY", "QQQ"):
            continue
        for r in base.signals(df, spy):
            rows.append({**r, "sym": s})
    d = pd.DataFrame(rows)
    k = d[d.fail42.notna()]
    print(f"{len(d)} breakouts from a base, {len(k)} old enough to judge, {d.sym.nunique()} stocks, {d.date.min():%Y}-{d.date.max():%Y}")
    print(line("all", k))
    print("\ncore tests")
    for t in base.CORE:
        print(line(f"  {t} holds", k[k[t] == True]))        # noqa: E712
        print(line(f"  {t} does not", k[k[t] == False]))    # noqa: E712
    print("\nreference tests")
    for t in base.AUX:
        print(line(f"  {t} holds", k[k[t] == True]))        # noqa: E712
        print(line(f"  {t} does not", k[k[t] == False]))    # noqa: E712
    print("\ngrade")
    for g in ("solid", "mixed", "weak"):
        print(line(f"  {g}", k[k.grade == g]))
    half = k.date.sort_values().iloc[len(k) // 2]
    for name, part in ((f"up to {half:%Y-%m}", k[k.date <= half]), (f"after {half:%Y-%m}", k[k.date > half])):
        print(f"\n{name}")
        for g in ("solid", "mixed", "weak"):
            print(line(f"  {g}", part[part.grade == g]))
    print("\nby year: share that failed within 42 bars, solid against weak")
    for y, part in k.groupby(k.date.dt.year):
        a, b = part[part.grade == "solid"], part[part.grade == "weak"]
        print(f"  {y}  solid {a.fail42.mean() * 100:3.0f}% (n={len(a)})   weak {b.fail42.mean() * 100:3.0f}% (n={len(b)})")


if __name__ == "__main__":
    main()
