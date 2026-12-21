"""Transformações puras sobre séries (sem I/O)."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from polinvest.data.catalog import Kind


def accumulate(rates_pct: pd.Series, base: float = 1.0) -> pd.Series:
    """Taxas por período em % → número-índice acumulado (começando em `base`)."""
    return base * (1.0 + rates_pct / 100.0).cumprod()


def period_return(kind: Kind, s: pd.Series, start: date, end: date) -> float:
    """Retorno acumulado (em %) entre `start` e `end`, inclusive.

    - Taxas diárias: produto das taxas dos dias no intervalo.
    - Taxas mensais: produto dos meses cuja data de referência está no intervalo.
    - Preços/índices: último valor até `end` sobre o último valor antes de `start`.
    """
    idx = s.index
    if kind.compounds:
        window = s[(idx >= pd.Timestamp(start)) & (idx <= pd.Timestamp(end))]
        if window.empty:
            raise ValueError("sem observações no período")
        return float(((1.0 + window / 100.0).prod() - 1.0) * 100.0)
    if kind in (Kind.PRICE, Kind.INDEX_LEVEL):
        before = s[idx < pd.Timestamp(start)]
        upto = s[idx <= pd.Timestamp(end)]
        if before.empty or upto.empty:
            raise ValueError("histórico insuficiente para o período")
        return float((upto.iloc[-1] / before.iloc[-1] - 1.0) * 100.0)
    raise ValueError(f"retorno acumulado não se aplica a séries do tipo {kind}")


def epoch_seconds(index: pd.DatetimeIndex) -> np.ndarray:
    """Datas → segundos desde 1970 (independe da resolução interna do pandas)."""
    return np.asarray(index.as_unit("s").asi8, dtype=float)
