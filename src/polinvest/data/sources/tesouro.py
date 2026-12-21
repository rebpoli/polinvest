"""Tesouro Direto: taxas e preços (PU) diários de todos os títulos desde 2004.

Fonte: Tesouro Transparente (dados abertos, ODbL), arquivo único "PrecoTaxaTesouroDireto.csv"
(~15 MB, separador ';', decimal ',', latin-1). Colunas: Tipo Titulo; Data Vencimento;
Data Base; Taxa Compra Manha; Taxa Venda Manha; PU Compra Manha; PU Venda Manha; PU Base Manha.
"""

from __future__ import annotations

import io
from datetime import date

import pandas as pd

from polinvest.data.download import Downloader, InvalidContent, RawFile

URL = (
    "https://www.tesourotransparente.gov.br/ckan/dataset/df56aa42-484a-4a59-8184-7676580c81e3/"
    "resource/796d2059-14e9-44e3-80c9-2d9e30b405c1/download/PrecoTaxaTesouroDireto.csv"
)
LICENSE = "ODbL (Tesouro Transparente)"
COLUMNS = {
    "Tipo Titulo": "tipo",
    "Data Vencimento": "vencimento",
    "Data Base": "date",
    "Taxa Compra Manha": "taxa_compra",
    "Taxa Venda Manha": "taxa_venda",
    "PU Compra Manha": "pu_compra",
    "PU Venda Manha": "pu_venda",
    "PU Base Manha": "pu_base",
}
# Índice de correção de cada família (para explicar a taxa)
INDEXER = {
    "Tesouro Selic": "Selic + taxa",
    "Tesouro Prefixado": "prefixado",
    "Tesouro Prefixado com Juros Semestrais": "prefixado",
    "Tesouro IPCA+": "IPCA + taxa",
    "Tesouro IPCA+ com Juros Semestrais": "IPCA + taxa",
    "Tesouro IGPM+ com Juros Semestrais": "IGP-M + taxa",
    "Tesouro Educa+": "IPCA + taxa",
    "Tesouro Renda+ Aposentadoria Extra": "IPCA + taxa",
}


def expect_csv(content: bytes) -> None:
    if not content.lstrip().startswith(b"Tipo Titulo;"):
        raise InvalidContent(f"CSV do Tesouro inesperado: {content[:60]!r}")


def parse(content: bytes, today: date) -> pd.DataFrame:
    df = pd.read_csv(
        io.BytesIO(content), sep=";", decimal=",", encoding="latin-1", dtype={"Tipo Titulo": str}
    )
    df = df.rename(columns=COLUMNS)[list(COLUMNS.values())]
    for col in ("vencimento", "date"):
        df[col] = pd.to_datetime(df[col], format="%d/%m/%Y").dt.date
    df = df[df["date"] <= today]
    return df.drop_duplicates(["tipo", "vencimento", "date"], keep="last").reset_index(drop=True)


def download(dl: Downloader, today: date) -> tuple[RawFile, pd.DataFrame]:
    raw = dl.get("tesouro", URL, name="PrecoTaxaTesouroDireto.csv", check=expect_csv)
    return raw, parse(raw.content, today)
