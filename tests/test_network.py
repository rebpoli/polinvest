"""Testes contra as APIs reais. Rodam só com: pytest -m network"""

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from polinvest.data.catalog import SERIES
from polinvest.data.download import Downloader
from polinvest.data.sources import bcb
from polinvest.data.transforms import period_return
from polinvest.quotes import fetch_quotes


@pytest.mark.network
def test_open_providers_respond() -> None:
    quotes = {q.key: q for q in fetch_quotes(["USDBRL", "BTCUSD", "CDI", "SELIC"])}
    failed = {k: q.note for k, q in quotes.items() if not q.ok}
    assert not failed, failed


@pytest.mark.network
def test_yahoo_optional_provider() -> None:
    (q,) = fetch_quotes(["SPX"], enable_yahoo=True)
    assert q.ok, q.note


@pytest.mark.network
@pytest.mark.parametrize(
    ("series_id", "year", "official"),
    [("IPCA", 2023, 4.62), ("IPCA", 2024, 4.83), ("CDI", 2023, 13.04), ("CDI", 2024, 10.88)],
)
def test_golden_annual_values(series_id: str, year: int, official: float, tmp_path: Path) -> None:
    """Valores oficiais publicados (IBGE para IPCA; B3/Cetip para CDI)."""
    spec = SERIES[series_id]
    with Downloader(tmp_path / "raw") as dl:
        frames = [f for _, f in bcb.fetch(dl, spec, date(year, 1, 31), date(year, 12, 31))]
    df = pd.concat(frames).drop_duplicates("date")
    s = pd.Series(df["value"].to_numpy(), index=pd.DatetimeIndex(df["date"]))
    got = period_return(spec.kind, s, date(year, 1, 1), date(year, 12, 31))
    assert got == pytest.approx(official, abs=0.006)
