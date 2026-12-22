"""Mapa de exposições a riscos: cada ativo recebe um vetor (um número por risco) e a carteira é a
soma ponderada pelos pesos. As exposições **não somam 100%**: IVVB11 é 100% bolsa, 100% dólar e
100% renda variável EUA ao mesmo tempo.

É a base da "Aversão a riscos" do Perfil: cada risco tem um nível que vira um limite da carteira
(``LIMITS``); o Otimizador descarta quem passa dele. A lista é curta de propósito — só o que dá
para classificar com confiança a partir dos dados que temos (``EXPOSURES``):

=================  =====================================================  ================
risco              o que mede                                             limite
=================  =====================================================  ================
bolsa              % em ações (de qualquer país; FIIs e REITs não)        até X%
dolar              % fora do Brasil ou em moeda estrangeira (inclui ouro  até X%
                   em US$, PTAX, cripto)
rv_eua             % em ações americanas (IVVB11, S&P 500, Nasdaq, BDRs)  até X%
                   — conta também em bolsa e dólar
duration_br        duration dos juros brasileiros, em **anos** (soma      até X anos
                   ponderada da duration de cada ativo)
ipca               % indexado à inflação (NTN-B, IMA-B…): **proteção**    **ao menos** X%
credito_privado    % em crédito privado (debêntures, CRI/CRA, FIDC)       até X%
liquidez           % com resgate > 30 dias, carência ou previdência       até X%
cripto             % em criptoativos (HASH11, BTC, fundos de cripto)      até X%
concentracao       maior peso de um ativo **e** de uma gestora (fundos    até X%
                   da mesma gestora somados; o caixa CDI/Selic não conta)
=================  =====================================================  ================

**Regra geral**: dado faltando conta como EXPOSTO (o limite nunca é furado por falta de dado) e
fica marcado "estimada"; para o IPCA, que é mínimo, falta de dado conta como NÃO protegido.

Como cada ativo é classificado (com a ORIGEM de cada número):

* **Índices, taxas e ETFs** — tabela curada (``TABLE``), origem "tabela". ETFs curados herdam o
  vetor do índice que replicam. Duration dos índices ANBIMA (IMA, IRF-M): a do último dia nos
  arquivos da ANBIMA já baixados (coluna "Duration (d.u.)" ÷ 252, ``index_durations``); sem eles,
  a tabela ``DURATION_TABLE`` (valores de 18/12/2026).
* **Tickers** fora da tabela: BDRs (final 32–35, 39) → ações EUA; o resto pelo grupo do ativo.
* **Fundos** ("FI:<cnpj>") — hierarquia, da fonte mais direta para a mais indireta:

  1. **carteira** (CDA da CVM, aberta através dos fundos investidos): ações → bolsa; exterior →
     dólar; crédito privado → crédito; títulos públicos com vencimento (maiores posições) →
     duration (LTN e NTN-B Principal: prazo; NTN-B/NTN-F: duration de Macaulay com cupom ≈ taxa;
     LFT e compromissadas: 0) e IPCA (NTN-B, NTN-C). Bancos e crédito contam como pós-fixados.
     Só vale se ao menos 60% da carteira é conhecida.
  2. **lâmina**: % máximo em exterior e em crédito privado (é o **limite** do regulamento, um teto
     — conta como estimativa) e prazos de cotização + pagamento (liquidez).
  3. **classe** ANBIMA / CVM e **nome**: ações → bolsa; "Invest. no Exterior", "Cambial" → dólar;
     "Crédito Livre" → crédito; "Indexados"/"Data Alvo" → IPCA e duration do IMA-B;
     "Duração Baixa/Média/Alta" → duration; "Balanceados" → fração em bolsa; previdência →
     liquidez; nome com S&P/Nasdaq/EUA/BDR → renda variável EUA; cripto/bitcoin → cripto.
  4. **regressão** de estilo (``fund_style``, estilo Sharpe: CDI, IRF-M 1+, IMA-B 5, IMA-B 5+,
     Ibovespa, SMLL, IFIX e dólar): pesos de estilo × vetor de cada índice. Fonte de duration e
     IPCA quando a carteira não diz, e checagem cruzada (divergência grande vira aviso).
  5. **extrato** (``fund_extrato``): prazo de resgate e carência → liquidez.

  A primeira fonte que informa um risco decide, com uma exceção: a CDA não enxerga derivativos
  (dólar futuro, índice futuro, DI futuro), então para dólar, bolsa e duration a classe ou a
  regressão substituem a carteira quando indicam bem mais (``DERIVATIVE_BLIND``).

Medida × estimada: "carteira", "tabela", "extrato", "anbima" e os prazos da lâmina são
**medidos**; "classe", "nome", "regressão", "grupo", os limites da lâmina e "sem dado" são
**estimados** (``MEASURED``).
"""

from __future__ import annotations

import math
import re
import unicodedata
import warnings
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from polinvest.data.store import DataStore


@dataclass(frozen=True)
class Exposure:
    key: str
    label: str
    short: str  # explicação curta (dica do mouse)
    unit: str = "%"  # "%" (fração da carteira) ou "anos"
    kind: str = "max"  # "max" (até X) ou "min" (ao menos X: proteção)


