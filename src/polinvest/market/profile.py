"""Perfil por métricas (F3): rótulo tradicional ↔ faixas (sliders), simplicidade e faixa esperada.

CONTRATO DO MVP (docs/06-mvp.md, docs/05-perfil-e-otimizacao.md §1 e §3). Implementação: agente
"profile".
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

LABELS = ["Ultraconservador", "Conservador", "Moderado", "Arrojado", "Agressivo"]


@dataclass(frozen=True)
class Bands:
    vol: tuple[float, float]  # volatilidade anual (0,05 = 5%)
    max_dd: float  # limite da pior queda (0,15 = 15%)
    potential: tuple[float, float]  # retorno anual esperado (real se `real`, senão nominal)
    k: int = 4  # simplicidade: nº máximo de ativos
    recovery_months: int | None = None
    worst_12m: float | None = None  # pior perda em 12 meses (0,10 = −10%)
    fx: tuple[float, float] | None = None  # exposição fora da moeda base
    currency: str = "BRL"
    real: bool = True
    horizon_years: int = 10


# carteiras-modelo transparentes por rótulo (chaves do universo) — âncora e calibração
REFERENCE_PORTFOLIOS: dict[str, dict[str, float]] = {}


def default_bands(label: str, calibration: dict[str, tuple[float, float]] | None = None) -> Bands:
    raise NotImplementedError


def nearest_label(bands: Bands) -> str:
    """Rótulo mais próximo, ou "entre Moderado e Arrojado"."""
    raise NotImplementedError


def cone(bands: Bands, *, years: int | None = None, v0: float = 100.0,
         periods_per_year: int = 12) -> pd.DataFrame:  # fmt: skip
    """Faixa esperada: colunas t (anos), center, in_lo, in_hi (≈80%), out_lo, out_hi (≈95%)."""
    raise NotImplementedError


def calibrate(panel: object) -> dict[str, tuple[float, float]]:
    """Potencial (faixa) por rótulo a partir do histórico das carteiras-modelo (ReturnsPanel)."""
    raise NotImplementedError


def coherence(bands: Bands, frontier: pd.DataFrame | None = None) -> str | None:
    """Aviso se a combinação é historicamente impossível ("nenhuma carteira entregou isso; a mais
    próxima entregou X"). frontier: colunas vol, potential, max_dd de carteiras avaliadas."""
    raise NotImplementedError
