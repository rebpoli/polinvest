"""Otimizador em grade (F4): pesos em múltiplos de 5%, até k ativos, filtrado pelas faixas do perfil,
com aderência por janelas (5/10/20/30 anos) e robustez de vizinhança.

CONTRATO DO MVP (docs/06-mvp.md, docs/05-perfil-e-otimizacao.md §4–§6). Implementação: agente
"optimizer".
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from polinvest.market.profile import Bands

STEP = 0.05


def grid_size(n: int, k: int, step: float = STEP) -> int:
    """Σ_{j=1..k} C(n, j)·C(1/step − 1, j − 1)."""
    raise NotImplementedError


def enumerate_grid(n: int, k: int, step: float = STEP) -> np.ndarray:
    """Todas as carteiras (linhas × n colunas, somam 1, ≤ k pesos > 0). Use em blocos se grande."""
    raise NotImplementedError


@dataclass
class OptimizeResult:
    candidates: pd.DataFrame  # uma linha por carteira: pesos (colunas = chaves), n_assets,
    # potential, vol, max_dd, recovery, worst_12m, sharpe, robust_score, rank_reason
    tested: int  # quantas carteiras avaliadas (transparência contra sobreajuste)
    survivors: int  # quantas passaram as faixas
    equal_weight: dict[str, float] = field(default_factory=dict)  # métricas do 1/N
    reference: dict[str, float] = field(default_factory=dict)  # métricas da carteira-modelo
    frontier: pd.DataFrame | None = None  # vol, potential, max_dd (amostra p/ o gráfico)
    notes: list[str] = field(default_factory=list)


def optimize(
    panel: object,  # ReturnsPanel
    bands: Bands,
    *,
    objective: str = "max_potential",  # "max_potential" | "min_dd" | "max_adherence"
    top: int = 20,
    progress: Callable[[str], None] | None = None,
    stop: Callable[[], bool] | None = None,
) -> OptimizeResult:
    raise NotImplementedError


def adherence(
    panel: object,
    weights: dict[str, float],
    bands: Bands,
    *,
    windows: tuple[int, ...] = (5, 10, 20, 30),
) -> pd.DataFrame:
    """Uma linha por janela: pct_time_in_band, pct_end_in_band, pct_dd_ok, pct_below, pct_above,
    worst_pa, median_pa, best_pa, n_windows, n_independent; "dados insuficientes" vira NaN + nota."""
    raise NotImplementedError