EXPOSURES: list[Exposure] = [
    Exposure("bolsa", "Bolsa", "Ações e fundos de ações, de qualquer país (FIIs e REITs não "
             "contam)."),
    Exposure("dolar", "Dólar / exterior", "Fora do Brasil ou em moeda estrangeira: IVVB11, ouro "
             "em US$, dólar PTAX, cripto, fundos com parte no exterior."),
    Exposure("rv_eua", "Renda variável EUA", "Ações americanas: IVVB11, S&P 500, Nasdaq, BDRs e "
             "fundos de ações dos EUA. Contam também em bolsa e em dólar."),
    Exposure("duration_br", "Juros (duration Brasil)", "Sensibilidade aos juros brasileiros, em "
             "anos: quanto maior, mais a carteira perde quando os juros sobem (IMA-B 5+ ≈ 9 anos, "
             "IMA-B 5 ≈ 2, CDI = 0).", unit="anos"),
    Exposure("ipca", "Inflação (IPCA)", "Parte indexada à inflação (Tesouro IPCA+/NTN-B, IMA-B): "
             "proteção. O nível pede um MÍNIMO.", kind="min"),
    Exposure("credito_privado", "Crédito privado", "Debêntures, CRI/CRA, FIDC: risco de calote "
             "de empresas."),
    Exposure("liquidez", "Liquidez", "Dinheiro que demora a voltar: resgate em mais de 30 dias, "
             "carência ou previdência (resgate do plano com carência e IR)."),
    Exposure("cripto", "Cripto", "Criptoativos: HASH11, bitcoin, ETFs e fundos de cripto. "
             "Contam também em dólar."),
]  # fmt: skip
KEYS: list[str] = [e.key for e in EXPOSURES]
BY_KEY: dict[str, Exposure] = {e.key: e for e in EXPOSURES}
LABEL: dict[str, str] = {e.key: e.label for e in EXPOSURES}
CONCENTRATION = "concentracao"
CONCENTRATION_LABEL = "Concentração"
CONCENTRATION_SHORT = (
    "Peso máximo de um único ativo e de uma única gestora (fundos da mesma gestora somados). O "
    "caixa — CDI, Selic, Tesouro Selic — não conta: não tem risco de emissor nem de gestor."
)
# caixa "puro" (taxa ou índice, sem gestor nem emissor privado): fora do teto de concentração
CONCENTRATION_EXEMPT: frozenset[str] = frozenset({"CDI", "SELIC", "IMAS", "LFTB11", "SGOV"})
ALL_KEYS: list[str] = [*KEYS, CONCENTRATION]

# ------------------------------------------------------------------ níveis → limites

LEVELS: tuple[str, ...] = ("evitar", "pouca", "moderada", "sem_limite")
MIN_LEVELS: tuple[str, ...] = ("sem_exigencia", "alguma", "boa", "alta")
LEVEL_TEXT: dict[str, str] = {
    "evitar": "evitar", "pouca": "pouca", "moderada": "moderada", "sem_limite": "sem limite",
    "sem_exigencia": "sem exigência", "alguma": "alguma", "boa": "boa", "alta": "alta",
}  # fmt: skip
NO_LIMIT = "sem_limite"
NO_FLOOR = "sem_exigencia"

# Limite de cada nível, por risco: teto ("até", fração ou anos), ou piso ("ao menos") no IPCA.
# Concentração: peso máximo de um ativo e de uma gestora. O último nível não restringe.
LIMITS: dict[str, dict[str, float]] = {
    "bolsa": {"evitar": 0.0, "pouca": 0.15, "moderada": 0.40, "sem_limite": math.inf},
    "dolar": {"evitar": 0.0, "pouca": 0.10, "moderada": 0.30, "sem_limite": math.inf},
    "rv_eua": {"evitar": 0.0, "pouca": 0.15, "moderada": 0.40, "sem_limite": math.inf},
    "duration_br": {"evitar": 0.5, "pouca": 2.0, "moderada": 4.0, "sem_limite": math.inf},
    "ipca": {"sem_exigencia": 0.0, "alguma": 0.10, "boa": 0.25, "alta": 0.40},
    "credito_privado": {"evitar": 0.0, "pouca": 0.10, "moderada": 0.30, "sem_limite": math.inf},
    "liquidez": {"evitar": 0.0, "pouca": 0.10, "moderada": 0.30, "sem_limite": math.inf},
    "cripto": {"evitar": 0.0, "pouca": 0.05, "moderada": 0.10, "sem_limite": math.inf},
    CONCENTRATION: {"evitar": 0.25, "pouca": 0.40, "moderada": 0.60, "sem_limite": math.inf},
}

# Níveis padrão de cada rótulo (o que não aparece é "sem limite"/"sem exigência"). As
# carteiras-modelo (profile.REFERENCE_PORTFOLIOS) respeitam os padrões do próprio rótulo. IPCA é
# proteção opcional (nenhum rótulo exige: um universo sem IPCA não ficaria vazio); liquidez é
# necessidade pessoal (reserva), não apetite a risco: só o Ultraconservador a limita.
LABEL_DEFAULTS: dict[str, dict[str, str]] = {
    "Ultraconservador": {"bolsa": "evitar", "dolar": "pouca", "rv_eua": "evitar",
                         "duration_br": "evitar", "credito_privado": "pouca",
                         "liquidez": "pouca", "cripto": "evitar", CONCENTRATION: "moderada"},
    "Conservador": {"bolsa": "pouca", "dolar": "pouca", "rv_eua": "pouca",
                    "duration_br": "pouca", "credito_privado": "pouca", "cripto": "evitar",
                    CONCENTRATION: "moderada"},
    "Moderado": {"bolsa": "moderada", "dolar": "moderada", "rv_eua": "moderada",
                 "duration_br": "moderada", "credito_privado": "moderada", "cripto": "pouca",
                 CONCENTRATION: "moderada"},
    "Arrojado": {"dolar": "moderada", "rv_eua": "moderada", "credito_privado": "moderada",
                 "cripto": "pouca", CONCENTRATION: "moderada"},
    "Agressivo": {},
}  # fmt: skip


