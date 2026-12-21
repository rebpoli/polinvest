"""Séries derivadas, calculadas a partir de séries já guardadas na base local."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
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


# --- curva de juros sintética (prazo constante) a partir do Tesouro Direto ---------------------
PRE_FAMILIES = ("Tesouro Prefixado", "Tesouro Prefixado com Juros Semestrais")
REAL_FAMILIES = ("Tesouro IPCA+", "Tesouro IPCA+ com Juros Semestrais")
MIN_DAYS_TO_MATURITY = 60  # títulos perto do vencimento distorcem a ponta curta


def constant_maturity(points: pd.DataFrame, tenor_years: float) -> pd.Series:
    """Interpola linearmente, em cada data, a taxa no prazo `tenor_years`.

    `points`: colunas date, years (prazo até o vencimento) e rate. Só interpola entre títulos
    existentes: sem título mais curto e mais longo que o prazo, a data fica sem valor
    (nunca extrapola).
    """
    out: dict[pd.Timestamp, float] = {}
    for d, g in points.groupby("date", sort=True):
        g = g.sort_values("years")
        x = g["years"].to_numpy()
        if len(x) < 2 or x[0] > tenor_years or x[-1] < tenor_years:
            continue
        out[pd.Timestamp(d)] = float(np.interp(tenor_years, x, g["rate"].to_numpy()))
    return pd.Series(out, dtype=float)


def benchmark(points: pd.DataFrame, tenor_years: float, tolerance: float) -> pd.Series:
    """Taxa do título real com prazo mais próximo de `tenor_years` (como o TVC:BR10Y).

    Sem interpolação: acompanha um título existente e troca para outro quando um vencimento
    mais próximo do prazo passa a existir. Datas sem título a menos de `tolerance` anos do
    prazo ficam sem valor.
    """
    pts = points.assign(dist=(points["years"] - tenor_years).abs())
    pts = pts[pts["dist"] <= tolerance]
    if pts.empty:
        return pd.Series(dtype=float)
    # mais próximo; empate → o mais longo
    best = pts.sort_values(
        ["date", "dist", "years"], ascending=[True, True, False]
    ).drop_duplicates("date")
    return pd.Series(best["rate"].to_numpy(), index=pd.DatetimeIndex(best["date"]), dtype=float)


def _curve_points(store: DataStore, families: tuple[str, ...]) -> pd.DataFrame:
    df = store.con.execute(
        f"""
        SELECT date, (vencimento - date) / 365.25 AS years, taxa_compra AS rate
        FROM tesouro
        WHERE tipo IN ({", ".join("?" for _ in families)})
          AND taxa_compra IS NOT NULL AND taxa_compra > -10
          AND vencimento - date >= {MIN_DAYS_TO_MATURITY}
        """,
        list(families),
    ).df()
    if df.empty:
        raise LookupError("Tesouro Direto ainda não está na base: atualize TESOURO primeiro")
    # vários títulos com o mesmo prazo no mesmo dia (ex.: com e sem cupom): média
    return df.groupby(["date", "years"], as_index=False)["rate"].mean()


def _as_frame(s: pd.Series) -> pd.DataFrame:
    s = s.dropna()
    return pd.DataFrame({"date": s.index.date, "value": s.to_numpy()})


TOLERANCE = {1: 0.5, 2: 0.75, 5: 1.5, 10: 2.5, 20: 4.0, 30: 5.0}


def _yield(
    families: tuple[str, ...], tenor: float, *, interpolate: bool
) -> Callable[[DataStore], pd.DataFrame]:
    def compute(store: DataStore) -> pd.DataFrame:
        pts = _curve_points(store, families)
        if interpolate:
            return _as_frame(constant_maturity(pts, tenor))
        return _as_frame(benchmark(pts, tenor, TOLERANCE[int(tenor)]))

    return compute


def _breakeven(tenor: float) -> Callable[[DataStore], pd.DataFrame]:
    def compute(store: DataStore) -> pd.DataFrame:
        pre = constant_maturity(_curve_points(store, PRE_FAMILIES), tenor)
        real = constant_maturity(_curve_points(store, REAL_FAMILIES), tenor)
        both = pd.concat([pre, real], axis=1, keys=["pre", "real"]).dropna()
        bei = ((1 + both["pre"] / 100) / (1 + both["real"] / 100) - 1) * 100
        return _as_frame(bei)

    return compute


for _t in (1, 2, 5, 10):
    DERIVED[f"BR{_t}Y"] = (("TESOURO",), _yield(PRE_FAMILIES, _t, interpolate=False))
    DERIVED[f"BR{_t}Y_CM"] = (("TESOURO",), _yield(PRE_FAMILIES, _t, interpolate=True))
for _t in (5, 10, 20, 30):
    DERIVED[f"BR{_t}Y_REAL"] = (("TESOURO",), _yield(REAL_FAMILIES, _t, interpolate=True))
for _t in (5, 10):
    DERIVED[f"BEI{_t}Y"] = (("TESOURO",), _breakeven(_t))
