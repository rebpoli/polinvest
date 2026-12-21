"""Testes contra as APIs reais. Rodam só com: pytest -m network"""

import pytest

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