def levels_for(key: str) -> tuple[str, ...]:
    return MIN_LEVELS if is_floor(key) else LEVELS


def is_floor(key: str) -> bool:
    return key in BY_KEY and BY_KEY[key].kind == "min"


def neutral(key: str) -> str:
    """Nível que não restringe ("sem limite" ou, no IPCA, "sem exigência")."""
    return NO_FLOOR if is_floor(key) else NO_LIMIT


def default_levels(label: str) -> dict[str, str]:
    """Níveis padrão do rótulo (todas as chaves de ``ALL_KEYS``)."""
    base = LABEL_DEFAULTS.get(label, {})
    return {k: base.get(k, neutral(k)) for k in ALL_KEYS}


def normalize_levels(levels: Any) -> dict[str, str]:
    """Dicionário (ou pares) → nível válido para cada chave; desconhecidos viram o neutro."""
    raw = dict(levels or {})
    return {k: (str(raw[k]) if str(raw.get(k)) in levels_for(k) else neutral(k))
            for k in ALL_KEYS}  # fmt: skip


def as_pairs(levels: dict[str, str]) -> tuple[tuple[str, str], ...]:
    """Forma imutável (para o ``Bands`` congelado): só os riscos que restringem, em ordem fixa."""
    lv = normalize_levels(levels)
    return tuple((k, lv[k]) for k in ALL_KEYS if lv[k] != neutral(k))


def limit(key: str, level: str) -> float:
    return LIMITS[key].get(level, 0.0 if is_floor(key) else math.inf)


def caps(levels: Any) -> dict[str, float]:
    """Tetos ativos ("até X") por risco, a partir dos níveis (sem o IPCA, que é piso)."""
    lv = normalize_levels(levels)
    out = {k: limit(k, lv[k]) for k in ALL_KEYS if not is_floor(k)}
    return {k: v for k, v in out.items() if math.isfinite(v)}


def floors(levels: Any) -> dict[str, float]:
    """Pisos ativos ("ao menos X"): hoje só o IPCA."""
    lv = normalize_levels(levels)
    out = {k: limit(k, lv[k]) for k in KEYS if is_floor(k)}
    return {k: v for k, v in out.items() if v > 0}


def label_of(key: str) -> str:
    return CONCENTRATION_LABEL if key == CONCENTRATION else LABEL.get(key, key)


def label_lower(key: str) -> str:
    """Rótulo no meio da frase: só a primeira letra minúscula ("juros (duration Brasil)")."""
    text = label_of(key)
    return text[:1].lower() + text[1:]


def fmt_value(key: str, v: float, decimals: int = 0) -> str:
    """ "35%", "2,1 anos"."""
    if key in BY_KEY and BY_KEY[key].unit == "anos":
        return f"{v:.1f}".replace(".", ",") + (" ano" if abs(v - 1) < 0.05 else " anos")
    return f"{v * 100:.{decimals}f}".replace(".", ",") + "%"


def fmt_limit(key: str, v: float) -> str:
    """ "≤ 15%", "≥ 25%", "≤ 2,0 anos"."""
    return f"{'≥' if is_floor(key) else '≤'} {fmt_value(key, v)}"


def levels_text(key: str) -> str:
    """ "evitar ≤ 0% · pouca ≤ 15% · moderada ≤ 40% · sem limite"."""
    parts = []
    for lv in levels_for(key):
        v = limit(key, lv)
        restricts = v > 0 if is_floor(key) else math.isfinite(v)
        parts.append(f"{LEVEL_TEXT[lv]} {fmt_limit(key, v)}" if restricts else LEVEL_TEXT[lv])
    return " · ".join(parts)


def caps_table_text() -> str:
    """Tabela nível → limite (uma linha por risco), para a dica do mouse."""
    return "\n".join(f"{label_of(k)}: {levels_text(k)}" for k in ALL_KEYS)


# ------------------------------------------------------------------ origem

MEASURED = frozenset({"carteira", "lâmina", "extrato", "tabela", "anbima"})


@dataclass
class AssetExposure:
    """Vetor de exposições de um ativo (frações 0..1; duration em anos) e a origem de cada uma."""

    key: str
    values: dict[str, float]
    origin: dict[str, str]  # risco → "carteira", "lâmina", "classe", "regressão", "tabela"…
    dates: dict[str, str] = field(default_factory=dict)  # origem → data do dado (dd/mm/aaaa)
    notes: list[str] = field(default_factory=list)
    manager: str = ""  # gestora (fundos), para a concentração por gestora

    def measured(self, key: str) -> bool:
        return self.origin.get(key, "sem dado") in MEASURED

    @property
    def estimated(self) -> bool:
        """Alguma exposição relevante foi estimada (ou não tinha dado)."""
        return any(
            (not self.measured(k) and self.values.get(k, 0.0) > 0)
            or self.origin.get(k) == "sem dado"
            for k in KEYS
        )

    def source_text(self, key: str) -> str:
        """ "medida (carteira 30/11/2026)" / "estimada (regressão)"."""
        org = self.origin.get(key, "sem dado")
        kind = "medida" if org in MEASURED else "estimada"
        when = self.dates.get(org.split(" ")[0], "")
        return f"{kind} ({org}{' ' + when if when else ''})"


def _vec(**kw: float) -> dict[str, float]:
    return {k: float(kw.get(k, 0.0)) for k in KEYS}


