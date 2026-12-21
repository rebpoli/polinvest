"""Catálogo das séries da base local: o que é cada série, de onde vem e como validar."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import StrEnum


class Kind(StrEnum):
    RATE_DAILY_PCT = "rate_daily_pct"  # % ao dia (ex.: CDI diário)
    RATE_MONTHLY_PCT = "rate_monthly_pct"  # % no mês (ex.: IPCA mensal)
    RATE_ANNUAL_PCT = "rate_annual_pct"  # % ao ano (ex.: meta Selic)
    PRICE = "price"  # preço/cotação (ex.: PTAX)
    INDEX_LEVEL = "index_level"  # número-índice (ex.: Ibovespa)

    @property
    def compounds(self) -> bool:
        """Taxas por período podem ser acumuladas num índice."""
        return self in (Kind.RATE_DAILY_PCT, Kind.RATE_MONTHLY_PCT)


@dataclass(frozen=True)
class SeriesSpec:
    series_id: str
    name: str
    source: str  # bcb | tesouro | b3 | ...
    source_code: str  # código na fonte
    kind: Kind
    unit: str
    frequency: str  # D | M
    currency: str  # BRL | USD | -
    start: date  # primeira data disponível na fonte
    license: str
    description: str = ""
    min_value: float | None = None
    max_value: float | None = None


BCB_LICENSE = "ODbL (dados abertos do Banco Central)"

SERIES: dict[str, SeriesSpec] = {
    s.series_id: s
    for s in [
        SeriesSpec(
            "CDI", "CDI diário", "bcb", "12", Kind.RATE_DAILY_PCT, "% a.d.", "D", "BRL",
            date(1986, 3, 6), BCB_LICENSE,
            "Taxa DI (CDI) diária. Referência de 'livre de risco' em BRL.",
            min_value=0.0, max_value=5.0,
        ),
        SeriesSpec(
            "SELIC", "Selic diária", "bcb", "11", Kind.RATE_DAILY_PCT, "% a.d.", "D", "BRL",
            date(1986, 6, 4), BCB_LICENSE, "Taxa Selic efetiva diária.",
            min_value=0.0, max_value=5.0,
        ),
        SeriesSpec(
            "SELIC_META", "Selic meta", "bcb", "432", Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL",
            date(1999, 3, 5), BCB_LICENSE,
            "Meta definida pelo Copom. A fonte preenche datas futuras, que são descartadas.",
            min_value=0.0, max_value=60.0,
        ),
        SeriesSpec(
            "IPCA", "IPCA mensal", "bcb", "433", Kind.RATE_MONTHLY_PCT, "% a.m.", "M", "BRL",
            date(1980, 1, 1), BCB_LICENSE, "Inflação oficial (IBGE), variação mensal.",
            min_value=-5.0, max_value=100.0,
        ),
        SeriesSpec(
            "IPCA_6", "IPCA + 6% a.a.", "derivado", "IPCA (433) + 6% a.a.", Kind.RATE_MONTHLY_PCT,
            "% a.m.", "M", "BRL", date(1980, 1, 1), "derivada de dados ODbL do Banco Central",
            "Referência de juro real: inflação mais 6% ao ano, composta mês a mês "
            "((1 + IPCA) × 1,06^(1/12) − 1). Meta comum de longo prazo (previdência, NTN-B).",
            min_value=-5.0, max_value=100.0,
        ),
        SeriesSpec(
            "IGPM", "IGP-M mensal", "bcb", "189", Kind.RATE_MONTHLY_PCT, "% a.m.", "M", "BRL",
            date(1989, 6, 1), BCB_LICENSE, "Índice Geral de Preços do Mercado (FGV).",
            min_value=-10.0, max_value=100.0,
        ),
        SeriesSpec(
            "PTAX_USD", "Dólar PTAX venda", "bcb", "1", Kind.PRICE, "BRL por USD", "D", "BRL",
            date(1984, 11, 28), BCB_LICENSE,
            "Taxa de câmbio livre, dólar (venda). Antes de 01/07/1994 está em moedas antigas "
            "(cruzeiro, cruzado...): use para conversão só a partir do Plano Real.",
            min_value=0.0,
        ),
    ]
}  # fmt: skip
