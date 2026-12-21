"""Fumaça da GUI: janela monta, navegação funciona, painel exibe cotações (sem rede)."""

from collections.abc import Sequence
from datetime import UTC, datetime

from pytestqt.qtbot import QtBot

from polinvest.gui.main_window import MainWindow
from polinvest.gui.pages import PAGES
from polinvest.quotes import Quote
from polinvest.quotes.model import unavailable
from polinvest.settings import Settings


def fake_fetcher(keys: Sequence[str], enable_yahoo: bool) -> list[Quote]:
    now = datetime.now(UTC)
    out = []
    for k in keys:
        if k == "IBOV" and not enable_yahoo:
            out.append(
                unavailable(k, "Ibovespa", "Yahoo (opcional)", "provedor opcional desativado")
            )
        else:
            out.append(Quote(k, k, "teste", 100.0, 1.0, 1.0, now, (99.0, 100.0)))
    return out


def make(qtbot: QtBot) -> MainWindow:
    w = MainWindow(Settings(), fetcher=fake_fetcher, auto_refresh=False, persist=False)
    qtbot.addWidget(w)
    return w


def test_navigation_has_all_pages(qtbot: QtBot) -> None:
    w = make(qtbot)
    assert w.nav.count() == len(PAGES) == w.stack.count()
    w.nav.setCurrentRow(3)
    assert w.stack.currentIndex() == 3


def test_market_panel_refresh_shows_values(qtbot: QtBot) -> None:
    w = make(qtbot)
    panel = w.market
    panel.refresh_btn.click()
    qtbot.waitUntil(lambda: panel.rows["USDBRL"].value.text() != "…", timeout=3000)
    assert panel.rows["USDBRL"].value.text() == "100,0000"
    assert panel.rows["USDBRL"].change.text() == "+1,00%"
    assert panel.rows["IBOV"].value.text() == "—"
    assert "desativado" in panel.rows["IBOV"].info.text()


def test_yahoo_toggle_updates_settings_and_refreshes(qtbot: QtBot) -> None:
    w = make(qtbot)
    w.market.yahoo_box.setChecked(True)
    assert w.settings.enable_yahoo
    qtbot.waitUntil(lambda: w.market.rows["IBOV"].value.text() == "100", timeout=3000)


def test_currency_and_real_toggles(qtbot: QtBot) -> None:
    w = make(qtbot)
    w.currency.setCurrentText("USD")
    w.real_action.setChecked(True)
    assert w.settings.currency == "USD"
    assert w.settings.real_terms
    w.nominal_action.setChecked(True)
    assert not w.settings.real_terms
