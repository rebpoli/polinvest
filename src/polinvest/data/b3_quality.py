"""Verificação dos preços da B3 depois do ajuste por eventos.

Um salto diário enorme no preço ajustado quase sempre é um desdobramento/grupamento que a B3
não listou (ou um erro de cadastro), e distorce volatilidade, drawdown e otimização. Este
relatório aponta esses casos para conferência.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from polinvest.data.sources import b3_events
from polinvest.data.store import DataStore

JUMP = 0.45  # |variação diária| acima de 45% (após ajuste) é suspeita


def suspicious_jumps(
    store: DataStore, *, since: date, bdis: tuple[str, ...] = ("02", "12", "14")
) -> pd.DataFrame:
    """Saltos suspeitos de fechamento (ticker, data, variação), já com eventos aplicados."""
    marks = ",".join("?" * len(bdis))
    prices = store.con.execute(
        f"SELECT ticker, date, close FROM b3_daily WHERE date >= ? AND bdi IN ({marks}) ORDER BY ticker, date",
        [since, *bdis],
    ).df()
    events = store.con.execute(
        "SELECT DISTINCT d.ticker, e.date_prior, e.kind, e.label, e.value FROM b3_events e "
        "JOIN (SELECT DISTINCT ticker, isin FROM b3_daily) d USING (isin) WHERE e.kind = 'split'"
    ).df()
    by_ticker = dict(tuple(events.groupby("ticker"))) if not events.empty else {}
    out = []
    for ticker, grp in prices.groupby("ticker", sort=False):
        px = grp.set_index(pd.DatetimeIndex(grp["date"]))[["close"]]
        ev = by_ticker.get(ticker)
        if ev is not None:
            px = b3_events.adjust(px, ev, total_return=False)
        ret = px["close"].pct_change()
        bad = ret[np.abs(ret) > JUMP]
        out += [(ticker, d.date(), float(r)) for d, r in bad.items()]
    return pd.DataFrame(out, columns=["ticker", "date", "change"])


# proporções "redondas" de desdobramento/grupamento, da mais simples para a mais complexa
_BASES = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 30, 40, 50, 100, 200, 500, 1000)
NICE_RATIOS = sorted(
    {(p / q, p + q) for p in _BASES for q in _BASES if (p / q > 1.3 or p / q < 0.77)},
    key=lambda t: (t[1], t[0]),
)
TOLERANCE = 0.10  # o preço ainda varia no dia do evento


def nice_ratio(multiplier: float) -> float | None:
    """Proporção mais simples a até 10% do multiplicador observado (ex.: 2,93 → 3)."""
    best, best_score = None, np.inf
    for ratio, complexity in NICE_RATIOS:
        err = abs(np.log(multiplier / ratio))
        # mais perto vence; simplicidade desempata (9,86 → 10, não 9)
        if err < np.log(1 + TOLERANCE) and err + 0.01 * complexity < best_score:
            best, best_score = ratio, err + 0.01 * complexity
    return best


def infer_splits(store: DataStore) -> pd.DataFrame:
    """Desdobramentos/grupamentos que a B3 não lista, deduzidos do próprio COTAHIST.

    Critério (os três juntos): o nº de distribuição do papel mudou naquele pregão (sinal oficial
    de evento societário), o preço saltou mais de ~30% e o salto é uma proporção redonda. Uma
    queda de mercado não muda o nº de distribuição, então não vira evento.
    """
    df = store.con.execute(
        "SELECT ticker, date, close, isin, dist FROM b3_daily WHERE dist IS NOT NULL ORDER BY ticker, date"
    ).df()
    if df.empty:
        return pd.DataFrame(columns=b3_events.COLUMNS)
    same = df["ticker"].eq(df["ticker"].shift())
    prev_close = df["close"].shift()
    ratio = df["close"] / prev_close
    changed = df["dist"].ne(df["dist"].shift())
    cand = df[same & changed & ((ratio > 1.35) | (ratio < 0.74))].copy()
    cand["mult"] = 1 / ratio[cand.index]
    cand["prior"] = df["date"].shift()[cand.index]
    cand["prior_isin"] = df["isin"].shift()[cand.index]
    known = store.con.execute(
        "SELECT isin, date_prior FROM b3_events WHERE kind = 'split' AND label <> 'INFERIDO'"
    ).df()
    known_by_isin = (
        {k: pd.to_datetime(g["date_prior"]) for k, g in known.groupby("isin")}
        if not known.empty
        else {}
    )
    rows = []
    for r in cand.itertuples():
        dates = known_by_isin.get(r.prior_isin)
        if dates is not None and (abs(dates - pd.Timestamp(r.prior)) <= pd.Timedelta(days=7)).any():
            continue  # já explicado por evento listado pela B3
        mult = nice_ratio(float(r.mult))
        if mult is None:
            continue
        rows.append({
            "isin": r.prior_isin, "date_prior": pd.Timestamp(r.prior).date(), "kind": "split",
            "label": "INFERIDO", "value": mult, "approved_on": None, "payment_date": None,
        })  # fmt: skip
    return pd.DataFrame(rows, columns=b3_events.COLUMNS).drop_duplicates(["isin", "date_prior"])
