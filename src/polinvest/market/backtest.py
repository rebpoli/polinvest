"""Motor de simulação histórica de carteiras (RF-6): backtest, estratégias de aporte, janelas
móveis e crises. Puro numpy/pandas, sem banco: recebe uma matriz de retornos já alinhada.

CONTRATO DO MVP (docs/06-mvp.md). Implementação: agente "backtest".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import pandas as pd

RebalanceKind = Literal["none", "periodic", "band"]
ContributionKind = Literal[
    "lump",  # aporte único no início
    "recurring",  # valor fixo a cada `every` períodos (sem aporte inicial)
    "recurring_indexed",  # recorrente reajustado pela inflação do painel (ou growth_pa)
    "lump_recurring",  # inicial + recorrente
    "dca",  # valor único dividido em `parcels` aportes iguais
    "flow",  # lista de (data, valor): + aporte, − resgate
    "value_averaging",  # aporte variável para seguir a trajetória-alvo (target_growth_pa)
    "rebalance_via_contribution",  # recorrente que vai para os ativos abaixo do alvo
    "withdrawal_fixed_real",  # inicial e retiradas fixas corrigidas pela inflação
    "withdrawal_pct",  # inicial e retirada de % do saldo por ano
]


@dataclass(frozen=True)
class Rebalance:
    kind: RebalanceKind = "periodic"
    every: int = 12  # períodos (meses no painel mensal)
    band: float = 0.05  # desvio absoluto do peso-alvo que dispara (kind="band")


@dataclass(frozen=True)
class Contribution:
    kind: ContributionKind = "lump"
    initial: float = 10_000.0
    amount: float = 0.0  # valor recorrente (ou da retirada)
    every: int = 1  # períodos entre aportes
    parcels: int = 12  # dca
    growth_pa: float | None = None  # reajuste anual explícito (None = inflação do painel)
    target_growth_pa: float = 0.10  # value averaging
    withdrawal_pct_pa: float = 0.04
    flow: tuple[tuple[pd.Timestamp, float], ...] = ()


@dataclass
class Result:
    wealth: pd.Series  # patrimônio ao fim de cada período (moeda do painel)
    invested: pd.Series  # aportes líquidos acumulados (aportes − resgates)
    drawdown: pd.Series  # 0 a −1, do pico ao período
    weights: pd.DataFrame  # pesos efetivos ao fim de cada período
    flows: pd.Series  # fluxo de cada período (+ aporte, − resgate)
    metrics: dict[str, float] = field(default_factory=dict)
    # chaves obrigatórias de metrics: final, invested, gain, twr_pa, irr_pa, cagr, vol_pa,
    # sharpe (contra o `cash`), max_dd, max_dd_money, recovery_periods (nan se não recuperou),
    # worst_12m, best_12m, pct_positive_12m, years


@dataclass(frozen=True)
class Crisis:
    key: str
    name: str
    start: pd.Timestamp
    end: pd.Timestamp  # fim da queda; a recuperação é medida depois
    description: str


CRISES: list[Crisis] = []  # 2002 (eleição/câmbio), 2008, 2015–16, 2020, 2022, dot-com 2000–02…


def run(
    returns: pd.DataFrame,
    weights: dict[str, float],
    *,
    rebalance: Rebalance = Rebalance(),
    contribution: Contribution = Contribution(),
    periods_per_year: int = 12,
    cash: pd.Series | None = None,
    inflation: pd.Series | None = None,
    cost: float = 0.0,  # custo por giro (fração do valor negociado), ex.: 0,001
) -> Result:
    """Simula a carteira (pesos somam 1) sobre `returns` (períodos × ativos)."""
    raise NotImplementedError


@dataclass
class RollingResult:
    years: int
    table: pd.DataFrame  # índice = início; colunas = as métricas de Result.metrics
    paths: (
        pd.DataFrame
    )  # colunas = início; linhas = 0..n períodos; patrimônio / total aportado × 100
    independent: float  # nº de janelas independentes ≈ períodos / (anos × períodos_por_ano)


def rolling(
    returns: pd.DataFrame,
    weights: dict[str, float],
    *,
    years: int,
    rebalance: Rebalance = Rebalance(),
    contribution: Contribution = Contribution(),
    periods_per_year: int = 12,
    cash: pd.Series | None = None,
    inflation: pd.Series | None = None,
    step: int = 1,
) -> RollingResult:
    """A mesma estratégia começando em cada período possível (janelas de `years` anos)."""
    raise NotImplementedError


def metrics_from_wealth(
    wealth: pd.Series, flows: pd.Series, periods_per_year: int, cash: pd.Series | None = None
) -> dict[str, float]:
    """Métricas de Result.metrics a partir de uma trajetória (reaproveitado pelo otimizador)."""
    raise NotImplementedError


def xirr(dates: pd.DatetimeIndex, flows: list[float]) -> float:
    """TIR anual de fluxos datados (convenção do investidor: aporte negativo, saldo final positivo)."""
    raise NotImplementedError
