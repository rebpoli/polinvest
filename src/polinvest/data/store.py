"""Armazenamento local em DuckDB (camada normalizada). Esquema: docs/04-base-de-dados.md §4."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb
import pandas as pd

from polinvest.data.catalog import SeriesSpec
from polinvest.data.download import RawFile
from polinvest.settings import data_dir

SCHEMA = """
CREATE SEQUENCE IF NOT EXISTS raw_file_seq;
CREATE TABLE IF NOT EXISTS raw_files (
    file_id     BIGINT PRIMARY KEY DEFAULT nextval('raw_file_seq'),
    source      VARCHAR NOT NULL,
    url         VARCHAR NOT NULL,
    fetched_at  TIMESTAMPTZ NOT NULL,
    sha256      VARCHAR NOT NULL,
    bytes       BIGINT NOT NULL,
    path        VARCHAR NOT NULL
);
CREATE TABLE IF NOT EXISTS series (
    series_id    VARCHAR PRIMARY KEY,
    name         VARCHAR NOT NULL,
    source       VARCHAR NOT NULL,
    source_code  VARCHAR NOT NULL,
    kind         VARCHAR NOT NULL,
    unit         VARCHAR NOT NULL,
    frequency    VARCHAR NOT NULL,
    currency     VARCHAR NOT NULL,
    license      VARCHAR NOT NULL,
    description  VARCHAR,
    updated_at   TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS observations (
    series_id  VARCHAR NOT NULL,
    date       DATE NOT NULL,
    value      DOUBLE NOT NULL,
    file_id    BIGINT,
    PRIMARY KEY (series_id, date)
);
CREATE TABLE IF NOT EXISTS ohlc (
    key     VARCHAR NOT NULL,   -- indicador do painel (ex.: IBOV, BTCUSD)
    date    DATE NOT NULL,
    open    DOUBLE,
    high    DOUBLE,
    low     DOUBLE,
    close   DOUBLE NOT NULL,
    source  VARCHAR NOT NULL,
    PRIMARY KEY (key, date)
);
ALTER TABLE ohlc ADD COLUMN IF NOT EXISTS adj_close DOUBLE;  -- fechamento ajustado (proventos)
CREATE TABLE IF NOT EXISTS tesouro (
    tipo         VARCHAR NOT NULL,
    vencimento   DATE NOT NULL,
    date         DATE NOT NULL,
    taxa_compra  DOUBLE,
    taxa_venda   DOUBLE,
    pu_compra    DOUBLE,
    pu_venda     DOUBLE,
    pu_base      DOUBLE,
    PRIMARY KEY (tipo, vencimento, date)
);
CREATE TABLE IF NOT EXISTS b3_daily (
    ticker    VARCHAR NOT NULL,
    date      DATE NOT NULL,
    open      DOUBLE,
    high      DOUBLE,
    low       DOUBLE,
    close     DOUBLE NOT NULL,
    avg       DOUBLE,
    trades    BIGINT,
    quantity  BIGINT,
    volume    DOUBLE,            -- R$
    bdi       VARCHAR,           -- 02 ação, 12 FII, 14 ETF…
    especi    VARCHAR,
    name      VARCHAR,
    isin      VARCHAR,
    PRIMARY KEY (ticker, date)
);
CREATE TABLE IF NOT EXISTS b3_files (
    name         VARCHAR PRIMARY KEY,   -- ex.: A2024, D18122026
    rows         BIGINT NOT NULL,
    ingested_at  TIMESTAMPTZ NOT NULL
);
CREATE TABLE IF NOT EXISTS quality_issues (
    series_id    VARCHAR NOT NULL,
    date         DATE,
    rule         VARCHAR NOT NULL,
    severity     VARCHAR NOT NULL,   -- info | warning | error
    detail       VARCHAR NOT NULL,
    detected_at  TIMESTAMPTZ NOT NULL
);
"""


class DataStoreBusy(RuntimeError):
    """A base está aberta para escrita por outro processo (ex.: 'polinvest data update')."""


def _connect(path: Path, wait_seconds: float) -> duckdb.DuckDBPyConnection:
    """Abre a base; se outro processo a estiver usando, tenta de novo por alguns segundos."""
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            return duckdb.connect(str(path))
        except duckdb.IOException as exc:
            if "lock" not in str(exc).lower():
                raise
            if time.monotonic() >= deadline:
                pid = str(exc).split("PID ")[-1].split(")")[0] if "PID " in str(exc) else "?"
                raise DataStoreBusy(
                    f"a base local está em uso por outro processo (PID {pid}), provavelmente uma "
                    "atualização em andamento; tente de novo quando ela terminar"
                ) from exc
            time.sleep(0.5)


def default_db_path() -> Path:
    return data_dir() / "polinvest.duckdb"


@dataclass(frozen=True)
class SeriesStatus:
    series_id: str
    name: str
    source: str
    unit: str
    frequency: str
    first_date: date | None
    last_date: date | None
    n_obs: int
    updated_at: datetime | None
    warnings: int
    errors: int


class DataStore:
    def __init__(self, path: Path | None = None, *, wait_seconds: float = 8.0) -> None:
        self.path = path or default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.con = _connect(self.path, wait_seconds)
        for stmt in filter(str.strip, SCHEMA.split(";")):
            self._run(stmt)

    def _run(self, sql: str, params: list[object] | None = None) -> list[tuple[object, ...]]:
        """Executa e consome o resultado (o DuckDB 2 exige isso antes do próximo comando)."""
        return self.con.execute(sql, params or []).fetchall()

    @property
    def raw_dir(self) -> Path:
        return self.path.parent / "raw"

    @contextmanager
    def released(self) -> Iterator[None]:
        """Solta a base durante uma operação longa sem banco (ex.: download de 100 MB), para
        que o app e outros processos possam lê-la; reabre ao final."""
        self.con.close()
        try:
            yield
        finally:
            self.con = _connect(self.path, 60.0)

    def close(self) -> None:
        self.con.close()

    def __enter__(self) -> DataStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # escrita --------------------------------------------------------------------------------
    def register_series(self, spec: SeriesSpec) -> None:
        self._run(
            """INSERT OR REPLACE INTO series
               (series_id, name, source, source_code, kind, unit, frequency, currency, license,
                description, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                       (SELECT updated_at FROM series WHERE series_id = ?))""",
            [
                spec.series_id, spec.name, spec.source, spec.source_code, str(spec.kind),
                spec.unit, spec.frequency, spec.currency, spec.license, spec.description,
                spec.series_id,
            ],
        )  # fmt: skip

    def record_raw(self, raw: RawFile) -> int:
        rows = self._run(
            """INSERT INTO raw_files (source, url, fetched_at, sha256, bytes, path)
               VALUES (?, ?, ?, ?, ?, ?) RETURNING file_id""",
            [raw.source, raw.url, raw.fetched_at, raw.sha256, len(raw.content), str(raw.path)],
        )
        return int(str(rows[0][0]))

    def upsert_observations(self, series_id: str, obs: pd.DataFrame, file_id: int | None) -> int:
        """`obs` com colunas date, value. Retorna quantas linhas eram novas."""
        if obs.empty:
            return 0
        frame = pd.DataFrame(
            {
                "series_id": series_id,
                "date": pd.to_datetime(obs["date"]).dt.date,
                "value": obs["value"].astype(float),
                "file_id": file_id,
            }
        )
        before = self.count(series_id)
        self.con.register("incoming", frame)
        try:
            self._run("INSERT OR REPLACE INTO observations SELECT * FROM incoming")
        finally:
            self.con.unregister("incoming")
        return self.count(series_id) - before

    def delete_observations(self, series_id: str) -> None:
        self._run("DELETE FROM observations WHERE series_id = ?", [series_id])

    def touch(self, series_id: str) -> None:
        self._run(
            "UPDATE series SET updated_at = ? WHERE series_id = ?",
            [datetime.now(UTC), series_id],
        )

    def replace_issues(
        self, series_id: str, issues: list[tuple[date | None, str, str, str]]
    ) -> None:
        self._run("DELETE FROM quality_issues WHERE series_id = ?", [series_id])
        now = datetime.now(UTC)
        for d, rule, severity, detail in issues:
            self._run(
                "INSERT INTO quality_issues VALUES (?, ?, ?, ?, ?, ?)",
                [series_id, d, rule, severity, detail, now],
            )

    def upsert_ohlc(self, key: str, frame: pd.DataFrame, source: str) -> int:
        """`frame` com colunas date, open, high, low, close. Retorna linhas novas."""
        if frame.empty:
            return 0
        data = pd.DataFrame(
            {
                "key": key,
                "date": pd.to_datetime(frame["date"]).dt.date,
                "open": frame.get("open"),
                "high": frame.get("high"),
                "low": frame.get("low"),
                "close": frame["close"].astype(float),
                "source": source,
                "adj_close": frame.get("adj_close", None),
            }
        ).dropna(subset=["close"])
        before = self._ohlc_count(key)
        self.con.register("incoming_ohlc", data)
        try:
            self._run(
                "INSERT OR REPLACE INTO ohlc (key, date, open, high, low, close, source, adj_close) "
                "SELECT key, date, open, high, low, close, source, adj_close FROM incoming_ohlc"
            )
        finally:
            self.con.unregister("incoming_ohlc")
        return self._ohlc_count(key) - before

    def ohlc_total(self) -> int:
        return int(str(self._run("SELECT count(*) FROM ohlc")[0][0]))

    def _ohlc_count(self, key: str) -> int:
        return int(str(self._run("SELECT count(*) FROM ohlc WHERE key = ?", [key])[0][0]))

    def get_ohlc(self, key: str) -> pd.DataFrame:
        """DataFrame indexado por data com colunas open, high, low, close."""
        df = self.con.execute(
            "SELECT date, open, high, low, close, adj_close FROM ohlc WHERE key = ? ORDER BY date",
            [key],
        ).df()
        df.index = pd.DatetimeIndex(df.pop("date"))
        return df

    def ohlc_last_date(self, key: str) -> date | None:
        value = self._run("SELECT max(date) FROM ohlc WHERE key = ?", [key])[0][0]
        return value if isinstance(value, date) else None

    # --- B3 COTAHIST ---
    def b3_file_done(self, name: str) -> bool:
        return bool(self._run("SELECT count(*) FROM b3_files WHERE name = ?", [name])[0][0])

    def ingest_b3(self, name: str, frame: pd.DataFrame) -> int:
        """Grava um arquivo COTAHIST (anual ou diário) numa transação. Retorna linhas novas."""
        before = self.b3_count()
        self.con.register("incoming_b3", frame)
        try:
            self._run("BEGIN TRANSACTION")
            self._run(
                "INSERT OR REPLACE INTO b3_daily SELECT ticker, date, open, high, low, close, avg, "
                "trades, quantity, volume, bdi, especi, name, isin FROM incoming_b3"
            )
            self._run(
                "INSERT OR REPLACE INTO b3_files VALUES (?, ?, ?)",
                [name, len(frame), datetime.now(UTC)],
            )
            self._run("COMMIT")
        except Exception:
            self._run("ROLLBACK")
            raise
        finally:
            self.con.unregister("incoming_b3")
        return self.b3_count() - before

    def b3_count(self) -> int:
        return int(str(self._run("SELECT count(*) FROM b3_daily")[0][0]))

    def b3_range(self) -> tuple[date | None, date | None]:
        lo, hi = self._run("SELECT min(date), max(date) FROM b3_daily")[0]
        return (lo if isinstance(lo, date) else None, hi if isinstance(hi, date) else None)

    def get_b3_ohlc(self, ticker: str) -> pd.DataFrame:
        df = self.con.execute(
            "SELECT date, open, high, low, close, volume FROM b3_daily WHERE ticker = ? ORDER BY date",
            [ticker],
        ).df()
        df.index = pd.DatetimeIndex(df.pop("date"))
        return df

    def dataset_status(self) -> list[SeriesStatus]:
        """Conjuntos que não são séries únicas (Tesouro, COTAHIST, OHLC) para a tela Dados."""
        out = []
        for sid, name, source, unit, sql in [
            (
                "TESOURO",
                "Tesouro Direto (todos os títulos)",
                "tesouro",
                "taxa e PU",
                "SELECT min(date), max(date), count(*) FROM tesouro",
            ),
            (
                "COTAHIST",
                "B3: OHLC de todos os ativos à vista",
                "b3",
                "R$ (sem ajuste)",
                "SELECT min(date), max(date), count(*) FROM b3_daily",
            ),
            (
                "OHLC",
                "OHLC dos indicadores (Bitstamp, Yahoo)",
                "vários",
                "OHLC",
                "SELECT min(date), max(date), count(*) FROM ohlc",
            ),
        ]:
            lo, hi, n = self._run(sql)[0]
            if n:
                first = lo if isinstance(lo, date) else None
                last = hi if isinstance(hi, date) else None
                out.append(
                    SeriesStatus(sid, name, source, unit, "D", first, last, int(str(n)), None, 0, 0)
                )
        return out

    def replace_tesouro(self, frame: pd.DataFrame) -> int:
        """Substitui a tabela do Tesouro pelo arquivo completo. Retorna linhas novas."""
        before = self.tesouro_count()
        self.con.register("incoming_td", frame)
        try:
            self._run("BEGIN TRANSACTION")
            self._run("DELETE FROM tesouro")
            self._run(
                "INSERT INTO tesouro SELECT tipo, vencimento, date, taxa_compra, taxa_venda, "
                "pu_compra, pu_venda, pu_base FROM incoming_td"
            )
            self._run("COMMIT")
        except Exception:
            self._run("ROLLBACK")
            raise
        finally:
            self.con.unregister("incoming_td")
        return self.tesouro_count() - before

    def tesouro_count(self) -> int:
        return int(str(self._run("SELECT count(*) FROM tesouro")[0][0]))

    def tesouro_titles(self) -> pd.DataFrame:
        """Um registro por título: tipo, vencimento, período, última taxa e último PU."""
        return self.con.execute(
            """
            SELECT tipo, vencimento, min(date) AS inicio, max(date) AS fim, count(*) AS obs,
                   arg_max(taxa_compra, date) AS taxa, arg_max(pu_base, date) AS pu
            FROM tesouro GROUP BY tipo, vencimento ORDER BY tipo, vencimento
            """
        ).df()

    def get_tesouro(self, tipo: str, vencimento: date) -> pd.DataFrame:
        df = self.con.execute(
            "SELECT date, taxa_compra, taxa_venda, pu_compra, pu_venda, pu_base FROM tesouro "
            "WHERE tipo = ? AND vencimento = ? ORDER BY date",
            [tipo, vencimento],
        ).df()
        df.index = pd.DatetimeIndex(df.pop("date"))
        return df

    # leitura --------------------------------------------------------------------------------
    def count(self, series_id: str) -> int:
        rows = self._run("SELECT count(*) FROM observations WHERE series_id = ?", [series_id])
        return int(str(rows[0][0]))

    def last_date(self, series_id: str) -> date | None:
        rows = self._run("SELECT max(date) FROM observations WHERE series_id = ?", [series_id])
        value = rows[0][0]
        return value if isinstance(value, date) else None

    def get_series(
        self, series_id: str, start: date | None = None, end: date | None = None
    ) -> pd.Series:
        df = self.con.execute(
            """SELECT date, value FROM observations
               WHERE series_id = ? AND (? IS NULL OR date >= ?) AND (? IS NULL OR date <= ?)
               ORDER BY date""",
            [series_id, start, start, end, end],
        ).df()
        s = pd.Series(df["value"].to_numpy(), index=pd.DatetimeIndex(df["date"]), name=series_id)
        return s

    def status(self) -> list[SeriesStatus]:
        rows = self.con.execute(
            """SELECT s.series_id, s.name, s.source, s.unit, s.frequency,
                      min(o.date), max(o.date), count(o.date), s.updated_at,
                      (SELECT count(*) FROM quality_issues q
                        WHERE q.series_id = s.series_id AND q.severity = 'warning'),
                      (SELECT count(*) FROM quality_issues q
                        WHERE q.series_id = s.series_id AND q.severity = 'error')
               FROM series s LEFT JOIN observations o USING (series_id)
               GROUP BY ALL ORDER BY s.source, s.series_id"""
        ).fetchall()
        return [SeriesStatus(*r) for r in rows]

    def issues(self, series_id: str | None = None) -> pd.DataFrame:
        return self.con.execute(
            """SELECT series_id, date, rule, severity, detail FROM quality_issues
               WHERE ? IS NULL OR series_id = ? ORDER BY series_id, date""",
            [series_id, series_id],
        ).df()
