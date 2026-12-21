"""Catálogo de indicadores do painel e de qual provedor vem cada um.

Política (docs/04-base-de-dados.md §2.2): fontes oficiais/abertas primeiro; o Yahoo é
opcional e só é consultado se o usuário ativar (decisão D-10).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Indicator:
    key: str
    label: str
    provider: str  # awesome | kraken | bcb | yahoo
    symbol: str  # identificador no provedor
    unit: str = ""  # "%" para taxas; vazio para preços/pontos
    decimals: int = 2
    optional: bool = False  # True = depende de provedor opcional


INDICATORS: dict[str, Indicator] = {
    i.key: i
    for i in [
        Indicator("IBOV", "Ibovespa", "yahoo", "^BVSP", decimals=0, optional=True),
        Indicator("USDBRL", "Dólar (USD/BRL)", "awesome", "USD-BRL", decimals=4),
        Indicator("BTCUSD", "Bitcoin (USD)", "kraken", "XBTUSD", decimals=0),
        Indicator("SPX", "S&P 500", "yahoo", "^GSPC", decimals=0, optional=True),
        Indicator("NDX", "Nasdaq Composite", "yahoo", "^IXIC", decimals=0, optional=True),
        Indicator("EURBRL", "Euro (EUR/BRL)", "awesome", "EUR-BRL", decimals=4),
        Indicator("BTCBRL", "Bitcoin (BRL)", "awesome", "BTC-BRL", decimals=0),
        Indicator("DXY", "Índice do dólar (DXY)", "yahoo", "DX-Y.NYB", optional=True),
        Indicator("GOLD", "Ouro (US$/oz, futuro)", "yahoo", "GC=F", decimals=0, optional=True),
        Indicator("ES", "S&P 500 futuro (ES)", "yahoo", "ES=F", decimals=0, optional=True),
        Indicator("UST10", "Treasury 10 anos", "yahoo", "^TNX", unit="%", optional=True),
        Indicator("CDI", "CDI (a.a.)", "bcb", "4389", unit="%"),
        Indicator("SELIC", "Selic meta (a.a.)", "bcb", "432", unit="%"),
        Indicator("IPCA12", "IPCA 12 meses", "bcb", "13522", unit="%"),
    ]
}

DEFAULT_PANEL: list[str] = list(INDICATORS)
