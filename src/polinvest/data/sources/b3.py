"""B3: séries históricas diárias de índices (Ibovespa, IFIX, IDIV, SMLL…).

Endpoint público usado pelo site da B3 ("Estatísticas históricas" de cada índice):
    sistemaswebb3-listados.b3.com.br/indexStatisticsProxy/IndexCall/GetPortfolioDay/{base64}
com base64 de {"index": "IBOV", "language": "pt-br", "year": "2024"}. A resposta traz uma
linha por dia do mês (1–31) e uma coluna por mês (rateValue1…rateValue12), com números em
formato brasileiro. Só fechamento (sem abertura/máxima/mínima diárias).

O Ibovespa teve o valor dividido 11 vezes por mudanças de escala (1983–1997). A série
da B3 vem **sem ajuste**; aqui ela é ajustada para ficar contínua, em pontos atuais
(docs/04-base-de-dados.md, C-15).
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from datetime import date
from typing import Any

import pandas as pd

from polinvest.data.catalog import SeriesSpec
from polinvest.data.download import Downloader, RawFile, expect_json

BASE = "https://sistemaswebb3-listados.b3.com.br/indexStatisticsProxy/IndexCall/GetPortfolioDay/{token}"
REVISION_DAYS = 30

# Primeiro pregão já na nova escala → divisor aplicado aos valores anteriores (tabela oficial da B3).
IBOV_DIVISIONS: list[tuple[date, float]] = [
    (date(1983, 10, 4), 100.0),
    (date(1985, 12, 3), 10.0),
    (date(1988, 8, 30), 10.0),
    (date(1989, 4, 18), 10.0),
    (date(1990, 1, 15), 10.0),
    (date(1991, 5, 29), 10.0),
    (date(1992, 1, 22), 10.0),
    (date(1993, 1, 27), 10.0),
    (date(1993, 8, 30), 10.0),
    (date(1994, 2, 10), 10.0),
    (date(1997, 3, 3), 10.0),
]


def token(index: str, year: int) -> str:
    payload = json.dumps(
        {"index": index, "language": "pt-br", "year": str(year)}, separators=(",", ":")
    )
    return base64.b64encode(payload.encode()).decode()


def _num(text: str) -> float:
    return float(text.replace(".", "").replace(",", "."))


def parse(payload: Any, year: int, today: date) -> pd.DataFrame:
    """Resposta da B3 → DataFrame(date, value) do ano pedido."""
    rows = []
    for row in payload.get("results") or []:
        day = int(row["day"])
        for month in range(1, 13):
            value = row.get(f"rateValue{month}")
            if value in (None, ""):
                continue
            try:
                d = date(year, month, day)
            except ValueError:  # 30/02 etc. nunca vem preenchido, mas por segurança
                continue
            rows.append((d, _num(value)))
    df = pd.DataFrame(sorted(rows), columns=["date", "value"])
    return df[df["date"] <= today].reset_index(drop=True)


def adjust_divisions(df: pd.DataFrame, divisions: list[tuple[date, float]]) -> pd.DataFrame:
    """Divide os valores anteriores a cada mudança de escala, deixando a série contínua."""
    if df.empty or not divisions:
        return df
    out = df.copy()
    factor = pd.Series(1.0, index=out.index)
    for effective, divisor in divisions:
        factor[out["date"] < effective] *= divisor
    out["value"] = out["value"] / factor
    return out


def fetch(
    dl: Downloader, spec: SeriesSpec, since: date | None, today: date
) -> Iterator[tuple[RawFile, pd.DataFrame]]:
    first_year = (
        spec.start.year if since is None else (since - pd.Timedelta(days=REVISION_DAYS)).year
    )
    divisions = IBOV_DIVISIONS if spec.source_code == "IBOV" else []
    for year in range(max(first_year, spec.start.year), today.year + 1):
        raw = dl.get(
            "b3",
            BASE.format(token=token(spec.source_code, year)),
            name=f"{spec.source_code}_{year}.json",
            check=expect_json,
        )
        df = parse(raw.json(), year, today)
        if df.empty:
            continue
        yield raw, adjust_divisions(df, divisions)
