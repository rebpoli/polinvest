"""Banco Central: Sistema Gerenciador de Séries Temporais (SGS).

Endpoint: api.bcb.gov.br/dados/serie/bcdata.sgs.{codigo}/dados?formato=json&dataInicial=&dataFinal=
- Janela máxima de 10 anos por consulta (usamos 9 para margem).
- Responde 404 quando o intervalo não tem dados.
- Algumas séries (432) vêm preenchidas com datas futuras: descartadas aqui.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd

from polinvest.data.catalog import SeriesSpec
from polinvest.data.download import Downloader, NotFound, RawFile, expect_json

BASE = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.{code}/dados"
WINDOW_YEARS = 9
REVISION_DAYS = 30  # rebaixa os últimos dias a cada atualização para pegar revisões


def windows(start: date, end: date, years: int = WINDOW_YEARS) -> Iterator[tuple[date, date]]:
    cur = start
    while cur <= end:
        nxt = min(date(cur.year + years, cur.month, 1) - timedelta(days=1), end)
        yield cur, nxt
        cur = nxt + timedelta(days=1)


def parse(payload: Any, today: date) -> pd.DataFrame:
    """JSON do SGS → DataFrame(date, value), sem datas futuras."""
    if isinstance(payload, dict):  # {"erro": ...}
        raise ValueError(f"resposta de erro do SGS: {str(payload)[:200]}")
    rows = [
        (datetime.strptime(r["data"], "%d/%m/%Y").date(), float(r["valor"]))
        for r in payload
        if r.get("valor") not in (None, "")
    ]
    df = pd.DataFrame(rows, columns=["date", "value"])
    return df[df["date"] <= today].reset_index(drop=True)


def fetch(
    dl: Downloader, spec: SeriesSpec, since: date | None, today: date
) -> Iterator[tuple[RawFile, pd.DataFrame]]:
    """Baixa de `since` (ou do início da série) até hoje, em janelas."""
    start = spec.start if since is None else max(spec.start, since - timedelta(days=REVISION_DAYS))
    for a, b in windows(start, today):
        params = {
            "formato": "json",
            "dataInicial": a.strftime("%d/%m/%Y"),
            "dataFinal": b.strftime("%d/%m/%Y"),
        }
        try:
            raw = dl.get(
                "bcb",
                BASE.format(code=spec.source_code),
                params=params,
                name=f"sgs{spec.source_code}_{a:%Y%m%d}_{b:%Y%m%d}.json",
                check=expect_json,
            )
        except NotFound:
            continue  # intervalo sem dados
        yield raw, parse(raw.json(), today)