# Duration (anos) dos índices de renda fixa: "Duration (d.u.)" ÷ 252 nos arquivos da ANBIMA de
# 18/12/2026 (usada quando os arquivos não estão na base). IDKA: prazo constante por definição.
DURATION_TABLE: dict[str, float] = {
    "IMAB": 6.6, "IMAB5": 2.1, "IMAB5MAIS": 9.4, "IMAGERAL": 1.9, "IMAGERALEXC": 1.9,
    "IMAS": 0.0, "IRFM": 2.25, "IRFM1": 0.4, "IRFM1MAIS": 2.9, "IDKAIPCA2A": 2.0,
    "IDKAPRE1A": 1.0,
}  # fmt: skip
DURATION_TABLE_DATE = "18/12/2026"
WORST_DURATION = 9.4  # sem dado: conta como o índice mais longo (IMA-B 5+)
_IPCA_SHARE = {"IMAB": 1.0, "IMAB5": 1.0, "IMAB5MAIS": 1.0, "IDKAIPCA2A": 1.0, "IMAGERAL": 0.3,
               "IMAGERALEXC": 0.3}  # fmt: skip

_CASH = _vec()
_BR_EQ = _vec(bolsa=1)
_US_EQ = _vec(bolsa=1, dolar=1, rv_eua=1)
_USD = _vec(dolar=1)
_CRYPTO = _vec(cripto=1, dolar=1)

# Tabela curada: índices, taxas e ETFs (fora a duration, que vem de DURATION_TABLE / ANBIMA).
TABLE: dict[str, dict[str, float]] = {
    "CDI": _CASH, "SELIC": _CASH, "IMAS": _CASH, "LFTB11": _CASH,
    **{k: _vec(ipca=_IPCA_SHARE.get(k, 0.0)) for k in DURATION_TABLE if k != "IMAS"},
    "IBOV": _BR_EQ, "BOVA11": _BR_EQ, "SMLL": _BR_EQ, "SMAL11": _BR_EQ, "IDIV": _BR_EQ,
    "DIVO11": _BR_EQ,
    "IFIX": _vec(), "XFIX11": _vec(),  # FIIs: sem bolsa (liquidez diária na B3)
    "IVVB11": _US_EQ, "SPX": _US_EQ, "SPY": _US_EQ, "IVV": _US_EQ, "VOO": _US_EQ,
    "VTI": _US_EQ, "QQQ": _US_EQ, "NDX": _US_EQ, "SPXI11": _US_EQ, "NASD11": _US_EQ,
    "VXUS": _vec(bolsa=1, dolar=1),
    "GOLD11": _USD, "GOLD": _USD, "GLD": _USD, "PTAX_USD": _USD, "SGOV": _USD,
    "BND": _vec(dolar=1, credito_privado=0.3), "TLT": _USD, "TIP": _USD,
    "VNQ": _USD,  # REITs: como os FIIs, não contam como bolsa
    "HASH11": _CRYPTO, "BITH11": _CRYPTO, "QBTC11": _CRYPTO, "ETHE11": _CRYPTO,
    "QETH11": _CRYPTO, "BTC": _CRYPTO, "BTC-USD": _CRYPTO, "ETH-USD": _CRYPTO, "IBIT": _CRYPTO,
    # média dos multimercados: mistura aproximada (estilo típico do IHFA)
    "IHFA": _vec(bolsa=0.2, dolar=0.1, ipca=0.1, credito_privado=0.1, duration_br=1.0),
    "IPCA_6": _vec(),  # referência, não negociável
}  # fmt: skip

# Regressão de estilo: coluna de fund_style → índice da tabela
STYLE_INDEX = {"w_CDI": "CDI", "w_IRFM1MAIS": "IRFM1MAIS", "w_IMAB5": "IMAB5",
               "w_IMAB5MAIS": "IMAB5MAIS", "w_IBOV": "IBOV", "w_SMLL": "SMLL", "w_IFIX": "IFIX",
               "w_PTAX_USD": "PTAX_USD"}  # fmt: skip
STYLE_MIN_R2 = 0.3  # regressão que explica menos que isso não decide nada
PORTFOLIO_MIN_KNOWN = 0.6  # carteira com menos que isso conhecida não decide
LIQUIDITY_DAYS = 30  # resgate (cotização + pagamento) acima disso = ilíquido
CROSS_CHECK = 0.35  # carteira × regressão: diferença acima disso vira aviso
# Riscos que a carteira CDA pode esconder (derivativos): fontes que substituem a carteira quando
# indicam bem mais (fica o maior: cautela) e a folga exigida (duration: em anos). Para a duration
# só a regressão (o comportamento medido) vale: a classe é grosseira demais.
DERIVATIVE_BLIND: dict[str, tuple[float, tuple[str, ...]]] = {
    "dolar": (0.15, ("classe", "nome", "regressão")),
    "bolsa": (0.15, ("classe", "nome", "regressão")),
    "duration_br": (1.0, ("regressão",)),
}
_PREV = re.compile(r"\bPREV|PREVID|\bFIE\b|\bVGBL|\bPGBL")
_US_NAME = re.compile(r"S&P|SP ?500|NASDAQ|\bEUA\b|ESTADOS UNIDOS|\bUSA?\b|\bBDR|AMERICAN")
# ("DEFI" fica de fora: nos nomes da CVM costuma ser "DE FI")
_CRYPTO_NAME = re.compile(r"CRIPTO|CRYPTO|BITCOIN|\bBTC\b|ETHEREUM|BLOCKCHAIN|HASHDEX")
_BDR = re.compile(r"^[A-Z]{4}(3[2-5]|39)$")
_TPF = re.compile(r"\b(LTN|NTN-F|NTN-B PRINCIPAL|NTN-B|NTN-C|LFT)\s+(\d{4})\b")


def _norm(text: object) -> str:
    nfkd = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in nfkd if not unicodedata.combining(c)).upper()


