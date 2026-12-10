"""Market data + technical indicators (no LLM involved, so numbers are never invented)."""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

NY = ZoneInfo("America/New_York")
EMA_SPANS = (10, 20, 60, 120)


def rsi_wilder(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def compute(df: pd.DataFrame, ticker: str, today: dt.date | None = None) -> dict:
    """Build a snapshot from a daily OHLCV frame (index = dates)."""
    if df is None or df.empty or len(df) < 2:
        raise ValueError(f"No price data for {ticker}")
    today = today or dt.datetime.now(NY).date()
    close = df["Close"]
    last_date = pd.Timestamp(df.index[-1]).date()
    session_in_progress = last_date == today

    # "Completed" session = the last full trading day.
    i_done = -2 if session_in_progress else -1
    done_close = float(close.iloc[i_done])
    done_prev = float(close.iloc[i_done - 1])

    emas = {n: float(close.ewm(span=n, adjust=False).mean().iloc[-1]) for n in EMA_SPANS}
    last = float(close.iloc[-1])
    prev = float(close.iloc[-2])
    rsi = float(rsi_wilder(close).iloc[-1])

    return {
        "ticker": ticker.upper(),
        "as_of_ny": dt.datetime.now(NY).strftime("%Y-%m-%d %H:%M %Z"),
        "session_in_progress": session_in_progress,
        "latest_price": round(last, 2),
        "change_vs_prev_close": round(last - prev, 2),
        "change_pct_vs_prev_close": round((last / prev - 1) * 100, 2),
        "latest_volume": int(df["Volume"].iloc[-1]),
        "last_completed_session": {
            "date": str(pd.Timestamp(df.index[i_done]).date()),
            "close": round(done_close, 2),
            "change_pct": round((done_close / done_prev - 1) * 100, 2),
            "volume": int(df["Volume"].iloc[i_done]),
        },
        "ema": {f"ema{n}": round(v, 2) for n, v in emas.items()},
        "price_vs_ema": {f"ema{n}": ("above" if last > v else "below") for n, v in emas.items()},
        "rsi14": round(rsi, 2),
        "high_52w": round(float(df["High"].tail(252).max()), 2),
        "low_52w": round(float(df["Low"].tail(252).min()), 2),
    }


def snapshot(ticker: str) -> dict:
    """Blocking call (yfinance) — run it in a thread from async code."""
    df = yf.Ticker(ticker).history(period="2y", interval="1d", auto_adjust=False)
    return compute(df, ticker)


def header_line(s: dict) -> str:
    arrow = "▲" if s["change_vs_prev_close"] >= 0 else "▼"
    sign = "+" if s["change_vs_prev_close"] >= 0 else ""
    return (f"**{s['ticker']}** {s['latest_price']:.2f} {arrow} "
            f"{sign}{s['change_vs_prev_close']:.2f} ({sign}{s['change_pct_vs_prev_close']:.2f}%)")
