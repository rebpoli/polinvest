"""Regras automáticas de qualidade (docs/04-base-de-dados.md §6)."""

from __future__ import annotations

from datetime import date

import pandas as pd

from polinvest.data.catalog import Kind, SeriesSpec

Issue = tuple[date | None, str, str, str]  # (data, regra, severidade, detalhe)

REAL_PLAN = date(1994, 7, 1)
MAX_GAP_DAYS = {"D": 10, "M": 35}  # calendário: feriados longos + fim de semana


def validate(spec: SeriesSpec, s: pd.Series, today: date) -> list[Issue]:
    issues: list[Issue] = []
    if s.empty:
        return [(None, "vazia", "error", "série sem observações")]

    dates = s.index.date
    if dates[-1] > today:
        issues.append((dates[-1], "data_futura", "error", "observação com data futura"))

    # limites físicos/plausíveis
    if spec.min_value is not None:
        for d, v in s[s < spec.min_value].items():
            issues.append((d.date(), "limite_inferior", "error", f"{v} < {spec.min_value}"))
    if spec.max_value is not None:
        for d, v in s[s > spec.max_value].items():
            issues.append((d.date(), "limite_superior", "error", f"{v} > {spec.max_value}"))

    # lacunas
    gap_limit = MAX_GAP_DAYS.get(spec.frequency)
    if gap_limit is not None and len(s) > 1:
        gaps = pd.Series(s.index[1:] - s.index[:-1], index=s.index[1:]).dt.days
        for d, g in gaps[gaps > gap_limit].items():
            issues.append((d.date(), "lacuna", "warning", f"{g} dias sem observação"))

    # saltos de nível em preços (ex.: redenominação de moeda, divisões de índice)
    if spec.kind in (Kind.PRICE, Kind.INDEX_LEVEL) and len(s) > 1:
        ratio = (s / s.shift(1)).dropna()
        jumps = ratio[(ratio > 1.5) | (ratio < 1 / 1.5)]
        for d, r in jumps.items():
            issues.append((d.date(), "salto_de_nivel", "warning", f"variação de {r:.4g}x num dia"))

    # moeda antiga
    if spec.series_id == "PTAX_USD" and dates[0] < REAL_PLAN:
        issues.append(
            (
                dates[0],
                "moeda_antiga",
                "info",
                "valores anteriores a 01/07/1994 estão em moedas pré-Real; "
                "conversões usam a série só a partir do Plano Real",
            )
        )
    return issues