def _num(v: object) -> float | None:
    if v is None:
        return None
    try:
        x = float(str(v)) if not isinstance(v, (int, float)) else float(v)
    except ValueError:
        return None
    return x if math.isfinite(x) else None


def _date(v: object) -> str:
    if v is None:
        return ""
    try:
        return f"{pd.Timestamp(str(v)):%d/%m/%Y}"
    except (ValueError, TypeError):
        return ""


# ------------------------------------------------------------------ duration


def bond_duration(kind: str, maturity_year: int, on: date) -> float:
    """Duration aproximada (anos) de um título público pelo tipo e ano de vencimento: LTN e
    NTN-B Principal (sem cupom) = prazo; NTN-F (cupom 10%, taxa ~12%) e NTN-B/NTN-C (cupom 6%,
    taxa ~6,5%) = Macaulay de um título com cupom ≈ taxa; LFT (pós-fixado) = 0."""
    t = max(0.0, maturity_year + 0.5 - (on.year + (on.timetuple().tm_yday - 1) / 365.25))
    if kind == "LFT":
        return 0.0
    if kind in ("LTN", "NTN-B PRINCIPAL"):
        return t
    y = 0.12 if kind == "NTN-F" else 0.065
    return (1 + y) / y * (1 - (1 + y) ** -t) if t > 0 else 0.0


_DUR_CACHE: dict[str, dict[str, tuple[float, str, str]]] = {}


Durations = dict[str, tuple[float, str, str]]  # índice → (anos, data, origem)


def _table_durations() -> Durations:
    return {k: (v, DURATION_TABLE_DATE, "tabela") for k, v in DURATION_TABLE.items()}


def index_durations(store: DataStore | None) -> Durations:
    """Duration (anos, data, origem) de cada índice ANBIMA: do último arquivo baixado (coluna
    "Duration (d.u.)" ÷ 252, origem "anbima") ou, sem ele, de ``DURATION_TABLE`` ("tabela")."""
    out = _table_durations()
    if store is None:
        return out
    try:
        rows = store.con.execute(
            "SELECT url, path FROM raw_files WHERE source = 'anbima' "
            "QUALIFY row_number() OVER (PARTITION BY url ORDER BY fetched_at DESC) = 1"
        ).fetchall()
    except Exception:
        return out
    for url, path in rows:
        m = re.search(r"/([A-Z0-9]+)-HISTORICO", str(url))
        if not m or m.group(1) not in DURATION_TABLE:
            continue
        if str(path) not in _DUR_CACHE:
            _DUR_CACHE[str(path)] = _read_duration(str(path), m.group(1))
        out.update(_DUR_CACHE[str(path)])
    return out


def _read_duration(path: str, key: str) -> dict[str, tuple[float, str, str]]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            df = pd.read_excel(path, sheet_name=0, engine="openpyxl")
    except Exception:  # arquivo apagado ou ilegível: fica a tabela
        return {}
    col = next((c for c in df.columns if str(c).lower().startswith("duration")), None)
    if col is None or len(df.columns) < 2:
        return {}
    du = pd.to_numeric(df[col], errors="coerce").dropna()
    if du.empty:
        return {}
    when = _date(df.loc[du.index[-1], df.columns[1]])
    return {key: (float(du.iloc[-1]) / 252.0, when, "anbima")}


# ------------------------------------------------------------------ por ativo


def table_exposure(key: str, durations: Durations | None = None) -> AssetExposure | None:
    """Vetor da tabela curada (índice, taxa ou ETF curado; ETFs pelo índice de referência)."""
    from polinvest.market import universe

    dur = durations or _table_durations()
    base = key if key in TABLE else getattr(universe._KNOWN.get(key), "proxy", None)
    if base is None or base not in TABLE:
        return None
    vals = dict(TABLE[base])
    origin = dict.fromkeys(KEYS, "tabela")
    dates: dict[str, str] = {}
    if base in dur:
        vals["duration_br"], when, org = dur[base]
        origin["duration_br"] = org
        dates[org] = when
    return AssetExposure(key, vals, origin, dates)


def _ticker_exposure(key: str, store: DataStore | None) -> AssetExposure:
    """Ativo fora da tabela (ticker da B3, série sem entrada): BDR, nome ou grupo."""
    from polinvest.market import universe

    if _BDR.match(key):
        out = AssetExposure(key, dict(_US_EQ), dict.fromkeys(KEYS, "nome"))
        out.notes.append("BDR: ação estrangeira (estimada como EUA)")
        return out
    asset = universe.asset_for(key, store)
    if _CRYPTO_NAME.search(_norm(asset.label)):
        return AssetExposure(key, dict(_CRYPTO), dict.fromkeys(KEYS, "nome"))
    vec = {
        "Caixa": _CASH, "Renda fixa": _vec(duration_br=DURATION_TABLE["IMAB"]),
        "Ações Brasil": _BR_EQ, "Ações exterior": _US_EQ, "Imobiliário": _vec(),
        "Alternativos": _vec(bolsa=1, dolar=1),
    }.get(asset.group)  # fmt: skip
    if vec is None:
        return _unknown(key)
    out = AssetExposure(key, dict(vec), dict.fromkeys(KEYS, "grupo"))
    out.notes.append(f"exposição estimada pelo grupo “{asset.group}”")
    return out


def _unknown(key: str) -> AssetExposure:
    """Sem dado: exposto a tudo (teto nunca furado por falta de dado) e sem proteção."""
    vals = dict.fromkeys(KEYS, 1.0)
    vals["duration_br"] = WORST_DURATION
    vals["ipca"] = 0.0
    out = AssetExposure(key, vals, dict.fromkeys(KEYS, "sem dado"))
    out.notes.append("sem dado: conta como exposto a todos os riscos e sem proteção (cautela)")
    return out


