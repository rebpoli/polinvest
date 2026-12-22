"""Manutenção da base local: mantém o tamanho pequeno sem perder o que importa.

- **Arquivos baixados** (``raw/``): cópias dos arquivos originais (CVM, B3…), que só servem para
  reprocessar sem baixar de novo. Os que ficam ``RAW_KEEP_DAYS`` dias sem uso são apagados;
  todos podem ser baixados de novo da fonte.
- **Cota diária dos fundos**: as estatísticas usam os últimos ~5 anos de cotas diárias dos fundos
  ativos. Fora disso, fica uma cota por mês (suficiente para Simulador e Otimizador). Os fundos em
  uso (carteiras, universos e abertos nos últimos ``HOT_DAYS`` dias) guardam tudo. Patrimônio,
  cotistas e fluxos antigos (mais de ~13 meses) saem.
- **Reorganização**: as tabelas grandes são regravadas em ordem (fundo/ativo, data), o que
  comprime muito melhor, e o arquivo da base é copiado para um novo, sem espaço morto.

Nunca mexe nos regulamentos (``fund_regdoc``), notas, cadastro, lâminas e extratos.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import duckdb
import pandas as pd

from polinvest.data.store import DataStore

RAW_KEEP_DAYS = 7  # arquivo baixado sem uso por mais que isso é apagado (dá para baixar de novo)
HOT_DAYS = 7  # fundo aberto/usado nos últimos N dias guarda o histórico diário completo
DAILY_KEEP_DAYS = 1850  # cota diária dos fundos ativos: ~5 anos (o que as estatísticas usam)
DETAIL_KEEP_DAYS = 400  # patrimônio, cotistas e fluxos: ~13 meses
APP_LOCK_GLOB = "app-*.lock"


class AppLock:
    """Trava do app: cada app aberto segura o seu ``app-<pid>.lock``. A limpeza
    (``acquire(exclusive=True)``) só segue se nenhum desses arquivos estiver travado; os que
    sobraram de apps já fechados são apagados. Funciona em Linux e Windows."""

    def __init__(self, data_dir: Path) -> None:
        self.dir = data_dir
        self._fh: Any = None
        self._path: Path | None = None

    def acquire(self, *, exclusive: bool = False) -> bool:
        from polinvest.filelock import try_lock, unlock

        if not exclusive:
            self._path = self.dir / f"app-{os.getpid()}-{id(self)}.lock"
            self._fh = try_lock(self._path)
            return self._fh is not None
        for path in sorted(self.dir.glob(APP_LOCK_GLOB)):
            fh = try_lock(path)
            if fh is None:
                return False  # um app está aberto
            unlock(fh)
            with contextlib.suppress(OSError):
                path.unlink()  # sobra de um app que já fechou
        return True

    def release(self) -> None:
        from polinvest.filelock import unlock

        unlock(self._fh)
        self._fh = None
        if self._path is not None:
            with contextlib.suppress(OSError):
                self._path.unlink()
            self._path = None


# ------------------------------------------------------------------ uso (fundos "quentes")


def hot_funds(store: DataStore, user_funds: Iterable[str], now: datetime | None = None) -> set[str]:
    """Fundos que guardam o histórico diário completo: os das carteiras e universos do usuário e
    os usados nos últimos ``HOT_DAYS`` dias (ids sem o prefixo "FI:")."""
    since = (now or datetime.now()) - timedelta(days=HOT_DAYS)
    used = store._run(
        "SELECT key FROM asset_access WHERE last_used >= ? AND key LIKE 'FI:%'", [since]
    )
    out = {str(f).removeprefix("FI:") for f in user_funds}
    out |= {str(r[0]).removeprefix("FI:") for r in used}
    return out


def thin_daily(frame: pd.DataFrame, today: date, hot: Iterable[str] = ()) -> pd.DataFrame:
    """Retenção já na importação do informe diário (mesma regra de ``compact_fund_daily``):
    cotas com mais de ``DAILY_KEEP_DAYS`` dias ficam só a última de cada mês; patrimônio,
    cotistas e fluxos com mais de ``DETAIL_KEEP_DAYS`` dias viram nulos. Fundos ``hot`` (os das
    carteiras e universos) ficam inteiros."""
    if frame.empty:
        return frame
    frame = frame.reset_index(drop=True)
    hot_ids = {str(h) for h in hot}
    dates = pd.to_datetime(frame["date"])
    ids = frame["fund_id"].astype(str)
    is_hot = ids.isin(hot_ids) | ids.str.split("-").str[0].isin(hot_ids)
    old = (dates < pd.Timestamp(today - timedelta(days=DAILY_KEEP_DAYS))) & ~is_hot
    month = dates.dt.to_period("M")
    month_end = dates == dates.groupby([ids, month]).transform("max")
    out = frame[~old | month_end].copy()
    stale = pd.to_datetime(out["date"]) < pd.Timestamp(today - timedelta(days=DETAIL_KEEP_DAYS))
    stale &= ~is_hot.loc[out.index]
    for col in ("pl", "holders", "inflow", "outflow"):
        if col in out:
            out.loc[stale, col] = None
    return out


# ------------------------------------------------------------------ arquivos baixados


@dataclass
class RawPrune:
    files: int = 0
    bytes: int = 0
    kept: int = 0


def prune_raw(
    raw_dir: Path, *, keep_days: int = RAW_KEEP_DAYS, now: float | None = None
) -> RawPrune:
    """Apaga os arquivos de ``raw/`` sem uso (data de modificação) há mais de ``keep_days`` dias.
    Só mexe dentro de ``raw_dir``; não segue links."""
    out = RawPrune()
    if not raw_dir.is_dir():
        return out
    limit = (now if now is not None else time.time()) - keep_days * 86400
    root = raw_dir.resolve()
    for path in raw_dir.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        if root not in path.resolve().parents:
            continue
        st = path.stat()
        if st.st_mtime >= limit:
            out.kept += 1
            continue
        path.unlink()
        out.files += 1
        out.bytes += st.st_size
    for d in sorted((p for p in raw_dir.rglob("*") if p.is_dir()), reverse=True):
        with contextlib.suppress(OSError):
            d.rmdir()  # só pastas vazias
    return out


# ------------------------------------------------------------------ tabelas


@dataclass
class Compaction:
    rows_before: int = 0
    rows_after: int = 0
    hot: int = 0
    tables: list[str] = field(default_factory=list)


def compact_fund_daily(store: DataStore, hot: Iterable[str]) -> Compaction:
    """Aplica a retenção na cota diária dos fundos e regrava a tabela em ordem (fundo, data).

    Fica: tudo dos fundos ``hot``; para os demais, a cota diária dos últimos ``DAILY_KEEP_DAYS``
    dias dos fundos ativos e a última cota de cada mês antes disso (e dos inativos).
    Patrimônio/cotistas/fluxos com mais de ``DETAIL_KEEP_DAYS`` dias viram nulos (exceto ``hot``).
    """
    hot_ids = sorted({str(h) for h in hot})
    before = int(str(store._run("SELECT count(*) FROM fund_daily")[0][0]))
    if before == 0:
        return Compaction(tables=["fund_daily"])
    store._run("BEGIN TRANSACTION")
    try:
        store._run(
            f"""
            CREATE OR REPLACE TEMP TABLE fd_keep AS
            WITH last AS (SELECT max(date) AS d FROM fund_daily),
            per AS (
                SELECT fund_id, max(date) AS last_date FROM fund_daily GROUP BY fund_id
            ),
            hot AS (SELECT unnest(?::VARCHAR[]) AS fund_id),
            marked AS (
                SELECT f.*,
                    (f.fund_id IN (SELECT fund_id FROM hot)
                     OR split_part(f.fund_id, '-', 1) IN (SELECT fund_id FROM hot)) AS is_hot,
                    p.last_date >= (SELECT d FROM last) - INTERVAL 31 DAY AS active,
                    f.date = max(f.date) OVER (
                        PARTITION BY f.fund_id, date_trunc('month', f.date)) AS month_end
                FROM fund_daily f JOIN per p USING (fund_id)
            )
            SELECT fund_id, date, quota,
                CASE WHEN is_hot OR date >= (SELECT d FROM last) - INTERVAL {DETAIL_KEEP_DAYS} DAY
                     THEN pl END AS pl,
                CASE WHEN is_hot OR date >= (SELECT d FROM last) - INTERVAL {DETAIL_KEEP_DAYS} DAY
                     THEN holders END AS holders,
                CASE WHEN is_hot OR date >= (SELECT d FROM last) - INTERVAL {DETAIL_KEEP_DAYS} DAY
                     THEN inflow END AS inflow,
                CASE WHEN is_hot OR date >= (SELECT d FROM last) - INTERVAL {DETAIL_KEEP_DAYS} DAY
                     THEN outflow END AS outflow
            FROM marked
            WHERE is_hot OR month_end
               OR (active AND date >= (SELECT d FROM last) - INTERVAL {DAILY_KEEP_DAYS} DAY)
            """,
            [hot_ids],
        )
        store._run("DELETE FROM fund_daily")
        store._run("INSERT INTO fund_daily SELECT * FROM fd_keep ORDER BY fund_id, date")
        store._run("DROP TABLE fd_keep")
        store._run("COMMIT")
    except Exception:
        store._run("ROLLBACK")
        raise
    after = int(str(store._run("SELECT count(*) FROM fund_daily")[0][0]))
    return Compaction(before, after, len(hot_ids), ["fund_daily"])


SORTED_TABLES = {"b3_daily": "ticker, date", "cda_positions": "fund_id, date"}


def resort_tables(store: DataStore, tables: dict[str, str] = SORTED_TABLES) -> list[str]:
    """Regrava tabelas grandes em ordem (sem perder linhas): comprime bem melhor."""
    done = []
    for table, order in tables.items():
        store._run("BEGIN TRANSACTION")
        try:
            store._run(
                f"CREATE OR REPLACE TEMP TABLE t_sorted AS SELECT * FROM {table} ORDER BY {order}"
            )
            n0 = store._run(f"SELECT count(*) FROM {table}")[0][0]
            n1 = store._run("SELECT count(*) FROM t_sorted")[0][0]
            if n0 != n1:
                raise RuntimeError(f"{table}: contagem mudou ao reordenar ({n0} → {n1})")
            store._run(f"DELETE FROM {table}")
            store._run(f"INSERT INTO {table} SELECT * FROM t_sorted")
            store._run("DROP TABLE t_sorted")
            store._run("COMMIT")
        except Exception:
            store._run("ROLLBACK")
            raise
        done.append(table)
    return done


def rewrite_file(db_path: Path, say: Callable[[str], None] = lambda _m: None) -> tuple[int, int]:
    """Copia a base para um arquivo novo (sem o espaço morto) e troca os arquivos. A base não pode
    estar aberta por ninguém. A original fica como ``.bak`` até a cópia ser conferida."""
    tmp = db_path.with_suffix(".compact.duckdb")
    bak = db_path.with_suffix(".duckdb.bak")
    for p in (tmp, bak):
        if p.exists():
            p.unlink()
    size0 = db_path.stat().st_size
    con = duckdb.connect(str(db_path))
    try:
        con.execute("CHECKPOINT")
        con.execute(f"ATTACH '{tmp}' AS novo")
        say("Copiando a base para um arquivo novo…")
        con.execute("COPY FROM DATABASE " + _db_name(con) + " TO novo")
        con.execute("DETACH novo")
        # confere: mesmas tabelas e mesmas contagens
        tables = [r[0] for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main' "
            "AND table_type = 'BASE TABLE'").fetchall()]  # fmt: skip
        counts = {t: con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}  # type: ignore[index]
    finally:
        con.close()
    check = duckdb.connect(str(tmp), read_only=True)
    try:
        for t, n in counts.items():
            got = check.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0]  # type: ignore[index]
            if got != n:
                raise RuntimeError(f"cópia da base divergiu em {t}: {n} → {got}")
    finally:
        check.close()
    os.replace(db_path, bak)
    shutil.move(str(tmp), str(db_path))
    wal = db_path.with_suffix(".duckdb.wal")
    if wal.exists():
        wal.unlink()
    bak.unlink()
    return size0, db_path.stat().st_size


def _db_name(con: duckdb.DuckDBPyConnection) -> str:
    row = con.execute("SELECT current_database()").fetchone()
    return str(row[0]) if row else "main"
