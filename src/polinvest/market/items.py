"""Itens do gráfico de comparação: qualquer série da base, indicador do painel ou ativo da B3.

Tudo vira um ``Item`` com fechamento diário e, quando existe, OHLC (candles). Taxas que se
acumulam (CDI, Selic diária, IPCA mensal) entram como índice acumulado, para poderem ser
comparadas com preços; taxas "de nível" (juro de 10 anos, Selic meta) vão no eixo da direita.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from polinvest.data.catalog import SERIES
from polinvest.data.store import DataStore
from polinvest.data.transforms import accumulate
from polinvest.market.history import HISTORY, load_history


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    close: pd.Series  # diário, índice DatetimeIndex
    ohlc: pd.DataFrame | None  # open/high/low/close quando a fonte tem
    is_rate: bool  # True = taxa em % (eixo da direita, sem base 100)
    unit: str
    note: str = ""
    total_return: pd.Series | None = None  # fechamento com proventos reinvestidos (B3)


def _from_series(key: str, store: DataStore) -> Item:
    spec = SERIES[key]
    s = store.get_series(key)
    if s.empty:
        raise LookupError(f"série {key} ainda não está na base local")
    if spec.kind.compounds:
        s = s[s.index >= "1994-07-01"]  # acumular a hiperinflação distorce qualquer escala
        return Item(
            key,
            f"{spec.name} (acumulado)",
            accumulate(s, base=100.0),
            None,
            False,
            "índice",
            spec.description,
        )
    is_rate = spec.kind.name not in ("PRICE", "INDEX_LEVEL")
    return Item(key, spec.name, s.astype(float), None, is_rate, spec.unit, spec.description)


FUND_PREFIX = "FI:"


def fund_label(info: dict[str, object], fund_id: str) -> str:
    name = str(info.get("lamina.fantasy_name") or info.get("registry.name") or fund_id)
    return name if len(name) <= 48 else name[:46] + "…"


def _from_fund(key: str, store: DataStore) -> Item:
    fund_id = key.removeprefix(FUND_PREFIX)
    q = store.get_fund_quota(fund_id)
    if q.empty:
        raise LookupError(f"fundo {fund_id} sem cotas na base (rode a atualização de FUNDOS)")
    info = store.fund_info(fund_id)
    note = "cota diária informada à CVM (já líquida de taxas de administração e performance)"
    full = str(info.get("registry.name") or "")
    if full:
        note = f"{full} — {note}"  # o rótulo é encurtado; o nome completo vai na nota
    return Item(key, fund_label(info, fund_id), q.astype(float), None, False, "cota", note)


def load_item(key: str, store: DataStore, *, enable_yahoo: bool = False) -> Item:
    """Carrega o item pelo código (série da base, indicador do painel ou ticker da B3)."""
    if key in SERIES:
        return _from_series(key, store)
    if key.startswith(FUND_PREFIX):
        return _from_fund(key, store)
    h = HISTORY.get(key)
    if (
        h is not None
        and h.provider == "local"
        and h.symbol in SERIES
        and SERIES[h.symbol].kind.compounds
    ):
        item = _from_series(h.symbol, store)  # ex.: CDI do painel → CDI acumulado
        return Item(key, item.label, item.close, None, False, item.unit, item.note)
    hist = load_history(key, store, enable_yahoo=enable_yahoo, live=False)
    frame = hist.frame
    ohlc = frame if hist.has_ohlc else None
    is_rate = hist.spec.currency == "%"
    tr = hist.total_return["close"] if hist.total_return is not None else None
    return Item(
        key,
        hist.spec.label,
        frame["close"].astype(float),
        ohlc,
        is_rate,
        hist.spec.currency,
        hist.note,
        tr,
    )
