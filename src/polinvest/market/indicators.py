"""Indicadores técnicos e referências para o visualizador (funções puras)."""

from __future__ import annotations

import numpy as np
import pandas as pd

RULES = {"D": None, "W": "W-FRI", "M": "ME"}


def resample_ohlc(df: pd.DataFrame, interval: str) -> pd.DataFrame:
    """Agrega candles diários em semanais (W) ou mensais (M)."""
    rule = RULES[interval]
    if rule is None:
        return df
    out = df.resample(rule).agg({"open": "first", "high": "max", "low": "min", "close": "last"})
    return out.dropna(subset=["close"])


def sma(close: pd.Series, n: int) -> pd.Series:
    return close.rolling(n, min_periods=n).mean()


def ema(close: pd.Series, n: int) -> pd.Series:
    return close.ewm(span=n, adjust=False, min_periods=n).mean()


def rebase(s: pd.Series, at: pd.Timestamp, base: float = 100.0) -> pd.Series:
    """Reescala para `base` na primeira data ≥ `at` (comparação entre séries)."""
    after = s[s.index >= at].dropna()
    if after.empty:
        return s.iloc[0:0]
    return after / after.iloc[0] * base


def log_trend(close: pd.Series) -> tuple[pd.Series, float]:
    """Tendência exponencial (regressão linear do log do preço no tempo) e o CAGR implícito (%)."""
    s = close.dropna()
    s = s[s > 0]
    if len(s) < 3:
        return s.iloc[0:0], float("nan")
    years = (s.index - s.index[0]).days.to_numpy() / 365.25
    slope, intercept = np.polyfit(years, np.log(s.to_numpy()), 1)
    fit = pd.Series(np.exp(intercept + slope * years), index=s.index)
    return fit, float((np.exp(slope) - 1) * 100)


def cagr(close: pd.Series) -> float:
    s = close.dropna()
    if len(s) < 2 or s.iloc[0] <= 0:
        return float("nan")
    years = (s.index[-1] - s.index[0]).days / 365.25
    return float(((s.iloc[-1] / s.iloc[0]) ** (1 / years) - 1) * 100) if years > 0 else float("nan")


def drawdown(close: pd.Series) -> pd.Series:
    """Queda em relação ao pico anterior (%), ≤ 0."""
    return (close / close.cummax() - 1) * 100


def ipca_plus_index(
    ipca_monthly_pct: pd.Series, spread_pct: float, daily_index: pd.DatetimeIndex
) -> pd.Series:
    """Índice diário de IPCA + `spread_pct`% a.a.

    O IPCA de cada mês é distribuído geometricamente pelos dias corridos do mês; o spread é
    composto por dias corridos (base 365,25).
    """
    if ipca_monthly_pct.empty or len(daily_index) == 0:
        return pd.Series(dtype=float)
    months = ipca_monthly_pct.copy()
    months.index = months.index.to_period("M")
    days = pd.date_range(daily_index.min().normalize(), daily_index.max().normalize(), freq="D")
    month_of_day = days.to_period("M")
    rate = months.reindex(month_of_day).ffill().to_numpy() / 100.0  # IPCA do mês
    days_in_month = days.days_in_month.to_numpy()
    daily_infl = (1 + rate) ** (1 / days_in_month)
    daily_spread = (1 + spread_pct / 100) ** (1 / 365.25)
    idx = pd.Series(np.cumprod(daily_infl * daily_spread), index=days)
    return idx.reindex(daily_index, method="ffill")