def fund_exposure(
    info: dict[str, object],
    key: str = "",
    holdings: list[tuple[str, str, float]] | None = None,
    durations: Durations | None = None,
) -> AssetExposure:
    """Vetor de um fundo a partir de ``DataStore.fund_info`` e das maiores posições
    (``DataStore.fund_holdings``) — ver a hierarquia no topo do módulo."""
    dur = {k: v for k, (v, _d, _o) in (durations or _table_durations()).items()}
    vals: dict[str, float] = {}
    origin: dict[str, str] = {}
    dates: dict[str, str] = {}
    notes: list[str] = []

    def put(k: str, v: float, org: str) -> None:
        v = float(max(0.0, v if k == "duration_br" else min(1.0, v)))
        # a CDA não enxerga derivativos (dólar, índice ou DI futuro): classe, nome ou regressão
        # que indicam bem mais substituem a carteira (vale o maior)
        gap, sources = DERIVATIVE_BLIND.get(k, (0.0, ()))
        override = k in vals and org in sources and v > vals[k] + gap
        if k not in vals or override:
            vals[k] = v
            origin[k] = org

    # (1) carteira (CDA, look-through)
    pf = {b: _num(info.get(f"portfolio.{b}")) for b in
          ("SOB", "BAN", "CRED", "ACOES", "EXT", "CAIXA", "FUNDO", "CONF", "OUTRO")}  # fmt: skip
    pf_cmp: dict[str, float] = {}
    if any(v is not None for v in pf.values()):
        unknown = (pf["FUNDO"] or 0.0) + (pf["CONF"] or 0.0)
        known = sum(v or 0.0 for b, v in pf.items() if b not in ("FUNDO", "CONF"))
        if known >= PORTFOLIO_MIN_KNOWN and known > 0:
            when = info.get("portfolio.date")
            dates["carteira"] = _date(when)
            pf_cmp = {"bolsa": (pf["ACOES"] or 0.0) / known, "dolar": (pf["EXT"] or 0.0) / known}
            put("bolsa", pf_cmp["bolsa"], "carteira")
            put("dolar", pf_cmp["dolar"], "carteira")
            put("credito_privado", (pf["CRED"] or 0.0) / known, "carteira")
            tp = _from_bonds(holdings or [], (pf["SOB"] or 0.0) / known, when, notes)
            if tp is not None:
                put("duration_br", tp[0], "carteira")
                put("ipca", tp[1], "carteira")
        else:
            notes.append(f"carteira CDA pouco aberta ({unknown * 100:.0f}% em fundos sem carteira "
                         "ou confidencial): exposições estimadas")  # fmt: skip

    # (2) lâmina: limites de exterior e crédito (teto do regulamento) e prazos de resgate
    if info.get("lamina.date") is not None:
        dates["lâmina"] = _date(info.get("lamina.date"))
    ext = _num(info.get("lamina.pct_exterior"))
    cred = _num(info.get("lamina.pct_credito_privado"))
    if ext is not None:
        put("dolar", ext / 100.0, "lâmina (limite)")
    if cred is not None:
        put("credito_privado", cred / 100.0, "lâmina (limite)")
    lev = _num(info.get("lamina.pct_alavancagem"))
    if lev is not None and lev >= 1:
        notes.append(f"lâmina permite alavancagem de até {lev:.0f}% do PL")

    # (3) classe ANBIMA / classe CVM do cadastro e nome
    cls = _norm(info.get("registry.classe_anbima"))
    cvm = _norm(info.get("registry.classe"))
    name = _norm(info.get("registry.name") or info.get("lamina.fantasy_name"))
    prev = bool(_PREV.search(name)) or cls.startswith("PREVIDENCIA")
    known_class = bool(cls or cvm)
    _from_name(name, put)
    if known_class:
        _from_class(cls, cvm, name, put, dur, has_pf="carteira" in dates)

    # (4) regressão de estilo (fallback e checagem cruzada)
    r2 = _num(info.get("style.r2"))
    sw = {col: _num(info.get(f"style.{col}")) or 0.0 for col in STYLE_INDEX}
    tot = sum(max(0.0, v) for v in sw.values())
    if r2 is not None and r2 >= STYLE_MIN_R2 and tot > 0:
        reg = dict.fromkeys(KEYS, 0.0)
        for col, w in sw.items():
            idx = STYLE_INDEX[col]
            vec = {**TABLE[idx], "duration_br": dur.get(idx, 0.0)}
            for k, v in vec.items():
                reg[k] += max(0.0, w) / tot * v
        for k in ("bolsa", "dolar", "duration_br", "ipca"):
            put(k, reg[k], "regressão")
        for k, v in pf_cmp.items():
            if abs(v - reg[k]) > CROSS_CHECK:
                notes.append(f"{label_lower(k)}: carteira {v * 100:.0f}% × regressão "
                             f"{reg[k] * 100:.0f}% (divergem)")  # fmt: skip

    # (5) liquidez: extrato, lâmina e previdência
    _liquidity(info, prev, put, dates)

    manager = str(info.get("registry.gestor") or "")
    if not vals and not known_class:
        out = _unknown(key)
        out.manager = manager
        return out
    # o que nenhuma fonte disse: exposto (ipca: sem proteção). Com classe conhecida e sem sinal,
    # cripto fica em zero (o nome/classe teriam dito); EUA ≤ min(bolsa, dólar).
    for k in KEYS:
        if k in vals:
            continue
        if k == "ipca":
            put(k, 0.0, "sem dado")
        elif k == "rv_eua":
            put(k, min(vals.get("bolsa", 1.0), vals.get("dolar", 1.0)),
                "classe" if known_class else "sem dado")  # fmt: skip
        elif k == "cripto" and known_class:
            put(k, 0.0, "classe")
        elif k == "duration_br":
            put(k, WORST_DURATION, "sem dado")
        else:
            put(k, 1.0, "sem dado")
    return AssetExposure(key, vals, origin, {k: v for k, v in dates.items() if v}, notes,
                         manager=manager)  # fmt: skip


