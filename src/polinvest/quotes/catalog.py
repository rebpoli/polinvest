"""Catálogo de indicadores do painel, agrupados, e de qual provedor vem cada um.

Política (docs/04-base-de-dados.md §2.2): fontes oficiais/abertas primeiro (B3, BCB,
AwesomeAPI, Kraken); o Yahoo é opcional e só é consultado se o usuário ativar (decisão D-10).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Indicator:
    key: str
    label: str
    provider: str  # awesome | kraken | bcb | yahoo | b3 | di1 (prazo) | di1c (contrato)
    symbol: str  # identificador no provedor (di1: prazo em anos)
    unit: str = ""  # "%" para taxas; vazio para preços/pontos
    decimals: int = 2
    optional: bool = False  # True = depende de provedor opcional
    group: str = ""
    tip: str = ""  # explicação curta (dica no painel)


def _y(
    key: str,
    label: str,
    symbol: str,
    group: str,
    *,
    unit: str = "",
    decimals: int = 2,
    tip: str = "",
) -> Indicator:
    return Indicator(key, label, "yahoo", symbol, unit, decimals, True, group, tip)


def _b3(key: str, label: str, group: str, *, decimals: int = 2, tip: str = "") -> Indicator:
    return Indicator(key, label, "b3", key, "", decimals, False, group, tip)


MONTH_CODES = "FGHJKMNQUVXZ"  # jan…dez, padrão da B3 (F = janeiro)


def _di_contracts(today: date | None = None) -> list[Indicator]:
    """Contratos de DI1 de janeiro mais negociados (rolam sozinhos a cada ano)."""
    year = (today or date.today()).year
    out = []
    for ahead in (1, 2, 3, 4, 5, 7, 9):
        y = year + ahead
        code = f"DI1F{y % 100:02d}"
        out.append(
            Indicator(
                code,
                f"{code} (jan/{y})",
                "di1c",
                code,
                "%",
                3,
                group="Juros Brasil",
                tip=f"Contrato de DI futuro da B3 com vencimento em janeiro de {y}: taxa pré "
                f"anual implícita até essa data.",
            )
        )
    return out


GROUPS = [
    "Brasil",
    "Juros Brasil",
    "ETFs B3",
    "EUA",
    "Juros EUA",
    "ETFs EUA",
    "Commodities",
    "Moedas e cripto",
]

INDICATORS: dict[str, Indicator] = {
    i.key: i
    for i in [
        # Brasil
        _b3("BOVA11", "BOVA11 (Ibovespa)", "Brasil", tip="ETF do Ibovespa: negociável, com candles oficiais"),
        _b3("IFIX", "IFIX", "Brasil", decimals=0, tip="Índice de fundos imobiliários"),
        _b3("SMLL", "Small caps (SMLL)", "Brasil", decimals=0),
        _b3("DIVO11", "DIVO11 (dividendos)", "Brasil", tip="ETF do IDIV: reinveste os dividendos na cota"),
        # índices só para gráficos e comparações (fora do painel padrão)
        _b3("IBOV", "Ibovespa", "Brasil", decimals=0, tip="Principal índice da B3"),
        _b3("IDIV", "Dividendos (IDIV)", "Brasil", decimals=0),
        # Juros Brasil
        Indicator("CDI", "CDI (a.a.)", "bcb", "4389", "%", group="Juros Brasil"),
        Indicator("SELIC", "Selic meta (a.a.)", "bcb", "432", "%", group="Juros Brasil"),
        Indicator("IPCA12", "IPCA 12 meses", "bcb", "13522", "%", group="Juros Brasil"),
        Indicator("BR1Y", "Juro pré 1 ano (DI1)", "di1", "1", "%", 3, group="Juros Brasil",
                  tip="Interpolado na curva de DI futuro (DI1) da B3"),
        Indicator("BR2Y", "Juro pré 2 anos (DI1)", "di1", "2", "%", 3, group="Juros Brasil"),
        Indicator("BR5Y", "Juro pré 5 anos (DI1)", "di1", "5", "%", 3, group="Juros Brasil"),
        Indicator("BR10Y", "Juro pré 10 anos (DI1)", "di1", "10", "%", 3, group="Juros Brasil"),
        *_di_contracts(),
        # ETFs B3
        _b3("SMAL11", "SMAL11 (small caps)", "ETFs B3"),
        _b3("IVVB11", "IVVB11 (S&P 500 em R$)", "ETFs B3"),
        _b3("B5P211", "B5P211 (IMA-B 5)", "ETFs B3"),
        _b3("IMAB11", "IMAB11 (IMA-B)", "ETFs B3"),
        _b3("IRFM11", "IRFM11 (prefixados)", "ETFs B3"),
        _b3("LFTB11", "LFTB11 (Tesouro Selic)", "ETFs B3"),
        _b3("FIXA11", "FIXA11 (pré 3 anos)", "ETFs B3"),
        _b3("GOLD11", "GOLD11 (ouro)", "ETFs B3"),
        _b3("HASH11", "HASH11 (cripto)", "ETFs B3"),
        # EUA
        _y("SPX", "S&P 500", "^GSPC", "EUA", decimals=0),
        _y("NDX", "Nasdaq Composite", "^IXIC", "EUA", decimals=0),
        _y("ES", "S&P 500 futuro (ES)", "ES=F", "EUA", decimals=0),
        _y("VIX", "VIX (volatilidade)", "^VIX", "EUA", tip="Volatilidade implícita do S&P 500"),
        _y("DXY", "Índice do dólar (DXY)", "DX-Y.NYB", "EUA"),
        # Juros EUA
        _y("US3M", "Treasury 3 meses", "^IRX", "Juros EUA", unit="%", decimals=3),
        _y("US5Y", "Treasury 5 anos", "^FVX", "Juros EUA", unit="%", decimals=3),
        _y("US10Y", "Treasury 10 anos", "^TNX", "Juros EUA", unit="%", decimals=3),
        _y("US30Y", "Treasury 30 anos", "^TYX", "Juros EUA", unit="%", decimals=3),
        # ETFs EUA
        _y("VTI", "VTI (ações EUA total)", "VTI", "ETFs EUA"),
        _y("VXUS", "VXUS (ações fora dos EUA)", "VXUS", "ETFs EUA"),
        _y("VNQ", "VNQ (imobiliário EUA)", "VNQ", "ETFs EUA"),
        _y("BND", "BND (renda fixa EUA total)", "BND", "ETFs EUA"),
        _y("VGIT", "VGIT (Treasuries 3–10 anos)", "VGIT", "ETFs EUA"),
        _y("TLT", "TLT (Treasuries 20+ anos)", "TLT", "ETFs EUA"),
        _y("TIP", "TIP (Treasuries c/ inflação)", "TIP", "ETFs EUA"),
        _y("SGOV", "SGOV (T-Bills 0–3 meses)", "SGOV", "ETFs EUA"),
        _y("GLD", "GLD (ouro)", "GLD", "ETFs EUA"),
        # Commodities
        _y("UKOIL", "Petróleo Brent (UKOIL)", "BZ=F", "Commodities"),
        _y("USOIL", "Petróleo WTI (USOIL)", "CL=F", "Commodities"),
        _y("TIO", "Minério de ferro 62% (TIO)", "TIO=F", "Commodities",
           tip="Futuro de minério 62% Fe CFR China, em US$/t (equivale ao TIO2! do TradingView)"),
        _y("GOLD", "Ouro (US$/oz)", "GC=F", "Commodities", decimals=0),
        _y("COPPER", "Cobre (US$/lb)", "HG=F", "Commodities", decimals=3),
        # Moedas e cripto
        Indicator("USDBRL", "Dólar (USD/BRL)", "awesome", "USD-BRL", decimals=4, group="Moedas e cripto"),
        Indicator("EURBRL", "Euro (EUR/BRL)", "awesome", "EUR-BRL", decimals=4, group="Moedas e cripto"),
        Indicator("BTCUSD", "Bitcoin (USD)", "kraken", "XBTUSD", decimals=0, group="Moedas e cripto"),
        Indicator("BTCBRL", "Bitcoin (BRL)", "awesome", "BTC-BRL", decimals=0, group="Moedas e cripto"),
    ]
}  # fmt: skip

HIDDEN_FROM_PANEL = {"IBOV", "IDIV"}  # o painel mostra BOVA11 e DIVO11 no lugar
DEFAULT_PANEL: list[str] = [k for k in INDICATORS if k not in HIDDEN_FROM_PANEL]
