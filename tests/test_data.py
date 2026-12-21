"""Camada de dados: parser do BCB, downloader, armazenamento, validação e transformações."""

import itertools
import json
from datetime import date
from pathlib import Path

import httpx
import pandas as pd
import pytest

from polinvest.data import transforms
from polinvest.data.catalog import SERIES, Kind
from polinvest.data.download import Downloader, InvalidContent, NotFound, expect_json
from polinvest.data.sources import bcb
from polinvest.data.store import DataStore
from polinvest.data.update import update_all
from polinvest.data.validate import validate

FIX = Path(__file__).parent / "fixtures"


# --- BCB --------------------------------------------------------------------------------------
def test_bcb_parse_drops_future_dates() -> None:
    payload = json.loads((FIX / "bcb_432.json").read_text())
    df = bcb.parse(payload, today=date(2026, 12, 21))
    assert df["date"].max() == date(2026, 12, 21)
    assert (df["value"] == 13.75).all()


def test_bcb_parse_error_payload() -> None:
    with pytest.raises(ValueError):
        bcb.parse({"erro": {"statusCode": 404}}, date(2026, 1, 1))


def test_bcb_windows_cover_range_without_overlap() -> None:
    ws = list(bcb.windows(date(1986, 3, 6), date(2026, 12, 21)))
    assert ws[0][0] == date(1986, 3, 6) and ws[-1][1] == date(2026, 12, 21)
    for (_, end), (start, _) in itertools.pairwise(ws):
        assert (start - end).days == 1
    assert all((b - a).days < 3650 for a, b in ws)  # limite de 10 anos da API


# --- downloader -------------------------------------------------------------------------------
def make_dl(tmp_path: Path, handler: object) -> Downloader:
    transport = httpx.MockTransport(handler)  # type: ignore[arg-type]
    return Downloader(tmp_path / "raw", transport=transport, backoff=0, min_interval=0)


def test_downloader_retries_html_block_then_archives(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, text="<html>Requisição inválida!</html>")
        return httpx.Response(200, json=[{"data": "01/01/2024", "valor": "1.0"}])

    with make_dl(tmp_path, handler) as dl:
        raw = dl.get("bcb", "https://x/serie", name="t.json", check=expect_json)
    assert calls["n"] == 2
    assert raw.path.exists() and raw.path.read_bytes() == raw.content
    assert len(raw.sha256) == 64


