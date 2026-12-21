"""Universo de ativos e painel de retornos alinhado (base do simulador, do perfil e do otimizador).

CONTRATO DO MVP (docs/06-mvp.md). Implementação: agente "universe".

Todo ativo vira uma série de **retorno total** diária na moeda nativa; ``load_panel`` converte
para a moeda base (PTAX), opcionalmente desconta a inflação (real), reamostra (mensal por padrão)
e alinha todos no período comum. ETFs de histórico curto podem ser **alongados** com o índice de
referência menos a taxa do ETF (emenda marcada em ``splices``).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd

from polinvest.data.store import DataStore


@dataclass(frozen=True)
class Asset:
    key: (
        str  # chave do app: série da base (IBOV, CDI, IMAB5…), ticker (BOVA11, SPX…) ou "FI:<cnpj>"
    )
    label: str
    group: str  # "Caixa", "Renda fixa", "Ações Brasil", "Ações exterior", "Imobiliário", "Alternativos", "Fundos"
    currency: str  # "BRL" ou "USD" (moeda nativa)
    proxy: str | None = None  # índice para alongar o histórico (ex.: BOVA11 → IBOV)
    proxy_fee: float = 0.0  # % a.a. descontada do proxy (taxa do ETF)
    note: str = ""


# ~12–16 ativos curados, um por classe principal (docs/05 §2). Só entram os que têm dado local
# sem o provedor opcional Yahoo; os de exterior aparecem quando o Yahoo está ligado.
DEFAULT_UNIVERSE: list[Asset] = []


@dataclass
class ReturnsPanel:
    returns: pd.DataFrame  # períodos × chaves; retorno simples por período (0,01 = 1%), moeda base
    freq: str  # "M" (mensal, fim do mês) ou "D" (dias úteis)
    currency: str  # "BRL" ou "USD"
    real: bool  # True = descontada a inflação da moeda base
    inflation: pd.Series  # inflação por período da moeda base (mesmo índice de returns)
    cash: pd.Series  # taxa livre de risco por período (CDI ou T-bill), mesmo índice
    labels: dict[str, str] = field(default_factory=dict)
    splices: dict[str, pd.Timestamp] = field(default_factory=dict)  # até quando veio do proxy
    notes: dict[str, str] = field(default_factory=dict)  # fonte e avisos por ativo
    starts: dict[str, pd.Timestamp] = field(default_factory=dict)  # 1º dado de cada ativo

    @property
    def periods_per_year(self) -> int:
        return 12 if self.freq == "M" else 252


def available_universe(store: DataStore, *, enable_yahoo: bool = False) -> list[Asset]:
    """DEFAULT_UNIVERSE filtrado pelo que tem dado (local, ou Yahoo se ligado)."""
    raise NotImplementedError


def search_assets(text: str, store: DataStore, *, limit: int = 50) -> list[Asset]:
    """Busca para o seletor: séries da base, tickers da B3/indicadores e fundos (nome ou CNPJ)."""
    raise NotImplementedError


def total_return_index(
    key: str, store: DataStore, *, chain: bool = True, enable_yahoo: bool = False
) -> tuple[pd.Series, pd.Timestamp | None, str]:
    """Índice de retorno total diário na moeda nativa (base 1 no início): (série, emenda, nota).
    Taxas (CDI, Selic, IPCA+x) viram índice acumulado; fundos usam a cota; B3 usa o fechamento
    com proventos reinvestidos quando houver."""
    raise NotImplementedError


def load_panel(
    keys: list[str],
    store: DataStore,
    *,
    currency: str = "BRL",
    real: bool = False,
    freq: str = "M",
    chain: bool = True,
    start: pd.Timestamp | None = None,
    end: pd.Timestamp | None = None,
    enable_yahoo: bool = False,
) -> ReturnsPanel:
    """Painel alinhado no período comum (interseção). Lança LookupError com mensagem legível se
    um ativo não tem dado; ValueError se o período comum ficar vazio."""
    raise NotImplementedError
