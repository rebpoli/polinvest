"""B3 COTAHIST: cotações históricas oficiais diárias (abertura, máxima, mínima, fechamento,
volume, negócios) de todos os ativos negociados, desde 1986.

Arquivos (layout de posições fixas, 245 caracteres por linha, latin-1):
- anual:  bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_AAAAA.ZIP   (5 a 100 MB)
- diário: bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_DDDMMAAAA.ZIP (~0,5 MB)

Guardamos só o mercado à vista (TPMERC 010): ações, units, FIIs, ETFs, BDRs. Preços em R$
por unidade (divididos pelo fator de cotação). **Não ajustados** por proventos e
desdobramentos: o ajuste é uma etapa separada (docs/04-base-de-dados.md, C-18).
Antes de 07/1994 os preços estão em moedas antigas.
"""

from __future__ import annotations

import io
import tempfile
import zipfile
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd

from polinvest.data.download import InvalidContent

BASE = "https://bvmf.bmfbovespa.com.br/InstDados/SerHist/"
FIRST_YEAR = 1986
DEFAULT_FIRST_YEAR = 1994  # antes do Real: moedas antigas, pouco útil para otimização

# CODBDI → classe do ativo
BDI_CLASS = {"02": "ação", "12": "FII", "14": "ETF", "96": "fracionário", "13": "termo"}


def annual_url(year: int) -> str:
    return f"{BASE}COTAHIST_A{year}.ZIP"


def daily_url(d: date) -> str:
    return f"{BASE}COTAHIST_D{d:%d%m%Y}.ZIP"


def expect_zip(content: bytes) -> None:
    if not content.startswith(b"PK"):
        raise InvalidContent(f"COTAHIST não é zip: {content[:60]!r}")


# substr(linha, início 1-based, tamanho); preços com 2 casas implícitas e divididos pelo fator
_SQL = """
SELECT
    trim(substr(line, 13, 12))                                   AS ticker,
    strptime(substr(line, 3, 8), '%Y%m%d')::DATE                  AS date,
    CAST(substr(line, 57, 13) AS DOUBLE) / 100 / fat              AS open,
    CAST(substr(line, 70, 13) AS DOUBLE) / 100 / fat              AS high,
    CAST(substr(line, 83, 13) AS DOUBLE) / 100 / fat              AS low,
    CAST(substr(line, 109, 13) AS DOUBLE) / 100 / fat             AS close,
    CAST(substr(line, 96, 13) AS DOUBLE) / 100 / fat              AS avg,
    CAST(substr(line, 148, 5) AS BIGINT)                          AS trades,
    CAST(substr(line, 153, 18) AS BIGINT)                         AS quantity,
    CAST(substr(line, 171, 18) AS DOUBLE) / 100                   AS volume,
    substr(line, 11, 2)                                           AS bdi,
    trim(substr(line, 40, 10))                                    AS especi,
    trim(substr(line, 28, 12))                                    AS name,
    trim(substr(line, 231, 12))                                   AS isin,
    TRY_CAST(substr(line, 243, 3) AS SMALLINT)                    AS dist  -- nº de distribuição: muda a cada evento
FROM (
    SELECT line, greatest(CAST(substr(line, 211, 7) AS DOUBLE), 1) AS fat
    FROM read_csv(?, columns = {'line': 'VARCHAR'}, delim = '\x01', header = false,
                  quote = '', escape = '', parallel = true)
    WHERE substr(line, 1, 2) = '01' AND substr(line, 25, 3) = '010'
)
"""


def parse(content: bytes) -> pd.DataFrame:
    """ZIP do COTAHIST → DataFrame com uma linha por ativo e dia (mercado à vista)."""
    with zipfile.ZipFile(io.BytesIO(content)) as zf, tempfile.TemporaryDirectory() as tmp:
        names = [n for n in zf.namelist() if n.upper().endswith(".TXT")] or zf.namelist()
        path = Path(tmp) / "cotahist.txt"
        # filtra o mercado à vista (~10% das linhas) e converte para UTF-8: arquivos recentes
        # têm bytes que leitores estritos de latin-1 rejeitam
        # newline="": no Windows, o modo texto trocaria o "\r\n" das linhas por "\r\r\n" e o
        # DuckDB não reconheceria o arquivo
        with zf.open(names[0]) as src, path.open("w", encoding="utf-8", newline="") as dst:
            for raw in src:
                if raw[:2] == b"01" and raw[24:27] == b"010":
                    dst.write(raw.decode("latin-1"))
        con = duckdb.connect()
        try:
            return con.execute(_SQL, [str(path)]).df()
        finally:
            con.close()
