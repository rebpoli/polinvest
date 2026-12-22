"""Critério único de "desatualizado" (ao abrir, de hora em hora e na primeira execução)."""

from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from polinvest.data import freshness
from polinvest.data.catalog import SERIES
from polinvest.data.store import DataStore


def _b3(store: DataStore, first: str, last: str) -> None:
    days = pd.bdate_range(first, last, freq="180D")
    frame = pd.DataFrame(
        {"date": days.date, "ticker": "BOVA11", "open": 1.0, "high": 1.0, "low": 1.0,
         "close": 1.0, "volume": 1.0}
    )  # fmt: skip
    store.con.register("f", frame)
    cols = [r[0] for r in store.con.execute("DESCRIBE b3_daily").fetchall()]
    sel = ", ".join(c if c in frame.columns else "NULL" for c in cols)
    store.con.execute(f"INSERT INTO b3_daily SELECT {sel} FROM f")


def test_empty_base_plans_everything_light_first(tmp_path: Path) -> None:
    with DataStore(tmp_path / "t.duckdb") as store:
        plan = freshness.plan(store)
    assert plan.empty
    assert plan.groups[0][0] == freshness.LIGHT_TITLE
    assert plan.groups[1][1] == ["COTAHIST", "PROVENTOS"] and plan.groups[2][1] == ["FUNDOS"]
    assert {"COTAHIST", "FUNDOS", "CDI"} <= plan.incomplete


def test_checked_recently_is_fresh_and_ttl_expires(tmp_path: Path) -> None:
    with DataStore(tmp_path / "t.duckdb") as store:
        store.register_series(SERIES["CDI"])
        idx = pd.bdate_range("2020-01-01", periods=10)
        store.upsert_observations("CDI", pd.DataFrame({"date": idx, "value": 0.03}), None)
        store.record_check("CDI", True)
        assert "CDI" not in freshness.plan(store).ids
        later = datetime.now() + freshness.DAILY_TTL + timedelta(minutes=1)
        assert "CDI" in freshness.plan(store, later).ids
        store.record_check("CDI", False)  # falhou: tenta de novo já
        assert "CDI" in freshness.plan(store).ids


def test_interrupted_b3_load_is_incomplete(tmp_path: Path) -> None:
    """COTAHIST baixa do ano atual para trás: sem os anos antigos, a carga não terminou."""
    with DataStore(tmp_path / "t.duckdb") as store:
        _b3(store, f"{date.today().year - 2}-01-02", str(date.today()))
        store.record_check("COTAHIST", True)
        plan = freshness.plan(store)
        assert "COTAHIST" in plan.incomplete and "COTAHIST" in plan.ids
        _b3(store, "1994-01-03", "1994-06-30")
        plan = freshness.plan(store)
        assert "COTAHIST" not in plan.incomplete and "COTAHIST" not in plan.ids


def test_yahoo_is_on_by_default_in_the_app() -> None:
    """Decisão D-10 revista (12/2026): Yahoo ligado por padrão; os testes o desligam."""
    from dataclasses import fields

    from polinvest.settings import Settings

    assert next(f for f in fields(Settings) if f.name == "enable_yahoo").default is True