def _from_bonds(
    holdings: list[tuple[str, str, float]], sob: float, when: object, notes: list[str]
) -> tuple[float, float] | None:
    """Duration (anos) e parte em IPCA pelos títulos públicos das maiores posições. A parte de
    títulos públicos que não aparece nelas recebe a média das que aparecem."""
    try:
        on = pd.Timestamp(str(when)).date() if when is not None else date.today()
    except (ValueError, TypeError):
        on = date.today()
    w_dur = w_ipca = w_seen = 0.0
    for label, bucket, weight in holdings:
        if bucket != "SOB":
            continue
        lab = _norm(label)
        m = _TPF.search(lab)
        if m:
            w_dur += weight * bond_duration(m.group(1), int(m.group(2)), on)
            w_ipca += weight if m.group(1) in ("NTN-B", "NTN-B PRINCIPAL", "NTN-C") else 0.0
            w_seen += weight
        elif "COMPROMISSADA" in lab:
            w_seen += weight  # compromissada: um dia
    if sob <= 1e-9:
        return 0.0, 0.0
    if w_seen < 0.5 * sob:
        if holdings:
            notes.append("títulos públicos pouco detalhados nas maiores posições: duration pela "
                         "classe ou regressão")  # fmt: skip
        return None
    scale = sob / w_seen  # completa a parte não detalhada com a média
    if scale > 1.05:
        notes.append(f"duration: {w_seen / sob * 100:.0f}% dos títulos públicos detalhados; o "
                     "resto pela média deles")  # fmt: skip
    return w_dur * scale, min(1.0, w_ipca * scale)


def _from_name(name: str, put: Any) -> None:
    if _CRYPTO_NAME.search(name):  # fundo de cripto: o nome decide tudo
        for k in KEYS:
            put(k, 1.0 if k in ("cripto", "dolar") else 0.0, "nome")
    if _US_NAME.search(name):
        put("rv_eua", 1.0, "nome")


def _from_class(cls: str, cvm: str, name: str, put: Any, dur: dict[str, float], *,
                has_pf: bool = False) -> None:  # fmt: skip
    org = "classe"
    # fundo de ações: ≥ 67% em ações pela regra da CVM; com a carteira medida, a classe só
    # corrige para esse mínimo (derivativos), sem dar 100% a quem tem caixa
    eq = 0.67 if has_pf else 1.0
    text = f"{cls} | {cvm}"
    equity = cls.startswith(("ACOES", "PREVIDENCIA ACOES", "FECHADOS DE ACOES", "FUNDOS DE MONO")) \
        or (not cls and cvm.startswith("ACOES"))  # fmt: skip
    if "EXTERIOR" in text:
        put("dolar", 1.0 if "ACOES" in text or "RENDA FIXA" in text else 0.5, org)
        if equity:
            put("rv_eua", 1.0, org)  # ações no exterior: na prática, sobretudo EUA (estimado)
    if "CAMBIAL" in text or "OURO" in name:
        put("dolar", 1.0, org)
    if equity:
        put("bolsa", eq, org)
    m = re.search(r"BALANCEADOS (?:DE )?(\d+)-(\d+)", cls)
    if m:
        put("bolsa", (int(m.group(1)) + int(m.group(2))) / 200.0, org)
    elif "BALANCEADOS ACIMA" in cls:
        put("bolsa", 0.6, org)
    if "CREDITO LIVRE" in cls:
        put("credito_privado", 0.5, org)
    elif "SOBERANO" in cls or "SIMPLES" in cls:
        put("credito_privado", 0.0, org)
    imab = dur.get("IMAB", DURATION_TABLE["IMAB"])
    if "DATA ALVO" in cls or ("INDEXADOS" in cls and ("RENDA FIXA" in cls or "RF " in cls)):
        put("ipca", 0.9, org)  # na prática, IMA-B e NTN-B
        put("duration_br", imab, org)
    elif "DURACAO ALTA" in cls:
        put("duration_br", imab, org)
    elif "DURACAO MEDIA" in cls:
        put("duration_br", dur.get("IMAGERAL", DURATION_TABLE["IMAGERAL"]), org)
    elif "DURACAO BAIXA" in cls or "SIMPLES" in cls:
        put("duration_br", 0.5, org)
    if (cls.startswith(("RENDA FIXA", "PREVIDENCIA RF")) and "EXTERIOR" not in cls) or (
        not cls and cvm.startswith("RENDA FIXA")
    ):
        for k in ("bolsa", "dolar", "rv_eua", "cripto"):
            put(k, 0.0, org)
    if equity and "EXTERIOR" not in text:
        for k in ("dolar", "duration_br", "credito_privado"):  # EUA: ≤ min(bolsa, dólar)
            put(k, 0.0, org)


def _liquidity(info: dict[str, object], prev: bool, put: Any, dates: dict[str, str]) -> None:
    if prev:
        put("liquidez", 1.0, "classe")  # previdência: resgate do plano com carência e IR
        return
    days_e = _num(info.get("extrato.dias_resgate"))
    car_e = _num(info.get("extrato.carencia"))
    if days_e is not None or car_e is not None:
        dates["extrato"] = _date(info.get("extrato.date"))
        illiquid = (days_e or 0) > LIQUIDITY_DAYS or (car_e or 0) > LIQUIDITY_DAYS
        put("liquidez", 1.0 if illiquid else 0.0, "extrato")
        return
    cot = _num(info.get("lamina.dias_cotizacao"))
    pag = _num(info.get("lamina.dias_pagamento"))
    car = _num(info.get("lamina.carencia"))
    if cot is not None or pag is not None or car is not None:
        illiquid = (cot or 0) + (pag or 0) > LIQUIDITY_DAYS or (car or 0) > LIQUIDITY_DAYS
        put("liquidez", 1.0 if illiquid else 0.0, "lâmina")


