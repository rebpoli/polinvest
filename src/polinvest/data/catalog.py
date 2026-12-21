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
B3_LICENSE = "dados públicos da B3 (uso pessoal; sem redistribuição)"
ANBIMA_LICENSE = "dados públicos da ANBIMA (uso pessoal; sem redistribuição)"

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
        # --- Curva de juros sintética (prazo constante), derivada do Tesouro Direto ---
        SeriesSpec(
            "BR1Y", "Juro pré 1 ano (BR1Y)", "derivado", "título prefixado mais próximo de 1a",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Taxa do título prefixado do Tesouro Direto (LTN/NTN-F) com prazo mais próximo de "
            "1 ano, como o TVC:BR1Y do TradingView: segue um título real e troca quando "
            "surge um vencimento mais próximo (pequenos saltos nas trocas).",
            min_value=0.0, max_value=60.0,
        ),
        SeriesSpec(
            "BR1Y_CM", "Juro pré 1 ano, prazo constante", "derivado", "Tesouro Prefixado interpolado 1a",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Taxa prefixada interpolada exatamente em 1 ano entre os títulos do dia (sem saltos de "
            "troca). Só existe quando há títulos mais curtos e mais longos que o prazo.",
            min_value=0.0, max_value=60.0,
        ),
        SeriesSpec(
            "BR2Y", "Juro pré 2 anos (BR2Y)", "derivado", "título prefixado mais próximo de 2a",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Taxa do título prefixado do Tesouro Direto (LTN/NTN-F) com prazo mais próximo de "
            "2 anos, como o TVC:BR2Y do TradingView: segue um título real e troca quando "
            "surge um vencimento mais próximo (pequenos saltos nas trocas).",
            min_value=0.0, max_value=60.0,
        ),
        SeriesSpec(
            "BR2Y_CM", "Juro pré 2 anos, prazo constante", "derivado", "Tesouro Prefixado interpolado 2a",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Taxa prefixada interpolada exatamente em 2 anos entre os títulos do dia (sem saltos de "
            "troca). Só existe quando há títulos mais curtos e mais longos que o prazo.",
            min_value=0.0, max_value=60.0,
        ),
        SeriesSpec(
            "BR5Y", "Juro pré 5 anos (BR5Y)", "derivado", "título prefixado mais próximo de 5a",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Taxa do título prefixado do Tesouro Direto (LTN/NTN-F) com prazo mais próximo de "
            "5 anos, como o TVC:BR5Y do TradingView: segue um título real e troca quando "
            "surge um vencimento mais próximo (pequenos saltos nas trocas).",
            min_value=0.0, max_value=60.0,
        ),
        SeriesSpec(
            "BR5Y_CM", "Juro pré 5 anos, prazo constante", "derivado", "Tesouro Prefixado interpolado 5a",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Taxa prefixada interpolada exatamente em 5 anos entre os títulos do dia (sem saltos de "
            "troca). Só existe quando há títulos mais curtos e mais longos que o prazo.",
            min_value=0.0, max_value=60.0,
        ),
        SeriesSpec(
            "BR10Y", "Juro pré 10 anos (BR10Y)", "derivado", "título prefixado mais próximo de 10a",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Taxa do título prefixado do Tesouro Direto (LTN/NTN-F) com prazo mais próximo de "
            "10 anos, como o TVC:BR10Y do TradingView: segue um título real e troca quando "
            "surge um vencimento mais próximo (pequenos saltos nas trocas).",
            min_value=0.0, max_value=60.0,
        ),
        SeriesSpec(
            "BR10Y_CM", "Juro pré 10 anos, prazo constante", "derivado", "Tesouro Prefixado interpolado 10a",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Taxa prefixada interpolada exatamente em 10 anos entre os títulos do dia (sem saltos de "
            "troca). Só existe quando há títulos mais curtos e mais longos que o prazo.",
            min_value=0.0, max_value=60.0,
        ),
        SeriesSpec(
            "BR5Y_REAL", "Juro real 5 anos (IPCA+)", "derivado", "Tesouro IPCA+, prazo constante 5a",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Juro real (acima do IPCA) para 5 anos, interpolado entre os títulos IPCA+ do Tesouro "
            "Direto. Só existe nas datas em que havia títulos mais curtos e mais longos que 5 anos.",
            min_value=-10.0, max_value=30.0,
        ),
        SeriesSpec(
            "BR10Y_REAL", "Juro real 10 anos (IPCA+)", "derivado", "Tesouro IPCA+, prazo constante 10a",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Juro real (acima do IPCA) para 10 anos, interpolado entre os títulos IPCA+ do Tesouro "
            "Direto. Só existe nas datas em que havia títulos mais curtos e mais longos que 10 anos.",
            min_value=-10.0, max_value=30.0,
        ),
        SeriesSpec(
            "BR20Y_REAL", "Juro real 20 anos (IPCA+)", "derivado", "Tesouro IPCA+, prazo constante 20a",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Juro real (acima do IPCA) para 20 anos, interpolado entre os títulos IPCA+ do Tesouro "
            "Direto. Só existe nas datas em que havia títulos mais curtos e mais longos que 20 anos.",
            min_value=-10.0, max_value=30.0,
        ),
        SeriesSpec(
            "BR30Y_REAL", "Juro real 30 anos (IPCA+)", "derivado", "Tesouro IPCA+, prazo constante 30a",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Juro real (acima do IPCA) para 30 anos, interpolado entre os títulos IPCA+ do Tesouro "
            "Direto. Só existe nas datas em que havia títulos mais curtos e mais longos que 30 anos.",
            min_value=-10.0, max_value=30.0,
        ),
        SeriesSpec(
            "BEI5Y", "Inflação implícita 5 anos", "derivado", "BR5Y vs BR5Y_REAL",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Inflação anual que o mercado embute nos títulos: (1 + pré) / (1 + real) − 1, "
            "no prazo de 5 anos (inclui prêmio de risco inflacionário).",
            min_value=-5.0, max_value=40.0,
        ),
        SeriesSpec(
            "BEI10Y", "Inflação implícita 10 anos", "derivado", "BR10Y vs BR10Y_REAL",
            Kind.RATE_ANNUAL_PCT, "% a.a.", "D", "BRL", date(2004, 12, 31), "derivada de dados ODbL do Tesouro Transparente",
            "Inflação anual que o mercado embute nos títulos: (1 + pré) / (1 + real) − 1, "
            "no prazo de 10 anos (inclui prêmio de risco inflacionário).",
            min_value=-5.0, max_value=40.0,
        ),
        # --- B3: índices de ações e fundos imobiliários (só fechamento) ---
        SeriesSpec(
            "IBOV", "Ibovespa", "b3", "IBOV", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(1968, 1, 2), B3_LICENSE,
            "Principal índice da bolsa brasileira (retorno total: reinveste proventos). Ajustado "
            "pelas 11 divisões de escala de 1983–1997 para ficar contínuo.",
            min_value=0.0,
        ),
        SeriesSpec(
            "IFIX", "IFIX (fundos imobiliários)", "b3", "IFIX", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2010, 12, 30), B3_LICENSE, "Índice de fundos imobiliários (retorno total).",
            min_value=0.0,
        ),
        SeriesSpec(
            "IDIV", "IDIV (dividendos)", "b3", "IDIV", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2005, 12, 30), B3_LICENSE, "Ações com maior retorno em dividendos.",
            min_value=0.0,
        ),
        SeriesSpec(
            "SMLL", "SMLL (small caps)", "b3", "SMLL", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2008, 1, 2), B3_LICENSE, "Empresas de menor capitalização.",
            min_value=0.0,
        ),
        # --- ANBIMA: índices de renda fixa e de fundos ---
        SeriesSpec(
            "IMAB", "IMA-B", "anbima", "IMAB", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2000, 1, 1), ANBIMA_LICENSE, "Títulos públicos atrelados ao IPCA (NTN-B), todos os prazos.",
            min_value=0.0,
        ),
        SeriesSpec(
            "IMAB5", "IMA-B 5", "anbima", "IMAB5", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2000, 1, 1), ANBIMA_LICENSE, "NTN-B com vencimento em até 5 anos (menor oscilação).",
            min_value=0.0,
        ),
        SeriesSpec(
            "IMAB5MAIS", "IMA-B 5+", "anbima", "IMAB5MAIS", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2000, 1, 1), ANBIMA_LICENSE, "NTN-B com vencimento acima de 5 anos (mais sensível a juros).",
            min_value=0.0,
        ),
        SeriesSpec(
            "IMAS", "IMA-S", "anbima", "IMAS", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2000, 1, 1), ANBIMA_LICENSE, "Títulos pós-fixados à Selic (LFT / Tesouro Selic).",
            min_value=0.0,
        ),
        SeriesSpec(
            "IMAGERAL", "IMA-Geral", "anbima", "IMAGERAL", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2000, 1, 1), ANBIMA_LICENSE, "Carteira de todos os títulos públicos federais.",
            min_value=0.0,
        ),
        SeriesSpec(
            "IMAGERALEXC", "IMA-Geral ex-C", "anbima", "IMAGERALEXC", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2000, 1, 1), ANBIMA_LICENSE, "IMA-Geral sem títulos atrelados ao IGP-M.",
            min_value=0.0,
        ),
        SeriesSpec(
            "IRFM", "IRF-M", "anbima", "IRFM", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2000, 1, 1), ANBIMA_LICENSE, "Títulos públicos prefixados (LTN e NTN-F), todos os prazos.",
            min_value=0.0,
        ),
        SeriesSpec(
            "IRFM1", "IRF-M 1", "anbima", "IRFM1", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2000, 1, 1), ANBIMA_LICENSE, "Prefixados com vencimento em até 1 ano.",
            min_value=0.0,
        ),
        SeriesSpec(
            "IRFM1MAIS", "IRF-M 1+", "anbima", "IRFM1MAIS", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2000, 1, 1), ANBIMA_LICENSE, "Prefixados com vencimento acima de 1 ano.",
            min_value=0.0,
        ),
        SeriesSpec(
            "IDKAIPCA2A", "IDKA IPCA 2A", "anbima", "IDKAIPCA2A", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2000, 1, 1), ANBIMA_LICENSE, "Carteira sintética IPCA com prazo constante de 2 anos.",
            min_value=0.0,
        ),
        SeriesSpec(
            "IDKAPRE1A", "IDKA Pré 1A", "anbima", "IDKAPRE1A", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2000, 1, 1), ANBIMA_LICENSE, "Carteira sintética prefixada com prazo constante de 1 ano.",
            min_value=0.0,
        ),
        SeriesSpec(
            "IHFA", "IHFA (multimercados)", "anbima", "IHFA", Kind.INDEX_LEVEL, "pontos", "D", "BRL",
            date(2000, 1, 1), ANBIMA_LICENSE, "Índice de fundos multimercado da ANBIMA (líquido de taxas).",
            min_value=0.0,
        ),
    ]
}  # fmt: skip
