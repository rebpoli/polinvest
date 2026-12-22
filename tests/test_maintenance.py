"""Limpeza da base: retenção da cota diária, arquivos baixados e cópia do arquivo."""

from __future__ import annotations

import os
import time
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from polinvest.data import maintenance as mt
from polinvest.data.store import DataStore


def _daily(fund: str, start: date, end: date) -> pd.DataFrame:
    days = pd.bdate_range(start, end)
    return pd.DataFrame({
        "fund_id": fund, "date": days.date, "quota": range(1, len(days) + 1),
        "pl": 1e6, "holders": 10, "inflow": 0.0, "outflow": 0.0,
    })  # fmt: skip


def test_compact_fund_daily_keeps_what_stats_use(tmp_path: Path) -> None:
    end = date(2026, 12, 18)
    with DataStore(tmp_path / "p.duckdb") as st:
        frame = pd.concat([
            _daily("111", date(2015, 1, 2), end),   # ativo, fora de uso
            _daily("222", date(2015, 1, 2), end),   # ativo, em carteira (quente)
            _daily("333", date(2015, 1, 2), date(2019, 6, 28)),  # encerrado
        ])  # fmt: skip
        st.ingest_funds_daily("X", frame)
        st.touch_assets(["FI:444"])
        hot = mt.hot_funds(st, {"FI:222"})
        assert hot == {"222", "444"}
        c = mt.compact_fund_daily(st, hot)
        assert c.rows_after < c.rows_before
        rows = st.con.execute(
            "SELECT fund_id, count(*), min(date), max(date) FROM fund_daily GROUP BY 1 ORDER BY 1"
        ).fetchall()
        by = {r[0]: r for r in rows}
        # quente: tudo
        assert by["222"][1] == len(pd.bdate_range(date(2015, 1, 2), end))
        # ativo fora de uso: diário nos ~5 anos recentes; antes, 1 por mês
        recent = st.con.execute(
            "SELECT count(*) FROM fund_daily WHERE fund_id = '111' AND date >= ?",
            [end - timedelta(days=mt.DAILY_KEEP_DAYS)],
        ).fetchone()
        assert recent is not None
        assert recent[0] == len(pd.bdate_range(end - timedelta(days=mt.DAILY_KEEP_DAYS), end))
        old_months = st.con.execute(
            "SELECT count(*), count(DISTINCT date_trunc('month', date)) FROM fund_daily "
            "WHERE fund_id = '111' AND date < '2020-01-01'"
        ).fetchone()
        assert old_months is not None and old_months[0] == old_months[1] == 60
        # encerrado: 1 cota por mês, última preservada
        assert by["333"][3] == date(2019, 6, 28)
        # patrimônio antigo vira nulo fora de uso; quente mantém
        pl = st.con.execute(
            "SELECT fund_id, count(pl) FROM fund_daily WHERE date < '2020-01-01' GROUP BY 1"
        ).fetchall()
        assert dict(pl)["111"] == 0 and dict(pl)["222"] > 0
        # a última cota de cada fundo não muda
        assert by["111"][3] == end


def test_prune_raw_only_old_files(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    (raw / "cvm" / "2026").mkdir(parents=True)
    old = raw / "cvm" / "2026" / "inf_diario_fi_2015.zip_abc"
    new = raw / "cvm" / "2026" / "cda_fi_202611.zip_def"
    old.write_bytes(b"x" * 100)
    new.write_bytes(b"y" * 10)
    week = time.time() - 8 * 86400
    os.utime(old, (week, week))
    out = mt.prune_raw(raw)
    assert (out.files, out.bytes, out.kept) == (1, 100, 1)
    assert not old.exists() and new.exists()
    assert mt.prune_raw(raw, keep_days=0).files == 1
    assert not raw.joinpath("cvm").exists()  # pastas vazias somem


def test_rewrite_file_keeps_everything(tmp_path: Path) -> None:
    db = tmp_path / "p.duckdb"
    with DataStore(db) as st:
        st.ingest_funds_daily("X", _daily("111", date(2024, 1, 1), date(2024, 12, 31)))
        st.con.execute("DELETE FROM fund_daily WHERE date < '2024-11-01'")
        st.con.execute("CHECKPOINT")
        n = st.fund_rows()
    before, after = mt.rewrite_file(db)
    assert after <= before
    with DataStore(db) as st:
        assert st.fund_rows() == n
    assert not db.with_suffix(".duckdb.bak").exists()


def test_app_lock_blocks_cleanup(tmp_path: Path) -> None:
    app = mt.AppLock(tmp_path)
    assert app.acquire()
    other = mt.AppLock(tmp_path)
    assert other.acquire()  # outro app aberto: compartilhado
    other.release()
    clean = mt.AppLock(tmp_path)
    assert not clean.acquire(exclusive=True)  # limpeza com o app aberto: recusa
    app.release()
    assert clean.acquire(exclusive=True)
    clean.release()


def test_thin_daily_at_ingest() -> None:
    today = date(2026, 12, 18)
    frame = pd.concat(
        [_daily("111", date(2015, 1, 2), today), _daily("222", date(2015, 1, 2), today)]
    )
    out = mt.thin_daily(frame, today, hot={"222"})
    old = out[
        pd.to_datetime(out["date"]) < pd.Timestamp(today - timedelta(days=mt.DAILY_KEEP_DAYS))
    ]
    per_month = (
        old[old["fund_id"] == "111"].groupby(pd.to_datetime(old["date"]).dt.to_period("M")).size()
    )
    assert (per_month == 1).all()  # fora de uso: 1 cota por mês antes de ~5 anos
    assert (old["fund_id"] == "222").sum() > 1000  # em carteira: inteiro
    stale = out[
        (out["fund_id"] == "111") & (pd.to_datetime(out["date"]) < pd.Timestamp("2020-01-01"))
    ]
    assert stale["pl"].isna().all()
    assert len(mt.thin_daily(frame.iloc[0:0], today)) == 0