# ------------------------------------------------------------------ em lote, com cache

_CACHE: dict[tuple[str, str], AssetExposure] = {}
_CACHE_MAX = 5000


def clear_cache() -> None:
    _CACHE.clear()
    _DUR_CACHE.clear()


def _stamp(store: DataStore) -> str:
    try:
        row = store.con.execute(
            "SELECT (SELECT max(date) FROM fund_portfolio), (SELECT count(*) FROM fund_style), "
            "(SELECT max(date) FROM fund_lamina), (SELECT count(*) FROM fund_extrato), "
            "(SELECT count(*) FROM fund_registry), (SELECT max(fetched_at) FROM raw_files)"
        ).fetchone()
    except Exception:  # base sem as tabelas de fundos (testes): só a tabela curada importa
        row = None
    return f"{store.path}|{row}"


def asset_exposure(
    key: str,
    store: DataStore | None = None,
    *,
    durations: Durations | None = None,
    _stamp_s: str = "",
) -> AssetExposure:
    """Vetor de exposições de um ativo, com a origem de cada número."""
    dur = durations if durations is not None else index_durations(store)
    tab = table_exposure(key, dur)
    if tab is not None:
        return tab
    if not key.startswith("FI:"):
        return _ticker_exposure(key, store)
    if store is None:
        return _unknown(key)
    ck = (_stamp_s or _stamp(store), key)
    if ck not in _CACHE:
        fid = key.removeprefix("FI:")
        info = store.fund_info(fid)
        if len(_CACHE) >= _CACHE_MAX:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[ck] = (
            fund_exposure(info, key, store.fund_holdings(fid), dur) if info else _unknown(key)
        )
    return _CACHE[ck]


def assets(keys: list[str], store: DataStore | None = None) -> dict[str, AssetExposure]:
    """Vetores de vários ativos (pode rodar fora da thread da interface, com a sua DataStore)."""
    stamp = _stamp(store) if store is not None and any(k.startswith("FI:") for k in keys) else ""
    dur = index_durations(store)
    return {k: asset_exposure(k, store, durations=dur, _stamp_s=stamp) for k in keys}


def frame(items: dict[str, AssetExposure]) -> pd.DataFrame:
    """Matriz ativos × riscos (linhas = chaves, colunas = ``KEYS``); em ``attrs``: "estimated"
    (ativos com exposição estimada) e "manager" (gestora de cada fundo)."""
    df = pd.DataFrame([[it.values.get(k, 0.0) for k in KEYS] for it in items.values()],
                      index=list(items), columns=KEYS, dtype=float)  # fmt: skip
    df.attrs["estimated"] = [k for k, it in items.items() if it.estimated]
    df.attrs["manager"] = {k: it.manager for k, it in items.items() if it.manager}
    return df


def matrix(keys: list[str], store: DataStore | None = None) -> pd.DataFrame:
    return frame(assets(keys, store))


def manager_groups(keys: list[str], managers: dict[str, str]) -> dict[str, list[int]]:
    """Gestora → posições (em ``keys``) dos seus fundos, só as com 2 ou mais na lista."""
    groups: dict[str, list[int]] = {}
    for i, k in enumerate(keys):
        m = managers.get(k, "")
        if m and k not in CONCENTRATION_EXEMPT:
            groups.setdefault(m, []).append(i)
    return {m: ix for m, ix in groups.items() if len(ix) > 1}


def concentration(weights: dict[str, float], managers: dict[str, str] | None = None) -> float:
    """Maior peso de um ativo ou de uma gestora (o caixa não conta)."""
    risky = {k: w for k, w in weights.items() if w > 0 and k not in CONCENTRATION_EXEMPT}
    out = max(risky.values(), default=0.0)
    keys = list(risky)
    for ix in manager_groups(keys, managers or {}).values():
        out = max(out, sum(risky[keys[i]] for i in ix))
    return float(out)


def portfolio_exposure(
    weights: dict[str, float],
    exposures: pd.DataFrame | dict[str, AssetExposure] | None = None,
    *,
    store: DataStore | None = None,
) -> dict[str, float]:
    """Exposição da carteira: soma dos pesos × vetor de cada ativo (não soma 100%; duration em
    anos), mais a concentração (maior peso de um ativo ou de uma gestora, fora o caixa)."""
    keys = [k for k, w in weights.items() if w > 0]
    if exposures is None:
        mat = matrix(keys, store)
    elif isinstance(exposures, dict):
        mat = frame({k: exposures[k] for k in keys if k in exposures})
    else:
        mat = exposures
    managers = dict(mat.attrs.get("manager", {}))
    missing = [k for k in keys if k not in mat.index]
    if missing:
        more = matrix(missing, store)
        managers.update(more.attrs.get("manager", {}))
        mat = pd.concat([mat, more])
    w = np.array([weights[k] for k in keys], dtype=float)
    vals = w @ mat.loc[keys, KEYS].to_numpy(float) if keys else np.zeros(len(KEYS))
    out = {k: float(v) for k, v in zip(KEYS, vals, strict=True)}
    out[CONCENTRATION] = concentration(dict(zip(keys, w, strict=True)), managers)
    return out
