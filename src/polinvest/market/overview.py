"""Números da sessão Overview: retornos por horizonte e mapa das ações mais negociadas."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import timedelta

import pandas as pd

from polinvest.data.store import DataStore
from polinvest.market.history import History, HistorySpec, with_live_today
from polinvest.market.items import Item, load_item

# (rótulo, dias corridos | "D" dia anterior | "YTD" no ano, anualizar?)
HORIZONS: list[tuple[str, int | str, bool]] = [
    ("Dia", "D", False),
    ("Semana", 7, False),
    ("Mês", 30, False),
    ("No ano", "YTD", False),
    ("12 meses", 365, False),
    ("3 anos a.a.", 3 * 365, True),
    ("5 anos a.a.", 5 * 365, True),
]
MAP_HORIZONS = ["Dia", "Semana", "Mês", "No ano", "12 meses"]

TILE_KEYS = [
    "IBOV",
    "BOVA11",
    "IFIX",
    "SMLL",
    "DIVO11",
    "IMAB5",
    "IRFM",
    "CDI",
    "USDBRL",
    "BTCUSD",
    "SPX",
    "NDX",
]
TABLE_KEYS = [
    "IBOV", "SMLL", "IDIV", "IFIX", "IMAB", "IMAB5", "IMAB5MAIS", "IRFM", "IHFA", "CDI", "IPCA_6",
    "BOVA11", "SMAL11", "DIVO11", "IVVB11", "B5P211", "LFTB11", "GOLD11", "HASH11",
    "USDBRL", "EURBRL", "BTCUSD", "BTCBRL", "SPX", "NDX", "VTI", "TLT", "GLD",
]  # fmt: skip


def period_returns(close: pd.Series) -> dict[str, float | None]:
    """Retorno (fração) do último valor contra cada horizonte; a.a. nos horizontes longos."""
    s = close.dropna()
    out: dict[str, float | None] = {}
    if len(s) < 2:
        return {name: None for name, _d, _a in HORIZONS}
    last_date, last = s.index[-1], float(s.iloc[-1])
    for name, days, annual in HORIZONS:
        if days == "D":
            ref = float(s.iloc[-2])
        else:
            cut = (
                pd.Timestamp(last_date.year, 1, 1) - timedelta(days=1)
                if days == "YTD"
                else last_date - timedelta(days=int(days))
            )
            before = s[s.index <= cut]
            if before.empty:
                out[name] = None
                continue
            ref = float(before.iloc[-1])
        if ref <= 0:
            out[name] = None
            continue
        r = last / ref - 1
        if annual and isinstance(days, int):
            r = (1 + r) ** (365.0 / days) - 1
        out[name] = r
    return out


@dataclass
class Row:
    key: str
    label: str
    last: float
    last_date: pd.Timestamp
    returns: dict[str, float | None]
    spark: pd.Series  # últimos ~3 meses
    live: bool = False  # inclui o pregão de hoje (provisório)


@dataclass
class MapCell:
    ticker: str
    name: str
    weight: float  # volume médio diário (R$)
    returns: dict[str, float | None]


@dataclass
class OverviewData:
    tiles: list[Row] = field(default_factory=list)
    table: list[Row] = field(default_factory=list)
    stock_map: list[MapCell] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


LiveFetch = Callable[[str], "pd.DataFrame | None"]


def _row(key: str, item: Item, live: LiveFetch | None) -> Row:
    close = item.close
    is_live = False
    if live is not None:
        # índices e ativos da B3 do painel: inclui o pregão de hoje (provisório)
        hist = History(
            HistorySpec(key, item.label, "local", key, item.unit, False),
            close.to_frame("close"),
            "",
        )
        newer = with_live_today(key, hist, fetch=live)
        if len(newer.frame) > len(close):
            close = newer.frame["close"]
            is_live = True
    start = close.index[-1] - timedelta(days=92)
    return Row(
        key,
        item.label,
        float(close.iloc[-1]),
        close.index[-1],
        period_returns(close),
        close[close.index >= start],
        is_live,
    )


def stock_map(store: DataStore, *, top: int = 40, live: LiveFetch | None = None) -> list[MapCell]:
    """Ações mais negociadas (volume médio de 3 meses), com retornos por horizonte já ajustados."""
    last = store.b3_range()[1]
    if last is None:
        return []
    rows = store.con.execute(
        "SELECT ticker, any_value(name), avg(volume) v FROM b3_daily WHERE date >= ? AND bdi = '02' AND especi NOT LIKE 'IBO%' "
        "GROUP BY ticker ORDER BY v DESC LIMIT ?",
        [last - timedelta(days=92), top],
    ).fetchall()
    cells = []
    for ticker, name, vol in rows:
        close = store.get_b3_adjusted(str(ticker))["close"]
        cells.append(MapCell(str(ticker), str(name), float(vol or 0), period_returns(close)))
    if live is not None:
        with ThreadPoolExecutor(max_workers=8) as pool:
            todays = list(pool.map(live, [c.ticker for c in cells]))
        for cell, today in zip(cells, todays, strict=True):
            if today is None or today.empty:
                continue
            close = store.get_b3_adjusted(cell.ticker)["close"]
            if today.index[-1] > close.index[-1]:
                cell.returns = period_returns(pd.concat([close, today["close"]]))
    return cells


def build_overview(
    store: DataStore, *, enable_yahoo: bool = False, live: LiveFetch | None = None
) -> OverviewData:
    data = OverviewData()
    cache: dict[str, Row | None] = {}

    def get(key: str) -> Row | None:
        if key not in cache:
            try:
                item = load_item(key, store, enable_yahoo=enable_yahoo)
                cache[key] = _row(key, item, live) if not item.is_rate else None
            except Exception:
                cache[key] = None
                data.missing.append(key)
        return cache[key]

    data.tiles = [r for k in TILE_KEYS if (r := get(k)) is not None]
    data.table = [r for k in TABLE_KEYS if (r := get(k)) is not None]
    data.stock_map = stock_map(store, live=live)
    return data
