"""Armazenamento local em DuckDB (camada normalizada). Esquema: docs/04-base-de-dados.md §4."""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from polinvest.data.catalog import SeriesSpec
from polinvest.data.download import RawFile
from polinvest.settings import data_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS asset_access (   -- último uso de um ativo (cache "quente" por 7 dias)
    key       VARCHAR PRIMARY KEY,
    last_used TIMESTAMP NOT NULL
);
CREATE TABLE IF NOT EXISTS update_check (  -- última verificação de cada série/conjunto
    id         VARCHAR PRIMARY KEY,
    checked_at TIMESTAMP NOT NULL,
    ok         BOOLEAN NOT NULL
);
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
ALTER TABLE b3_daily ADD COLUMN IF NOT EXISTS dist SMALLINT;  -- nº de distribuição (eventos)
CREATE TABLE IF NOT EXISTS b3_events (   -- acumulativa: a B3 só mostra ~12 meses de proventos
    isin         VARCHAR NOT NULL,
    date_prior   DATE NOT NULL,      -- "data com": último pregão com direito
    kind         VARCHAR NOT NULL,   -- split | cash
    label        VARCHAR NOT NULL,   -- DESDOBRAMENTO, GRUPAMENTO, BONIFICACAO, DIVIDENDO, JRS CAP PROPRIO…
    value        DOUBLE NOT NULL,    -- multiplicador de ações (split) ou R$ por ação (cash)
    approved_on  DATE,
    payment_date DATE,
    first_seen   TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (isin, date_prior, kind, label, value)
);
CREATE TABLE IF NOT EXISTS fund_daily (   -- CVM informe diário (sem fundos exclusivos)
    fund_id  VARCHAR NOT NULL,           -- CNPJ (dígitos) [+ '-' subclasse]
    date     DATE NOT NULL,
    quota    DOUBLE NOT NULL,
    pl       DOUBLE,
    holders  INTEGER,
    inflow   DOUBLE,
    outflow  DOUBLE,
    PRIMARY KEY (fund_id, date)
);
CREATE TABLE IF NOT EXISTS fund_registry (
    fund_id VARCHAR PRIMARY KEY, name VARCHAR, kind VARCHAR, classe VARCHAR, classe_anbima VARCHAR,
    benchmark VARCHAR, publico VARCHAR, exclusivo BOOLEAN, condominio VARCHAR, situacao VARCHAR,
    gestor VARCHAR, administrador VARCHAR, inicio DATE, pl DOUBLE, taxa_adm DOUBLE,
    taxa_perf VARCHAR, source VARCHAR
);
CREATE TABLE IF NOT EXISTS fund_lamina (   -- lâmina mais recente de cada fundo
    fund_id VARCHAR PRIMARY KEY, date DATE, fantasy_name VARCHAR, site VARCHAR, publico VARCHAR,
    objetivo VARCHAR, politica VARCHAR, risco DOUBLE, taxa_adm DOUBLE, taxa_adm_max DOUBLE,
    taxa_perf VARCHAR, taxa_entrada DOUBLE, taxa_saida DOUBLE, aplic_min DOUBLE,
    dias_cotizacao DOUBLE, dias_pagamento DOUBLE, carencia DOUBLE, pct_credito_privado DOUBLE,
    pct_exterior DOUBLE, pct_alavancagem DOUBLE, indice_ref VARCHAR, rent_5anos DOUBLE,
    ref_5anos DOUBLE, anos_perda DOUBLE, remun_distribuidor VARCHAR, conflito_venda VARCHAR
);
CREATE TABLE IF NOT EXISTS fund_stats (    -- recalculada a cada atualização (tela Fundos)
    fund_id VARCHAR PRIMARY KEY, last_date DATE, first_date DATE, quota DOUBLE, pl DOUBLE,
    holders INTEGER, ret_12m DOUBLE, ret_36m_aa DOUBLE, ret_60m_aa DOUBLE, vol_12m DOUBLE,
    max_dd_36m DOUBLE, cdi_12m DOUBLE, pct_cdi_12m DOUBLE, vol_robust DOUBLE, vol_quiet DOUBLE, has_spike BOOLEAN, frac_flat DOUBLE,
    max_jump DOUBLE, max_jump_date DATE, max_gap_days INTEGER
);
CREATE TABLE IF NOT EXISTS fund_portfolio (  -- carteira (CDA CVM), já aberta através de fundos investidos
    fund_id VARCHAR PRIMARY KEY, date DATE, levels INTEGER, SOB DOUBLE, BAN DOUBLE, CRED DOUBLE,
    ACOES DOUBLE, EXT DOUBLE, CAIXA DOUBLE, FUNDO DOUBLE, CONF DOUBLE, OUTRO DOUBLE,
    credito VARCHAR, credito_why VARCHAR, detail_date DATE, sigilo DOUBLE
);
CREATE TABLE IF NOT EXISTS fund_regdoc (     -- taxas lidas do anexo/regulamento vigente na CVM (robô)
    fund_id VARCHAR PRIMARY KEY, checked_at TIMESTAMP, found BOOLEAN, docs VARCHAR, vigencia DATE,
    adm DOUBLE, adm_max DOUBLE, gestao DOUBLE, gestao_max DOUBLE, distrib_max DOUBLE, estrut DOUBLE,
    "global" DOUBLE, global_max DOUBLE, custodia_max DOUBLE, performance VARCHAR,
    nested_included BOOLEAN, status VARCHAR, total DOUBLE, total_max DOUBLE, excerpt VARCHAR
);
CREATE TABLE IF NOT EXISTS fund_fee_total (   -- taxa consolidada: própria + fundos investidos
    fund_id VARCHAR PRIMARY KEY, taxa_propria DOUBLE, taxa_propria_src VARCHAR, taxa_teto BOOLEAN,
    pct_fundos DOUBLE, taxa_investidas DOUBLE, cobertura DOUBLE, incluida BOOLEAN, taxa_total DOUBLE,
    aviso VARCHAR
);
CREATE TABLE IF NOT EXISTS cda_positions (    -- posições da CDA já lidas, por mês (evita reler o zip)
    month VARCHAR, fund_id VARCHAR, date DATE, bucket VARCHAR, label VARCHAR, child VARCHAR,
    fidc_like BOOLEAN, value DOUBLE
);
CREATE TABLE IF NOT EXISTS fund_holdings (   -- maiores posições de cada fundo (após abrir fundos investidos)
    fund_id VARCHAR, rank INTEGER, label VARCHAR, bucket VARCHAR, weight DOUBLE
);
CREATE TABLE IF NOT EXISTS fund_style (      -- análise de estilo e índice de comparação (recalculada)
    fund_id VARCHAR, weeks INTEGER, r2 DOUBLE, w_CDI DOUBLE, w_IRFM1MAIS DOUBLE, w_IMAB5 DOUBLE,
    w_IMAB5MAIS DOUBLE, w_IBOV DOUBLE, w_SMLL DOUBLE, w_IFIX DOUBLE, w_PTAX_USD DOUBLE,
    style_main VARCHAR, style_mix VARCHAR, bench_declared VARCHAR, bench VARCHAR, bench_why VARCHAR,
    bench_diverge BOOLEAN, te DOUBLE, info_ratio DOUBLE, up_capture DOUBLE, down_capture DOUBLE,
    bench_12m DOUBLE, excess_12m DOUBLE
);
CREATE TABLE IF NOT EXISTS fund_fee_hist (   -- histórico do cadastro CVM: última taxa conhecida
    fund_id VARCHAR PRIMARY KEY, taxa_adm DOUBLE, taxa_perf DOUBLE, desde DATE, taxa_texto BOOLEAN
);
CREATE TABLE IF NOT EXISTS fund_extrato (  -- extrato anual CVM: regras do fundo (o mais recente)
    fund_id VARCHAR PRIMARY KEY, date DATE, condominio VARCHAR, dias_resgate DOUBLE,
    dias_conversao DOUBLE, carencia DOUBLE, tipo_dia VARCHAR, taxa_adm DOUBLE, taxa_perf VARCHAR,
    aplic_min DOUBLE, cred_priv BOOLEAN, max_cred_priv DOUBLE, exterior BOOLEAN, max_exterior DOUBLE
);
CREATE TABLE IF NOT EXISTS fund_override (  -- ajustes manuais da classificação efetiva
    fund_id VARCHAR NOT NULL, field VARCHAR NOT NULL, value VARCHAR NOT NULL, updated_at TIMESTAMPTZ,
    PRIMARY KEY (fund_id, field)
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


# Estatísticas por fundo. Proteções contra dados ruins da CVM:
# - lacunas: a cota de referência de 12/36/60 meses precisa estar a no máximo GAP_TOL dias da data
#   exata; retornos através de buracos de mais de 7 dias ficam fora da volatilidade;
# - saltos: guarda o maior retorno diário (3 anos) e a mediana dos |retornos| para a checagem
#   de "dados suspeitos" (fund_rating.suspicion); vol_robust (MAD) não é afetada por um salto isolado.
FUND_STATS_SQL = """
CREATE OR REPLACE TABLE fund_stats AS
WITH last AS (
    SELECT max(date) AS d FROM fund_daily
), active AS (   -- fundos com cota no último mês da base
    SELECT fund_id, max(date) AS last_date, min(date) AS first_date
    FROM fund_daily GROUP BY fund_id
    HAVING max(date) >= (SELECT d FROM last) - INTERVAL 31 DAY
), recent AS (
    SELECT f.fund_id, f.date, f.quota, f.pl, f.holders, a.last_date, a.first_date
    FROM fund_daily f JOIN active a USING (fund_id)
    WHERE f.date >= a.last_date - INTERVAL 1840 DAY
), ref AS (
    SELECT fund_id,
        arg_max(quota, date) AS q_last, arg_max(pl, date) AS pl, arg_max(holders, date) AS holders,
        any_value(last_date) AS last_date, any_value(first_date) AS first_date,
        arg_max(quota, date) FILTER (WHERE date <= last_date - INTERVAL 365 DAY
                                       AND date >= last_date - INTERVAL 375 DAY) AS q12,
        arg_max(quota, date) FILTER (WHERE date <= last_date - INTERVAL 1095 DAY
                                       AND date >= last_date - INTERVAL 1105 DAY) AS q36,
        arg_max(quota, date) FILTER (WHERE date <= last_date - INTERVAL 1825 DAY
                                       AND date >= last_date - INTERVAL 1835 DAY) AS q60
    FROM recent GROUP BY fund_id
), steps AS (
    SELECT fund_id, date, last_date, ln(quota / lag(quota) OVER w) AS r,
           ln(lead(quota) OVER w / quota) AS r_next,
           date - lag(date) OVER w AS gap,
           quota / max(quota) OVER (PARTITION BY fund_id ORDER BY date ROWS UNBOUNDED PRECEDING) - 1 AS dd
    FROM recent WHERE date >= last_date - INTERVAL 1095 DAY
    WINDOW w AS (PARTITION BY fund_id ORDER BY date)
), market AS (  -- dias em que muitos fundos mexeram forte juntos (crise, eleição): movimento real
    SELECT date, frac_big, lag(frac_big) OVER (ORDER BY date) AS prev_big FROM (
        SELECT date, avg(CASE WHEN abs(r) > 0.02 THEN 1.0 ELSE 0.0 END) AS frac_big
        FROM steps WHERE gap <= 7 GROUP BY date HAVING count(*) > 100
    )
), flagged AS (
    SELECT s.*, coalesce(m.frac_big, 0) < 0.03 AND coalesce(m.prev_big, 0) < 0.03 AS quiet,  -- e na véspera (FICs repassam D+1)
        -- pico que volta no dia seguinte (cota digitada errada, corrigida depois)
        abs(s.r) > 0.02 AND abs(s.r_next) > 0.02 AND sign(s.r) <> sign(s.r_next)
            AND abs(s.r + s.r_next) < 0.5 * abs(s.r) AS spike
    FROM steps s LEFT JOIN market m USING (date)
), risk AS (
    SELECT fund_id,
        stddev_samp(r) FILTER (WHERE date >= last_date - INTERVAL 365 DAY AND gap <= 7) * sqrt(252) AS vol,
        stddev_samp(r) FILTER (WHERE date >= last_date - INTERVAL 365 DAY AND gap <= 7 AND quiet)
            * sqrt(252) AS vol_quiet,
        mad(r) FILTER (WHERE date >= last_date - INTERVAL 365 DAY AND gap <= 7) * 1.4826 * sqrt(252) AS vol_robust,
        max(abs(r)) FILTER (WHERE gap <= 7 AND (quiet OR spike)) AS max_jump,
        arg_max(date, abs(r)) FILTER (WHERE gap <= 7 AND (quiet OR spike)) AS max_jump_date,
        avg(CASE WHEN r = 0 THEN 1.0 ELSE 0.0 END) FILTER (WHERE date >= last_date - INTERVAL 365 DAY)
            AS frac_flat,
        bool_or(spike) FILTER (WHERE gap <= 7 AND abs(r) > 0.02) AS has_spike,
        max(gap) FILTER (WHERE date >= last_date - INTERVAL 365 DAY) AS max_gap_days,
        min(dd) AS max_dd
    FROM flagged GROUP BY fund_id
), cdi AS (     -- CDI acumulado nos últimos 12 meses da base (série SGS 12, % ao dia)
    SELECT exp(sum(ln(1 + value / 100))) - 1 AS c12 FROM observations
    WHERE series_id = 'CDI' AND date > (SELECT d FROM last) - INTERVAL 365 DAY AND date <= (SELECT d FROM last)
)
SELECT ref.fund_id, ref.last_date, ref.first_date, ref.q_last AS quota, ref.pl, ref.holders,
    ref.q_last / ref.q12 - 1 AS ret_12m,
    pow(ref.q_last / ref.q36, 1.0 / 3) - 1 AS ret_36m_aa,
    pow(ref.q_last / ref.q60, 1.0 / 5) - 1 AS ret_60m_aa,
    risk.vol AS vol_12m, risk.max_dd AS max_dd_36m,
    (SELECT c12 FROM cdi) AS cdi_12m,                       -- retorno do CDI em 12 meses
    CASE WHEN (SELECT c12 FROM cdi) > 0 THEN (ref.q_last / ref.q12 - 1) / (SELECT c12 FROM cdi) END
        AS pct_cdi_12m,
    risk.vol_robust, risk.vol_quiet, coalesce(risk.has_spike, false) AS has_spike, risk.frac_flat,
    exp(risk.max_jump) - 1 AS max_jump, risk.max_jump_date,
    CAST(risk.max_gap_days AS INTEGER) AS max_gap_days
FROM ref LEFT JOIN risk USING (fund_id)
"""


class DataStoreBusy(RuntimeError):
    """A base está aberta para escrita por outro processo (ex.: 'polinvest data update')."""


def _is_busy(exc: Exception) -> bool:
    """A base está aberta por outro processo (Linux: "lock"; Windows: "used by another
    process" / "already open")."""
    text = str(exc).lower()
    return any(k in text for k in ("lock", "another process", "already open"))


def _connect(path: Path, wait_seconds: float) -> duckdb.DuckDBPyConnection:
    """Abre a base; se outro processo a estiver usando, tenta de novo por alguns segundos."""
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            return duckdb.connect(str(path))
        except duckdb.IOException as exc:
            if not _is_busy(exc):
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


_SCHEMA_LOCK = threading.Lock()


class DataStore:
    def __init__(self, path: Path | None = None, *, wait_seconds: float = 8.0) -> None:
        self.path = path or default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.con = _connect(self.path, wait_seconds)
        # várias conexões do mesmo processo (gráfico buscando sob demanda durante a carga)
        # criando o esquema ao mesmo tempo dariam conflito de escrita no catálogo
        with _SCHEMA_LOCK:
            for stmt in filter(str.strip, SCHEMA.split(";")):
                self._run(stmt)
            if "detail_date" not in self._columns("fund_portfolio"):  # base de versão anterior
                self._run("ALTER TABLE fund_portfolio ADD COLUMN detail_date DATE")
                self._run("ALTER TABLE fund_portfolio ADD COLUMN sigilo DOUBLE")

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

    def b3_file_recent(self, name: str, since: date) -> bool:
        rows = self._run("SELECT ingested_at FROM b3_files WHERE name = ?", [name])
        if not rows or not isinstance(rows[0][0], datetime):
            return False
        return rows[0][0].date() >= since

    def mark_b3_file(self, name: str, rows: int) -> None:
        self._run(
            "INSERT OR REPLACE INTO b3_files VALUES (?, ?, ?)", [name, rows, datetime.now(UTC)]
        )

    def ingest_b3(self, name: str, frame: pd.DataFrame) -> int:
        """Grava um arquivo COTAHIST (anual ou diário) numa transação. Retorna linhas novas."""
        before = self.b3_count()
        self.con.register("incoming_b3", frame)
        try:
            self._run("BEGIN TRANSACTION")
            self._run(
                "INSERT OR REPLACE INTO b3_daily (ticker, date, open, high, low, close, avg, trades, "
                "quantity, volume, bdi, especi, name, isin, dist) SELECT ticker, date, open, high, low, "
                "close, avg, trades, quantity, volume, bdi, especi, name, isin, "
                + ("dist" if "dist" in frame else "NULL")
                + " FROM incoming_b3"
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

    def b3_missing_dist(self) -> bool:
        return bool(self._run("SELECT count(*) FROM b3_daily WHERE dist IS NULL")[0][0])

    def backfill_b3_dist(self, frame: pd.DataFrame) -> None:
        """Preenche o nº de distribuição de linhas antigas (migração, a partir do RAW guardado)."""
        self.con.register("incoming_dist", frame[["ticker", "date", "dist"]])
        try:
            self._run(
                "UPDATE b3_daily SET dist = i.dist FROM incoming_dist i "
                "WHERE b3_daily.ticker = i.ticker AND b3_daily.date = i.date AND b3_daily.dist IS NULL"
            )
        finally:
            self.con.unregister("incoming_dist")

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

    # --- proventos e eventos ---
    def add_b3_events(self, frame: pd.DataFrame) -> int:
        """Acrescenta eventos sem apagar os antigos. Retorna quantos são novos."""
        if frame.empty:
            return 0
        before = self.b3_events_count()
        data = frame.assign(first_seen=datetime.now(UTC))
        self.con.register("incoming_ev", data)
        try:
            self._run(
                "INSERT OR IGNORE INTO b3_events SELECT isin, date_prior, kind, label, value, "
                "approved_on, payment_date, first_seen FROM incoming_ev WHERE isin IS NOT NULL"
            )
        finally:
            self.con.unregister("incoming_ev")
        return self.b3_events_count() - before

    def b3_events_count(self) -> int:
        return int(str(self._run("SELECT count(*) FROM b3_events")[0][0]))

    def b3_tickers(self, since: date) -> list[str]:
        rows = self._run("SELECT DISTINCT ticker FROM b3_daily WHERE date >= ? ORDER BY 1", [since])
        return [str(r[0]) for r in rows]

    def b3_companies(self, since: date) -> list[str]:
        """Códigos de emissor (4 letras) de ações e FIIs negociados desde ``since``."""
        rows = self._run(
            "SELECT DISTINCT substr(ticker, 1, 4) FROM b3_daily WHERE date >= ? AND bdi IN ('02', '12') "
            "ORDER BY 1",
            [since],
        )
        return [str(r[0]) for r in rows]

    def replace_inferred_events(self, frame: pd.DataFrame) -> int:
        """Troca os eventos deduzidos (label INFERIDO) pelos recalculados."""
        self._run("DELETE FROM b3_events WHERE label = 'INFERIDO'")
        return self.add_b3_events(frame)

    def get_b3_events(self, ticker: str) -> pd.DataFrame:
        """Eventos dos ISINs que o ticker já teve (ticker pode trocar de ISIN ao longo do tempo)."""
        return self.con.execute(
            "SELECT DISTINCT e.date_prior, e.kind, e.label, e.value FROM b3_events e "
            "WHERE e.isin IN (SELECT DISTINCT isin FROM b3_daily WHERE ticker = ?) ORDER BY 1",
            [ticker],
        ).df()

    def get_b3_adjusted(self, ticker: str, *, total_return: bool = False) -> pd.DataFrame:
        from polinvest.data.sources import b3_events

        return b3_events.adjust(
            self.get_b3_ohlc(ticker), self.get_b3_events(ticker), total_return=total_return
        )

    # --- fundos (CVM) ---
    def ingest_funds_daily(self, name: str, frame: pd.DataFrame) -> int:
        before = self.fund_rows()
        self.con.register("incoming_fd", frame)
        try:
            self._run("BEGIN TRANSACTION")
            self._run(
                "INSERT OR REPLACE INTO fund_daily SELECT fund_id, date, quota, pl, holders, inflow, "
                "outflow FROM incoming_fd"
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
            self.con.unregister("incoming_fd")
        return self.fund_rows() - before

    def fund_rows(self) -> int:
        return int(str(self._run("SELECT count(*) FROM fund_daily")[0][0]))

    def fund_last_date(self) -> date | None:
        d = self._run("SELECT max(date) FROM fund_daily")[0][0]
        return d if isinstance(d, date) else None

    def replace_fund_fee_hist(self, frame: pd.DataFrame) -> None:
        self.con.register("incoming_fee", frame)
        try:
            self._run("BEGIN TRANSACTION")
            self._run("DELETE FROM fund_fee_hist")
            self._run("INSERT INTO fund_fee_hist SELECT * FROM incoming_fee")
            self._run("COMMIT")
        except Exception:
            self._run("ROLLBACK")
            raise
        finally:
            self.con.unregister("incoming_fee")

    def replace_fund_registry(self, frame: pd.DataFrame) -> None:
        self.con.register("incoming_reg", frame)
        try:
            self._run("BEGIN TRANSACTION")
            self._run("DELETE FROM fund_registry")
            self._run("INSERT INTO fund_registry SELECT * FROM incoming_reg")
            self._run("COMMIT")
        except Exception:
            self._run("ROLLBACK")
            raise
        finally:
            self.con.unregister("incoming_reg")

    def upsert_fund_lamina(self, frame: pd.DataFrame) -> None:
        """Mantém a lâmina mais recente de cada fundo."""
        self.con.register("incoming_lam", frame)
        try:
            self._run(
                "INSERT OR REPLACE INTO fund_lamina SELECT i.* FROM incoming_lam i "
                "LEFT JOIN fund_lamina l USING (fund_id) WHERE l.date IS NULL OR i.date >= l.date"
            )
        finally:
            self.con.unregister("incoming_lam")

    def fund_prev_ids(self) -> set[str]:
        """CNPJs de fundos de previdência (mantidos mesmo sendo "exclusivos" da seguradora)."""
        from polinvest.data.sources.cvm import PREV_PATTERN

        rows = self._run(
            "SELECT fund_id FROM fund_registry WHERE regexp_matches(upper(name), ?) "
            "OR classe_anbima ILIKE 'previd%'",
            [PREV_PATTERN],
        )
        return {str(r[0]) for r in rows}

    def record_check(self, item_id: str, ok: bool) -> None:
        """Marca que a série/conjunto foi verificado agora (``ok``: sem falha)."""
        with contextlib.suppress(duckdb.Error):
            self.con.execute(
                "INSERT OR REPLACE INTO update_check VALUES (?, ?, ?)",
                [item_id, datetime.now(), ok],
            )

    def checks(self) -> dict[str, tuple[datetime, bool]]:
        rows = self._run("SELECT id, checked_at, ok FROM update_check")
        return {str(r[0]): (r[1], bool(r[2])) for r in rows if isinstance(r[1], datetime)}

    def touch_assets(self, keys: Iterable[str]) -> None:
        """Marca ativos como usados agora: a limpeza mantém o histórico diário completo deles."""
        now = datetime.now()
        rows = [(str(k), now) for k in keys]
        if rows:
            with contextlib.suppress(duckdb.Error):
                self.con.executemany("INSERT OR REPLACE INTO asset_access VALUES (?, ?)", rows)

    def get_fund_quota(self, fund_id: str) -> pd.Series:
        self.touch_assets([f"FI:{fund_id}"])
        df = self.con.execute(
            "SELECT date, quota FROM fund_daily WHERE fund_id = ? ORDER BY date", [fund_id]
        ).df()
        return pd.Series(df["quota"].to_numpy(), index=pd.DatetimeIndex(df["date"]), name=fund_id)

    def fund_info(self, fund_id: str) -> dict[str, object]:
        """Cadastro + lâmina + estatísticas de um fundo (dicionário plano)."""
        out: dict[str, object] = {}
        tables = ["fund_registry", "fund_lamina", "fund_stats", "fund_extrato", "fund_portfolio"]
        tables += ["fund_style", "fund_fee_hist", "fund_regdoc", "fund_fee_total"]
        if self._run(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = 'fund_rating'"
        )[0][0]:
            tables.append("fund_rating")
        for table in tables:
            base = fund_id.split("-")[0]  # subclasse herda cadastro, lâmina e extrato da classe
            cur = self.con.execute(
                f"SELECT * FROM {table} WHERE fund_id IN (?, ?) ORDER BY fund_id = ? DESC LIMIT 1",
                [fund_id, base, fund_id],
            )
            row = cur.fetchone()
            if row is not None:
                cols = [d[0] for d in cur.description or []]
                for c, v in zip(cols, row, strict=True):
                    out[f"{table.removeprefix('fund_')}.{c}"] = v
        return out

    def replace_fund_portfolio(self, summary: pd.DataFrame, top: pd.DataFrame) -> None:
        """Troca as carteiras resumidas (recalculadas a partir dos últimos meses da CDA)."""
        self.con.register("incoming_pf", summary)
        self.con.register("incoming_top", top)
        try:
            self._run("DELETE FROM fund_portfolio")
            self._run(
                "INSERT INTO fund_portfolio SELECT fund_id, date, levels, SOB, BAN, CRED, ACOES, EXT, "
                "CAIXA, FUNDO, CONF, OUTRO, credito, credito_why, detail_date, sigilo FROM incoming_pf"
            )
            self._run("DELETE FROM fund_holdings")
            self._run(
                "INSERT INTO fund_holdings SELECT fund_id, rank, label, bucket, weight FROM incoming_top"
            )
        finally:
            self.con.unregister("incoming_pf")
            self.con.unregister("incoming_top")

    def system_summary(self) -> dict[str, object]:
        """Números para a sessão Status: fundos, taxas, regulamentos e carteiras. Cada consulta
        é independente (tabela vazia ou ausente não derruba as outras)."""
        out: dict[str, object] = {}
        queries = {
            "funds_active": """SELECT count(DISTINCT split_part(fund_id, '-', 1)) FROM fund_stats
                WHERE last_date >= (SELECT max(last_date) FROM fund_stats) - INTERVAL 20 DAY""",
            "funds_last": "SELECT max(last_date) FROM fund_stats",
            "funds_with_fee": """SELECT count(*) FROM fund_fee_total t WHERE t.taxa_total IS NOT NULL
                AND t.fund_id IN (SELECT split_part(fund_id, '-', 1) FROM fund_stats
                WHERE last_date >= (SELECT max(last_date) FROM fund_stats) - INTERVAL 20 DAY)""",
            "funds_nested": "SELECT count(*) FROM fund_fee_total WHERE aviso <> ''",
            "reg_checked": "SELECT count(*) FROM fund_regdoc",
            "reg_ok": "SELECT count(*) FROM fund_regdoc WHERE status = 'ok'",
            "reg_partial": "SELECT count(*) FROM fund_regdoc WHERE status = 'parcial'",
            "reg_failed": "SELECT count(*) FROM fund_regdoc WHERE status IN ('falhou', 'não achado')",
            "reg_last": "SELECT max(checked_at) FROM fund_regdoc",
            "cda_last": "SELECT max(date) FROM cda_positions",
        }
        for key, sql in queries.items():
            try:
                row = self.con.execute(sql).fetchone()
                out[key] = row[0] if row else None
            except duckdb.Error:
                out[key] = None
        try:
            out["db_bytes"] = self.path.stat().st_size
        except OSError:
            out["db_bytes"] = None
        return out

    # --- robô de regulamentos e taxa consolidada -------------------------------------------------
    def regdoc_names(self, fund_id: str) -> set[str]:
        rows = self._run("SELECT docs FROM fund_regdoc WHERE fund_id = ?", [fund_id])
        if not rows or not rows[0][0]:
            return set()
        return {d.split(":", 1)[1] for d in str(rows[0][0]).split("|") if ":" in d}

    def save_regdoc(self, fund_id: str, found: bool, docs: list[tuple[str, str, str]],
                    row: dict[str, object] | None) -> None:  # fmt: skip
        """Grava o resultado da leitura. ``row`` None: documentos iguais aos já lidos (só a data)."""
        names = "|".join(f"{kind}:{name}" for kind, name, _v in docs)
        vig = max((v for _k, _n, v in docs if v), default=None)
        if row is None:
            self._run(
                "UPDATE fund_regdoc SET checked_at = now(), found = ?, docs = ? WHERE fund_id = ?",
                [found, names, fund_id],
            )
            return
        cols = ["adm", "adm_max", "gestao", "gestao_max", "distrib_max", "estrut", "global",
                "global_max", "custodia_max", "performance", "nested_included", "status", "total",
                "total_max", "excerpt"]  # fmt: skip
        self._run(
            "INSERT OR REPLACE INTO fund_regdoc VALUES (?, now(), ?, ?, ?, "
            + ", ".join("?" for _ in cols)
            + ")",
            [fund_id, found, names, vig, *[row.get(c) for c in cols]],
        )

    def regdoc_candidates(
        self,
        limit: int,
        recheck_days: int = 120,
        prefer: Iterable[str] = (),
        only: Iterable[str] | None = None,
    ) -> list[str]:
        """Fundos (CNPJ da classe) a consultar: nunca consultados ou vencidos; primeiro os de
        ``prefer`` (os das carteiras e universos do usuário), depois os sem taxa, os que investem
        em outros fundos e os maiores. ``only``: só entre estes (CNPJ, com ou sem sufixo)."""
        only_ids = None if only is None else sorted({str(x).split("-")[0] for x in only})
        rows = self._run(
            f"""
            WITH f AS (
                SELECT split_part(s.fund_id, '-', 1) AS id, max(s.pl) AS pl FROM fund_stats s
                WHERE s.last_date >= (SELECT max(last_date) FROM fund_stats) - INTERVAL 20 DAY
                GROUP BY 1
            ), fees AS (
                SELECT fund_id AS id, taxa_adm FROM fund_lamina WHERE taxa_adm IS NOT NULL
                UNION ALL SELECT fund_id, taxa_adm FROM fund_extrato WHERE taxa_adm IS NOT NULL
            ), fic AS (SELECT DISTINCT fund_id AS id FROM cda_positions WHERE bucket = 'FUNDO')
            SELECT f.id FROM f
            LEFT JOIN fund_regdoc r ON r.fund_id = f.id
            WHERE (r.checked_at IS NULL OR r.checked_at < now() - INTERVAL {int(recheck_days)} DAY)
              AND (?::VARCHAR[] IS NULL OR list_contains(?::VARCHAR[], f.id))
            ORDER BY NOT list_contains(?::VARCHAR[], f.id), (f.id IN (SELECT id FROM fees)),
                     (f.id NOT IN (SELECT id FROM fic)), r.checked_at NULLS FIRST,
                     f.pl DESC NULLS LAST
            LIMIT {int(limit)}
            """,
            [only_ids, only_ids, sorted(set(prefer))],
        )
        return [str(r[0]) for r in rows]

    def compute_fee_total(self) -> int:
        """Taxa total de cada fundo: a própria + a dos fundos investidos (pela carteira da CVM, em
        cascata). Se o regulamento diz que a taxa máxima já inclui as dos investidos, não soma de
        novo (usa a maior das duas). Grava avisos legíveis em ``fund_fee_total``."""
        own = self.con.execute(
            """
            WITH ids AS (SELECT DISTINCT split_part(fund_id, '-', 1) AS id FROM fund_stats
                         UNION SELECT DISTINCT child FROM cda_positions WHERE child <> '')
            SELECT ids.id AS fund_id,
                   coalesce(CASE WHEN g.status = 'ok' THEN g.total END, l.taxa_adm, e.taxa_adm,
                            r.taxa_adm, g.total_max, h.taxa_adm) AS taxa,
                   CASE WHEN g.status = 'ok' AND g.total IS NOT NULL THEN 'regulamento CVM'
                        WHEN l.taxa_adm IS NOT NULL THEN 'lâmina'
                        WHEN e.taxa_adm IS NOT NULL THEN 'extrato'
                        WHEN r.taxa_adm IS NOT NULL THEN 'cadastro antigo'
                        WHEN g.total_max IS NOT NULL THEN 'regulamento CVM (teto)'
                        WHEN h.taxa_adm IS NOT NULL THEN 'histórico do cadastro' END AS src,
                   coalesce(g.nested_included, false) AS incluida
            FROM ids
            LEFT JOIN fund_regdoc g ON g.fund_id = ids.id
            LEFT JOIN fund_lamina l ON l.fund_id = ids.id
            LEFT JOIN fund_extrato e ON e.fund_id = ids.id
            LEFT JOIN fund_registry r ON r.fund_id = ids.id
            LEFT JOIN fund_fee_hist h ON h.fund_id = ids.id
            """
        ).df()
        edges = self.con.execute(
            """
            WITH last AS (SELECT fund_id, max(date) AS d FROM cda_positions GROUP BY 1),
            pos AS (SELECT c.* FROM cda_positions c JOIN last l ON c.fund_id = l.fund_id AND c.date = l.d),
            tot AS (SELECT fund_id, sum(value) AS t FROM pos GROUP BY 1)
            SELECT p.fund_id, p.child, sum(p.value) / any_value(t.t) AS w
            FROM pos p JOIN tot t USING (fund_id)
            WHERE p.bucket = 'FUNDO' AND p.child <> '' AND p.child <> p.fund_id AND t.t > 0
            GROUP BY p.fund_id, p.child
            """
        ).df()
        from polinvest.market.fund_fees import consolidate

        out = consolidate(own, edges)
        self.con.register("incoming_fee_total", out)
        try:
            self._run("DELETE FROM fund_fee_total")
            self._run("INSERT INTO fund_fee_total SELECT * FROM incoming_fee_total")
        finally:
            self.con.unregister("incoming_fee_total")
        return len(out)

    def cda_months(self) -> set[str]:
        return {str(r[0]) for r in self._run("SELECT DISTINCT month FROM cda_positions")}

    def replace_cda_month(self, month: str, pos: pd.DataFrame) -> None:
        """Guarda as posições lidas de um mês da CDA (substitui a versão anterior do mês)."""
        frame = pos.assign(month=month)[
            ["month", "fund_id", "date", "bucket", "label", "child", "fidc_like", "value"]
        ]
        self.con.register("incoming_cda", frame)
        try:
            self._run("BEGIN TRANSACTION")
            self._run("DELETE FROM cda_positions WHERE month = ?", [month])
            self._run("INSERT INTO cda_positions SELECT * FROM incoming_cda")
            self._run("COMMIT")
        except Exception:
            self._run("ROLLBACK")
            raise
        finally:
            self.con.unregister("incoming_cda")

    def cda_positions(self, months: list[str]) -> list[pd.DataFrame]:
        """Posições guardadas dos meses pedidos (um DataFrame por mês); apaga os meses fora da lista."""
        if months:
            marks = ", ".join("?" for _ in months)
            self._run(f"DELETE FROM cda_positions WHERE month NOT IN ({marks})", list(months))
        out = []
        for m in months:
            df = self.con.execute(
                "SELECT fund_id, date, bucket, label, child, fidc_like, value FROM cda_positions "
                "WHERE month = ?",
                [m],
            ).df()
            if not df.empty:
                out.append(df)
        return out

    def fund_holdings(self, fund_id: str) -> list[tuple[str, str, float]]:
        """Maiores posições (rótulo, grupo, peso) do fundo; subclasse usa a carteira da classe."""
        rows = self._run(
            "SELECT label, bucket, weight FROM fund_holdings WHERE fund_id = ? ORDER BY rank",
            [fund_id.split("-")[0]],
        )
        return [(str(a), str(b), float(str(c))) for a, b, c in rows]

    def upsert_fund_extrato(self, frame: pd.DataFrame) -> None:
        """Mantém o extrato mais recente de cada fundo."""
        self.con.register("incoming_ext", frame)
        try:
            self._run(
                "INSERT OR REPLACE INTO fund_extrato SELECT i.* FROM incoming_ext i "
                "LEFT JOIN fund_extrato e USING (fund_id) WHERE e.date IS NULL OR i.date >= e.date"
            )
        finally:
            self.con.unregister("incoming_ext")

    def _funds_base(self) -> pd.DataFrame:
        """Fundos ativos (sem exclusivos, exceto previdência) com cadastro, lâmina, extrato e números."""
        from polinvest.data.sources.cvm import PREV_PATTERN

        return (
            self.con.execute(
                """
            SELECT s.fund_id,
                   coalesce(r.name, l.fantasy_name, s.fund_id)
                       || CASE WHEN contains(s.fund_id, '-') THEN ' (subclasse ' || split_part(s.fund_id, '-', 2) || ')'
                               ELSE '' END AS name,
                   coalesce(r.classe_anbima, r.classe, '') AS classe,
                   coalesce(nullif(r.gestor, ''), r.administrador, '') AS gestor,
                   CASE WHEN prev THEN 'Previdência (via plano PGBL/VGBL)' ELSE coalesce(r.publico, '') END
                       AS publico, coalesce(r.benchmark, l.indice_ref, '') AS benchmark,
                   s.pl, s.holders,
                   coalesce(l.taxa_adm, e.taxa_adm, r.taxa_adm, h.taxa_adm) AS taxa_adm,
                   coalesce(ft.taxa_total, l.taxa_adm, e.taxa_adm, r.taxa_adm, h.taxa_adm) AS taxa_total,
                   ft.aviso AS taxa_aviso, ft.taxa_propria_src, ft.taxa_teto, ft.pct_fundos,
                   ft.taxa_investidas, ft.incluida AS taxa_incluida,
                   CASE WHEN l.taxa_adm IS NOT NULL THEN 'lâmina'
                        WHEN e.taxa_adm IS NOT NULL THEN 'extrato ' || strftime(e.date, '%m/%Y')
                        WHEN r.taxa_adm IS NOT NULL THEN 'cadastro antigo'
                        WHEN h.taxa_adm IS NOT NULL THEN 'histórico do cadastro, desde '
                             || strftime(h.desde, '%m/%Y')
                             || CASE WHEN h.taxa_texto THEN ' (lida do texto)' ELSE '' END
                   END AS taxa_src,
                   coalesce(l.taxa_perf, e.taxa_perf, r.taxa_perf) AS taxa_perf,
                   l.risco AS risco_lamina, coalesce(l.aplic_min, e.aplic_min) AS aplic_min,
                   coalesce(e.condominio, r.condominio, '') AS condominio,
                   e.dias_resgate AS ext_dias, e.tipo_dia AS ext_tipo_dia, e.date AS ext_date,
                   e.carencia, l.dias_cotizacao + coalesce(l.dias_pagamento, 0) AS lam_dias,
                   s.ret_12m, s.cdi_12m, s.ret_36m_aa, s.ret_60m_aa, s.vol_12m, s.max_dd_36m,
                   s.vol_robust, s.vol_quiet, s.has_spike, s.frac_flat, s.max_jump, s.max_jump_date, s.max_gap_days,
                   st.bench, st.bench_why, st.bench_diverge, st.style_mix, st.r2 AS style_r2,
                   st.te, st.info_ratio, st.excess_12m, st.bench_12m, st.up_capture, st.down_capture,
                   p.credito AS cart_credito, p.credito_why AS cart_credito_why, p.date AS cart_date,
                   s.first_date, s.last_date, l.fund_id IS NOT NULL AS has_lamina, coalesce(r.kind, '') AS kind
            FROM fund_stats s
            LEFT JOIN (
                SELECT *, (regexp_matches(upper(name), $prev) OR classe_anbima ILIKE 'previd%') AS prev
                FROM fund_registry
            ) r ON r.fund_id = split_part(s.fund_id, '-', 1)   -- subclasse herda o cadastro da classe
            LEFT JOIN fund_lamina l ON l.fund_id IN (s.fund_id, split_part(s.fund_id, '-', 1))
            LEFT JOIN fund_extrato e ON e.fund_id = split_part(s.fund_id, '-', 1)
            LEFT JOIN fund_fee_hist h ON h.fund_id = split_part(s.fund_id, '-', 1)
            LEFT JOIN fund_fee_total ft ON ft.fund_id = split_part(s.fund_id, '-', 1)
            LEFT JOIN fund_portfolio p ON p.fund_id = split_part(s.fund_id, '-', 1)
            LEFT JOIN fund_style st ON st.fund_id = s.fund_id
            WHERE coalesce(r.exclusivo, false) = false OR prev
            ORDER BY s.pl DESC NULLS LAST
            """,
                {"prev": PREV_PATTERN},
            )
            .df()
            .drop_duplicates("fund_id")
        )

    def fund_overrides(self) -> dict[tuple[str, str], str]:
        rows = self._run("SELECT fund_id, field, value FROM fund_override")
        return {(str(f), str(k)): str(v) for f, k, v in rows}

    def set_fund_override(self, fund_id: str, field: str, value: str | None) -> None:
        """Ajuste manual de tipo/risco/liquidez efetivos (None volta ao automático)."""
        if value is None:
            self._run("DELETE FROM fund_override WHERE fund_id = ? AND field = ?", [fund_id, field])
        else:
            self._run(
                "INSERT OR REPLACE INTO fund_override VALUES (?, ?, ?, ?)",
                [fund_id, field, value, datetime.now(UTC)],
            )

    def rate_funds(self) -> int:
        """Recalcula a classificação efetiva e as estrelas de todos os fundos (tabela fund_rating)."""
        from polinvest.market.fund_rating import build

        base = self._funds_base()
        rating = (
            build(base, self.fund_overrides())
            if not base.empty
            else pd.DataFrame({"fund_id": pd.Series(dtype=str)})
        )
        self.con.register("incoming_rating", rating)
        try:
            self._run("CREATE OR REPLACE TABLE fund_rating AS SELECT * FROM incoming_rating")
        finally:
            self.con.unregister("incoming_rating")
        return len(rating)

    def _columns(self, table: str) -> set[str]:
        rows = self._run(
            "SELECT column_name FROM information_schema.columns WHERE table_name = ?", [table]
        )
        return {str(r[0]) for r in rows}

    def funds_table(self) -> pd.DataFrame:
        """Fundos ativos + classificação efetiva e estrelas (tela Fundos)."""
        if "frac_flat" not in self._columns("fund_stats"):  # base de versão anterior
            self.compute_fund_stats()
            self._run("DROP TABLE IF EXISTS fund_rating")
        if (
            not self._run("SELECT count(*) FROM fund_style")[0][0]
            and self._run("SELECT count(*) FROM fund_stats")[0][0]
        ):
            self.compute_fund_style()  # base de versão anterior: calcula o estilo uma vez
            self._run("DROP TABLE IF EXISTS fund_rating")
        if self._columns("fund_rating") and "p_info_ratio" not in self._columns("fund_rating"):
            self._run("DROP TABLE fund_rating")
        base = self._funds_base()
        if base.empty:
            return base
        has = self._run(
            "SELECT count(*) FROM information_schema.tables WHERE table_name = 'fund_rating'"
        )[0][0]
        if not has or not self._run("SELECT count(*) FROM fund_rating")[0][0]:
            self.rate_funds()
        rating = self.con.execute("SELECT * FROM fund_rating").df()
        return base.merge(rating, on="fund_id", how="left")

    def compute_fund_style(self) -> int:
        """Análise de estilo + índice de comparação de cada fundo ativo (tabela fund_style)."""
        from polinvest.data.catalog import SERIES
        from polinvest.data.transforms import accumulate
        from polinvest.market import fund_style

        quotas = self.con.execute(
            """
            WITH last AS (SELECT max(date) AS d FROM fund_daily)
            SELECT f.fund_id, date_trunc('week', f.date) + INTERVAL 4 DAY AS week,
                   arg_max(f.quota, f.date) AS quota
            FROM fund_daily f JOIN fund_stats s USING (fund_id)
            WHERE f.date >= (SELECT d FROM last) - INTERVAL 1110 DAY
            GROUP BY ALL
            """
        ).df()
        if quotas.empty:
            return 0
        funds = quotas.pivot(index="week", columns="fund_id", values="quota")
        funds.index = pd.DatetimeIndex(funds.index)
        start = funds.index.min() - pd.Timedelta(days=400)
        levels = {}
        for key in fund_style.BENCHMARKS:
            rows = self._run(
                "SELECT date, value FROM observations WHERE series_id = ? AND date >= ? ORDER BY date",
                [key, start.date()],
            )
            if not rows:
                continue
            s = pd.Series(
                [float(str(v)) for _d, v in rows], index=pd.DatetimeIndex([d for d, _v in rows])
            )
            spec = SERIES.get(key)
            if spec is not None and spec.kind.compounds:
                s = accumulate(s, base=100.0)  # CDI: taxa diária → índice acumulado
            levels[key] = fund_style.weekly(s)
        indices = pd.DataFrame(levels).reindex(funds.index).ffill()
        declared: dict[object, object] = dict(
            self._run(  # type: ignore[arg-type]
                "SELECT s.fund_id, coalesce(r.benchmark, l.indice_ref, '') FROM fund_stats s "
                "LEFT JOIN fund_registry r ON r.fund_id = split_part(s.fund_id, '-', 1) "
                "LEFT JOIN fund_lamina l ON l.fund_id = split_part(s.fund_id, '-', 1)"
            )
        )
        out = fund_style.analyze(
            fund_style.StyleInputs(funds, indices, {str(k): str(v) for k, v in declared.items()})
        )
        for col in fund_style.OUTPUT_COLUMNS:
            if col not in out:
                out[col] = np.nan
        out["bench_diverge"] = out["bench_diverge"].astype(object).eq(True)
        self.con.register("incoming_style", out[fund_style.OUTPUT_COLUMNS])
        try:
            self._run("DELETE FROM fund_style")
            self._run("INSERT INTO fund_style SELECT * FROM incoming_style")
        finally:
            self.con.unregister("incoming_style")
        return len(out)

    def compute_fund_stats(self) -> int:
        """Retornos (12/36/60 meses), volatilidade, pior queda e % do CDI de cada fundo ativo."""
        self._run(FUND_STATS_SQL)
        return int(str(self._run("SELECT count(*) FROM fund_stats")[0][0]))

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
            (
                "FUNDOS",
                "CVM: cotas diárias dos fundos (sem exclusivos)",
                "cvm",
                "cota, PL",
                "SELECT min(date), max(date), count(*) FROM fund_daily",
            ),
            (
                "PROVENTOS",
                "B3: proventos, desdobramentos e grupamentos",
                "b3",
                "eventos",
                "SELECT min(date_prior), max(date_prior), count(*) FROM b3_events",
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
