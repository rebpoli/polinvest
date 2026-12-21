"""Agrupamento das séries da base por tipo, em ordem de prazo (do mais curto ao mais longo).

Usado na tela Dados (grupos e cores) e em qualquer lista de séries. Cada grupo tem um matiz;
dentro do grupo, o prazo mais curto recebe a cor mais forte.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SeriesGroup:
    name: str
    hue: int  # matiz (0–359) da cor do grupo
    ids: tuple[str, ...]  # em ordem de prazo / importância


GROUPS: list[SeriesGroup] = [
    SeriesGroup("Juros e inflação (Banco Central)", 210, ("CDI", "SELIC", "SELIC_META", "IPCA", "IGPM", "IPCA_6")),
    SeriesGroup("Curva pré (BRxY, título mais próximo)", 25, ("BR1Y", "BR2Y", "BR5Y", "BR10Y")),
    SeriesGroup("Curva pré, prazo constante", 45, ("BR1Y_CM", "BR2Y_CM", "BR5Y_CM", "BR10Y_CM")),
    SeriesGroup("Juro real (IPCA+)", 140, ("BR5Y_REAL", "BR10Y_REAL", "BR20Y_REAL", "BR30Y_REAL")),
    SeriesGroup("Inflação implícita", 0, ("BEI5Y", "BEI10Y")),
    SeriesGroup("Renda fixa ANBIMA (por prazo)", 185, (
        "IMAS", "IRFM1", "IDKAPRE1A", "IMAB5", "IDKAIPCA2A", "IRFM", "IMAGERALEXC", "IMAGERAL",
        "IMAB", "IRFM1MAIS", "IMAB5MAIS",
    )),
    SeriesGroup("Bolsa B3", 275, ("IBOV", "IDIV", "SMLL", "IFIX")),
    SeriesGroup("Fundos", 320, ("IHFA",)),
    SeriesGroup("Câmbio", 95, ("PTAX_USD",)),
    SeriesGroup("Conjuntos de dados", 0, ("TESOURO", "COTAHIST", "OHLC")),
]  # fmt: skip

OTHER = SeriesGroup("Outras", 0, ())


def group_of(series_id: str) -> tuple[SeriesGroup, int]:
    """Grupo da série e a posição dela no grupo (0 = prazo mais curto)."""
    for g in GROUPS:
        if series_id in g.ids:
            return g, g.ids.index(series_id)
    return OTHER, 0


def ordered(series_ids: list[str]) -> list[tuple[SeriesGroup, list[str]]]:
    """Séries agrupadas, na ordem dos grupos e de prazo; desconhecidas vão para 'Outras'."""
    present = set(series_ids)
    out = [(g, [s for s in g.ids if s in present]) for g in GROUPS]
    known = {s for g in GROUPS for s in g.ids}
    rest = sorted(present - known)
    if rest:
        out.append((OTHER, rest))
    return [(g, ids) for g, ids in out if ids]


def is_advanced(series_id: str) -> bool:
    """Séries só do modo avançado: variantes técnicas, como o prazo constante (_CM)."""
    return series_id.endswith("_CM")


def visible(series_ids: list[str], advanced: bool) -> list[str]:
    return [s for s in series_ids if advanced or not is_advanced(s)]
