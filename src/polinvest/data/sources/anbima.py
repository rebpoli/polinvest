"""ANBIMA: históricos diários dos índices de renda fixa (IMA, IRF-M, IDKA) e do IHFA.

Arquivo público por índice (planilha xlsx, apesar da extensão .xls):
    s3-data-prd-use1-precos.s3.us-east-1.amazonaws.com/arquivos/indices-historico/{CODIGO}-HISTORICO.xls
Colunas: Índice, Data de Referência, Número Índice, variações, Duration (d.u.), PMR.
O arquivo traz a série inteira; é baixado de novo a cada atualização (~400 kB).
Uso conforme os termos da ANBIMA: os dados ficam só na base local, sem redistribuição.
"""

from __future__ import annotations

import io
import warnings
from collections.abc import Iterator
from datetime import date

import pandas as pd

from polinvest.data.catalog import SeriesSpec
from polinvest.data.download import Downloader, InvalidContent, RawFile

BASE = "https://s3-data-prd-use1-precos.s3.us-east-1.amazonaws.com/arquivos/indices-historico/{code}-HISTORICO.xls"


def expect_xlsx(content: bytes) -> None:
    if not content.startswith(b"PK"):
        raise InvalidContent(f"não é planilha xlsx: {content[:60]!r}")


def parse(content: bytes, today: date) -> pd.DataFrame:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # "Workbook contains no default style"
        df = pd.read_excel(io.BytesIO(content), sheet_name=0, engine="openpyxl")
    df = df.rename(columns={df.columns[1]: "date", df.columns[2]: "value"})[["date", "value"]]
    df["date"] = pd.to_datetime(df["date"], errors="coerce").dt.date
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    df = df.dropna().drop_duplicates("date", keep="last").sort_values("date")
    return df[df["date"] <= today].reset_index(drop=True)


def fetch(
    dl: Downloader, spec: SeriesSpec, since: date | None, today: date
) -> Iterator[tuple[RawFile, pd.DataFrame]]:
    del since  # arquivo sempre completo
    raw = dl.get(
        "anbima",
        BASE.format(code=spec.source_code),
        name=f"{spec.source_code}.xlsx",
        check=expect_xlsx,
    )
    yield raw, parse(raw.content, today)
