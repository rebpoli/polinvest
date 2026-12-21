"""Catálogo para montar carteiras: todos os ativos que o simulador sabe carregar, por tipo.

Alimenta o mosaico da tela "Nova carteira": cada item traz o tipo (filtro), um tamanho
(área no mosaico: volume negociado na B3, patrimônio dos fundos; índices com tamanho fixo) e o
retorno de 12 meses (cor). Tudo da base local; nada é buscado na rede.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from polinvest.data.store import DataStore
from polinvest.market.universe import (
    _EXTRA_ETFS,
    DEFAULT_UNIVERSE,
    FUND_PREFIX,
    US_UNIVERSE,
    Asset,
    _load,
    _stamp,
)

KINDS = ("Índices", "ETFs", "Ações", "FIIs", "Fundos", "Exterior")
KIND_TIPS = {
    "Índices": "Índices de referência e taxas (CDI, IMA-B, Ibovespa…): retorno total, sem custos.",
    "ETFs": "Fundos de índice negociados na B3; antes do início, alongados pelo índice.",
    "Ações": "Ações mais negociadas da B3 (preço; proventos não reinvestidos).",
    "FIIs": "Fundos imobiliários mais negociados da B3 (preço; rendimentos não reinvestidos).",
    "Fundos": "Fundos com cotas na CVM, os maiores por patrimônio (cota já líquida de taxas).",
    "Exterior": "ETFs americanos em US$ (provedor opcional Yahoo).",
}


@dataclass(frozen=True)
class CatalogItem:
    asset: Asset
    kind: str  # um de KINDS
    size: float  # área relativa dentro do tipo (volume R$/dia, PL…)
    ret_12m: float | None  # fração (0,12 = 12%)
    detail: str = ""  # linha extra da dica

    @property
    def key(self) -> str:
        return self.asset.key


def _ret_12m_level(
    key: str, store: DataStore, stamp: tuple[object, ...], yahoo: bool
) -> float | None:
    try:
        level = _load(key, store, chain=True, enable_yahoo=yahoo, stamp=stamp).level
    except Exception:  # sem dado: o item entra sem cor
        return None
    if level.empty:
        return None
    last = level.index[-1]
    past = level[: last - pd.Timedelta(days=365)]
    if past.empty:
        return None
    return float(level.iloc[-1] / past.iloc[-1] - 1.0)


def _b3_top(store: DataStore, bdi: str, limit: int) -> list[tuple[str, str, float, float | None]]:
    """(ticker, nome, volume médio R$/dia nos últimos ~3 meses, retorno de preço em 12 meses)."""
    try:
        rows = store.con.execute(
            """WITH last AS (SELECT max(date) AS d FROM b3_daily),
                    recent AS (
                        SELECT ticker, any_value(name) AS name, avg(volume) AS vol,
                               arg_max(close, date) AS close_now
                        FROM b3_daily, last
                        WHERE bdi = ? AND date > last.d - 92
                        GROUP BY ticker),
                    past AS (
                        SELECT ticker, arg_max(close, date) AS close_then
                        FROM b3_daily, last
                        WHERE bdi = ? AND date <= last.d - 365 AND date > last.d - 400
                        GROUP BY ticker)
               SELECT r.ticker, r.name, r.vol, r.close_now / p.close_then - 1
               FROM recent r LEFT JOIN past p USING (ticker)
               WHERE r.vol > 0
               ORDER BY r.vol DESC LIMIT ?""",
            [bdi, bdi, limit],
        ).fetchall()
    except Exception:  # base sem cotações da B3
        return []
    return [
        (str(t), str(n or "").strip(), float(v), None if r is None else float(r))
        for t, n, v, r in rows
    ]


def _funds_top(store: DataStore, limit: int) -> list[CatalogItem]:
    try:
        rows = store.con.execute(
            """SELECT s.fund_id, coalesce(nullif(l.fantasy_name, ''), r.name, s.fund_id),
                      coalesce(r.classe_anbima, ''), s.pl, s.ret_12m
               FROM fund_stats s
               LEFT JOIN fund_registry r ON r.fund_id = split_part(s.fund_id, '-', 1)
               LEFT JOIN fund_lamina l ON l.fund_id = split_part(s.fund_id, '-', 1)
               WHERE s.pl > 0 AND s.last_date >= (SELECT max(last_date) FROM fund_stats) - 45
               ORDER BY s.pl DESC LIMIT ?""",
            [limit],
        ).fetchall()
    except Exception:  # base antiga sem as tabelas de fundos
        return []
    out = []
    for fid, name, classe, pl, ret in rows:
        name = str(name)
        label = name if len(name) <= 48 else name[:46] + "…"
        note = f"fundo, CNPJ {fid}" + (f", {classe}" if classe else "")
        ret_f = None if ret is None or pd.isna(ret) else float(ret)
        if ret_f is not None and abs(ret_f) > 1.5:  # ret_12m guardado em %
            ret_f /= 100.0
        out.append(
            CatalogItem(
                Asset(f"{FUND_PREFIX}{fid}", label, "Fundos", "BRL", note=note),
                "Fundos",
                float(pl),
                ret_f,
                f"PL R$ {float(pl) / 1e6:,.0f} mi".replace(",", "."),
            )
        )
    return out


def build_catalog(
    store: DataStore,
    *,
    enable_yahoo: bool = False,
    max_stocks: int = 120,
    max_fiis: int = 60,
    max_funds: int = 200,
) -> list[CatalogItem]:
    """Monta o catálogo (lento: lê a base; chame fora da thread da interface)."""
    stamp = _stamp(store)
    items: list[CatalogItem] = []
    seen: set[str] = set()

    def add(item: CatalogItem) -> None:
        if item.key not in seen:
            seen.add(item.key)
            items.append(item)

    # índices e taxas: tamanho fixo (não há "volume" comparável)
    for a in DEFAULT_UNIVERSE:
        if a.proxy is None:
            ret = _ret_12m_level(a.key, store, stamp, enable_yahoo)
            if ret is not None or a.key == "IPCA_6":
                add(CatalogItem(a, "Índices", 1.0, ret))
    for key, label, group in (
        ("IBOV", "Ibovespa", "Ações Brasil"),
        ("SMLL", "Small caps (SMLL)", "Ações Brasil"),
        ("IDIV", "Dividendos (IDIV)", "Ações Brasil"),
        ("SELIC", "Selic", "Caixa"),
    ):
        ret = _ret_12m_level(key, store, stamp, enable_yahoo)
        if ret is not None:
            add(
                CatalogItem(
                    Asset(key, label, group, "BRL", note="índice da base local"),
                    "Índices",
                    1.0,
                    ret,
                )
            )

    # ETFs: os curados (com índice para alongar) + os mais negociados da B3
    etf_rows = {t: (n, v, r) for t, n, v, r in _b3_top(store, "14", 80)}
    for a in [*DEFAULT_UNIVERSE, *_EXTRA_ETFS]:
        if a.proxy is not None and a.currency == "BRL":
            n, v, r = etf_rows.get(a.key, ("", 0.0, None))
            if r is None:
                r = _ret_12m_level(a.key, store, stamp, enable_yahoo)
            add(CatalogItem(a, "ETFs", max(v, 1.0), r, f"índice para alongar: {a.proxy}"))
    for t, (n, v, r) in etf_rows.items():
        add(CatalogItem(_b3_asset(t, n, "ETF"), "ETFs", v, r, _vol_text(v)))

    for t, n, v, r in _b3_top(store, "02", max_stocks):
        add(CatalogItem(_b3_asset(t, n, "ação"), "Ações", v, r, _vol_text(v)))
    for t, n, v, r in _b3_top(store, "12", max_fiis):
        add(CatalogItem(_b3_asset(t, n, "fundo imobiliário"), "FIIs", v, r, _vol_text(v)))
    for item in _funds_top(store, max_funds):
        add(item)
    if enable_yahoo:
        for a in US_UNIVERSE:
            add(CatalogItem(a, "Exterior", 1.0, _ret_12m_level(a.key, store, stamp, True)))

    # ETFs sem volume (fora do top) ficam com o menor tamanho do tipo
    return items


def _b3_asset(ticker: str, name: str, what: str) -> Asset:
    group = {"ação": "Ações Brasil", "fundo imobiliário": "Imobiliário"}.get(what, "Ações Brasil")
    label = f"{ticker} — {name.title()}" if name else ticker
    return Asset(ticker, label, group, "BRL", note=f"{what} (B3)")


def _vol_text(v: float) -> str:
    return (
        f"volume médio R$ {v / 1e6:,.1f} mi/dia".replace(",", "X")
        .replace(".", ",")
        .replace("X", ".")
    )