def test_downloader_gives_up_after_retries(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>bloqueado</html>")

    with make_dl(tmp_path, handler) as dl, pytest.raises(InvalidContent):
        dl.get("bcb", "https://x/serie", check=expect_json)


def test_downloader_404_is_not_retried(tmp_path: Path) -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(404)

    with make_dl(tmp_path, handler) as dl, pytest.raises(NotFound):
        dl.get("bcb", "https://x/serie")
    assert calls["n"] == 1


# --- armazenamento ----------------------------------------------------------------------------
def test_store_upsert_is_idempotent(tmp_path: Path) -> None:
    with DataStore(tmp_path / "db.duckdb") as store:
        store.register_series(SERIES["CDI"])
        df = pd.DataFrame({"date": [date(2024, 1, 2), date(2024, 1, 3)], "value": [0.04, 0.05]})
        assert store.upsert_observations("CDI", df, None) == 2
        assert store.upsert_observations("CDI", df, None) == 0
        revised = pd.DataFrame({"date": [date(2024, 1, 3)], "value": [0.06]})
        store.upsert_observations("CDI", revised, None)
        s = store.get_series("CDI")
        assert list(s) == [0.04, 0.06]
        assert store.last_date("CDI") == date(2024, 1, 3)
        (st,) = store.status()
        assert st.n_obs == 2 and st.first_date == date(2024, 1, 2)


def test_update_all_with_fake_bcb(tmp_path: Path) -> None:
    """Fluxo completo offline: 404 em janelas antigas vira 'sem dados', não erro."""

    def handler(request: httpx.Request) -> httpx.Response:
        start = request.url.params["dataInicial"]
        if not start.endswith(("2024", "2025", "2026")) and int(start[-4:]) < 2020:
            return httpx.Response(404, json={"erro": "sem dados"})
        return httpx.Response(
            200,
            json=[{"data": "02/01/2024", "valor": "0.05"}, {"data": "03/01/2024", "valor": "0.05"}],
        )

    with DataStore(tmp_path / "db.duckdb") as store, make_dl(tmp_path, handler) as dl:
        (res,) = update_all(store, ["CDI"], downloader=dl)
        assert res.failure == "" and res.total_rows == 2
        (again,) = update_all(store, ["CDI"], downloader=dl)
        assert again.new_rows == 0  # incremental: nada novo


# --- validação --------------------------------------------------------------------------------
def series(values: list[float], start: str = "2024-01-01", freq: str = "B") -> pd.Series:
    return pd.Series(values, index=pd.date_range(start, periods=len(values), freq=freq))


def test_validate_detects_redenomination_jump() -> None:
    s = series([2750.0, 2760.0, 1.0, 1.01])
    issues = validate(SERIES["PTAX_USD"], s, date(2030, 1, 1))
    assert any(rule == "salto_de_nivel" for _, rule, _, _ in issues)


def test_validate_bounds_and_gaps() -> None:
    s = pd.Series(
        [0.04, 9.0, 0.04],
        index=pd.to_datetime(["2024-01-02", "2024-01-03", "2024-03-01"]),
    )
    rules = {rule for _, rule, _, _ in validate(SERIES["CDI"], s, date(2030, 1, 1))}
    assert {"limite_superior", "lacuna"} <= rules


def test_validate_clean_series_has_no_issues() -> None:
    assert validate(SERIES["CDI"], series([0.04] * 20), date(2030, 1, 1)) == []


# --- transformações ---------------------------------------------------------------------------
def test_accumulate() -> None:
    idx = transforms.accumulate(series([1.0, 1.0]), base=100)
    assert list(idx) == pytest.approx([101.0, 102.01])


def test_period_return_daily_and_monthly() -> None:
    daily = series([0.05] * 10)
    expected = (1.0005**10 - 1) * 100
    assert transforms.period_return(
        Kind.RATE_DAILY_PCT, daily, date(2024, 1, 1), date(2024, 12, 31)
    ) == pytest.approx(expected)
    monthly = series([1.0, 2.0, 3.0], freq="MS")
    r = transforms.period_return(
        Kind.RATE_MONTHLY_PCT, monthly, date(2024, 2, 1), date(2024, 3, 31)
    )
    assert r == pytest.approx((1.02 * 1.03 - 1) * 100)


def test_period_return_price() -> None:
    s = series([4.0, 5.0, 6.0])
    r = transforms.period_return(Kind.PRICE, s, date(2024, 1, 2), date(2024, 1, 3))
    assert r == pytest.approx(50.0)


def test_epoch_seconds_independent_of_resolution() -> None:
    for unit in ("s", "ms", "ns"):
        idx = pd.DatetimeIndex(["1994-07-04"]).as_unit(unit)
        assert transforms.epoch_seconds(idx)[0] == 773280000.0


def test_ipca_plus_6_derived_series(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from datetime import date as _date

    from polinvest.data import update as upd
    from polinvest.data.catalog import SERIES as _S
    from polinvest.data.derived import ipca_plus_monthly
    from polinvest.data.store import DataStore as _DS

    rate = ipca_plus_monthly(pd.Series([0.0] * 12), 6.0)
    assert ((1 + rate / 100).prod() - 1) * 100 == pytest.approx(6.0)

    with _DS(tmp_path / "x.duckdb") as store:
        store.register_series(_S["IPCA"])
        months = pd.date_range("2023-01-01", periods=12, freq="MS")
        store.upsert_observations("IPCA", pd.DataFrame({"date": months.date, "value": 0.4}), None)
        res = upd.update_series(store, None, _S["IPCA_6"], _date(2024, 1, 1))  # type: ignore[arg-type]
        assert res.total_rows == 12 and res.errors == 0
        year = transforms.period_return(
            _S["IPCA_6"].kind, store.get_series("IPCA_6"), _date(2023, 1, 1), _date(2023, 12, 31)
        )
        assert year == pytest.approx((1.004**12 * 1.06 - 1) * 100, abs=1e-6)


def test_busy_database_raises_friendly_error(tmp_path) -> None:  # type: ignore[no-untyped-def]
    import subprocess
    import sys
    import time as _t

    from polinvest.data.store import DataStore as _DS
    from polinvest.data.store import DataStoreBusy

    db = tmp_path / "busy.duckdb"
    holder = subprocess.Popen(
        [sys.executable, "-c", f"import duckdb,time; c=duckdb.connect({str(db)!r}); print('ok', flush=True); time.sleep(30)"],
        stdout=subprocess.PIPE, text=True,
    )  # fmt: skip
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "ok"
        t0 = _t.monotonic()
        with pytest.raises(DataStoreBusy, match="em uso"):
            _DS(db, wait_seconds=1.0)
        assert _t.monotonic() - t0 < 5
    finally:
        holder.kill()
