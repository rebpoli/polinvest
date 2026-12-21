"""Séries derivadas, calculadas a partir de séries já guardadas na base local."""

from __future__ import annotations

from collections.abc import Callable

import pandas as pd

from polinvest.data.store import DataStore


def ipca_plus_monthly(ipca_monthly_pct: pd.Series, spread_pct_year: float) -> pd.Series:
    """IPCA mensal (%) → taxa mensal (%) de IPCA + `spread_pct_year`% a.a."""
    spread_month = (1 + spread_pct_year / 100) ** (1 / 12)
    return ((1 + ipca_monthly_pct / 100) * spread_month - 1) * 100


def _ipca_plus(spread: float) -> Callable[[DataStore], pd.DataFrame]:
    def compute(store: DataStore) -> pd.DataFrame:
        ipca = store.get_series("IPCA")
        if ipca.empty:
            raise LookupError("IPCA ainda não está na base: atualize-o primeiro")
        rate = ipca_plus_monthly(ipca, spread)
        return pd.DataFrame({"date": rate.index.date, "value": rate.to_numpy()})

    return compute


# série derivada → (séries de que depende, função de cálculo)
DERIVED: dict[str, tuple[tuple[str, ...], Callable[[DataStore], pd.DataFrame]]] = {
    "IPCA_6": (("IPCA",), _ipca_plus(6.0)),
}
