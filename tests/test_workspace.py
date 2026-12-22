"""Sessão Gráfico (itens com +, presets, limpar), Overview e eixo de pregões."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest
from pytestqt.qtbot import QtBot

from polinvest.gui import plotkit
from polinvest.market.items import Item
from polinvest.quotes import Quote


def _item(key: str, *, rate: bool = False, ohlc: bool = False) -> Item:
    idx = pd.bdate_range("2024-01-01", periods=300)  # só dias úteis
    close = pd.Series(
        np.linspace(100, 130, len(idx)) if not rate else np.full(len(idx), 10.0), index=idx
    )
    frame = (
        pd.DataFrame({"open": close, "high": close + 1, "low": close - 1, "close": close})
        if ohlc
        else None
    )
    return Item(key, f"Item {key}", close, frame, rate, "%" if rate else "BRL")


def _workspace(qtbot: QtBot, presets: list[dict[str, object]] | None = None):  # type: ignore[no-untyped-def]
    from polinvest.gui.workspace import ChartWorkspace

    ws = ChartWorkspace(
        None, presets=presets, loader=lambda k: _item(k, rate=k == "BR10Y", ohlc=k == "PETR4")
    )
    qtbot.addWidget(ws)
    return ws


def test_add_remove_clear_and_buttons(qtbot: QtBot) -> None:
    ws = _workspace(qtbot)
    ws.add_key("IBOV")
    qtbot.waitUntil(lambda: "IBOV" in ws.items, timeout=3000)
    assert ws.keys == ["IBOV"] and "IBOV" in ws.browser.active
    ws.browser._clicked("BR10Y")  # botão + na aba
    qtbot.waitUntil(lambda: "BR10Y" in ws.items, timeout=3000)
    assert ws.pi.getAxis("right").isVisible()  # taxa no eixo da direita
    assert "eixo da direita" in ws.note.text()
    ws.browser._clicked("BR10Y")  # agora é −: remove
    assert ws.keys == ["IBOV"]
    ws.clear()
    assert ws.keys == [] and not ws.browser.active and ws.empty_hint.isVisibleTo(ws)


def test_session_axis_has_no_weekends(qtbot: QtBot) -> None:
    ws = _workspace(qtbot)
    ws.add_key("PETR4")
    qtbot.waitUntil(lambda: "PETR4" in ws.items, timeout=3000)
    dates = ws.pi.getAxis("bottom").dates
    assert len(dates) > 0 and not any(d.weekday() >= 5 for d in dates)


def test_presets_save_load_delete(qtbot: QtBot) -> None:
    ws = _workspace(qtbot)
    saved: list[list[dict[str, object]]] = []
    ws.presets_changed.connect(saved.append)
    for k in ("IBOV", "CDI"):
        ws.add_key(k)
    ws.log_box.setChecked(True)
    ws.save_preset("Bolsa x CDI")
    assert saved[-1][0]["keys"] == ["IBOV", "CDI"] and saved[-1][0]["log"] is True
    ws.clear()
    ws.log_box.setChecked(False)
    ws.load_preset("Bolsa x CDI")
    assert ws.keys == ["IBOV", "CDI"] and ws.log_box.isChecked()
    ws.delete_preset("Bolsa x CDI")
    assert saved[-1] == [] and ws.preset_box.list.count() == 0
    # presets vêm das preferências na criação
    ws2 = _workspace(qtbot, presets=[{"name": "X", "keys": ["IBOV"]}])
    assert ws2.preset_box.list.count() == 1


def test_advanced_mode_hides_cm_series(qtbot: QtBot) -> None:
    ws = _workspace(qtbot)
    rows = {key: row for _h, row, key in ws.browser._rows}
    assert rows["BR10Y_CM"].isHidden() and not rows["BR10Y"].isHidden()
    ws.browser.set_advanced(True)
    assert not rows["BR10Y_CM"].isHidden()


def _fake_fetcher(keys: Sequence[str], enable_yahoo: bool) -> list[Quote]:
    now = datetime.now(UTC)
    return [Quote(k, k, "teste", 100.0, 1.0, 1.0, now, (99.0, 100.0)) for k in keys]


def test_main_window_plus_buttons_follow_chart_session(qtbot: QtBot, tmp_path) -> None:  # type: ignore[no-untyped-def]
    from polinvest.gui.main_window import MainWindow
    from polinvest.settings import Settings

    w = MainWindow(
        Settings(),
        fetcher=_fake_fetcher,
        auto_refresh=False,
        persist=False,
        db_path=tmp_path / "x.duckdb",
    )
    qtbot.addWidget(w)
    w.workspace._loader = lambda k: _item(k)
    row = w.market.rows["BOVA11"]
    assert row.plus.isVisibleTo(w.market)  # sessão Gráfico: + visível
    row.plus.click()
    assert "BOVA11" in w.workspace.keys
    w.set_session("status")
    assert not row.plus.isVisibleTo(w.market)
    w.add_to_chart("IBOV")  # de qualquer sessão: vai para o Gráfico
    assert w.session == "chart" and "IBOV" in w.workspace.keys
    w.set_advanced(True)
    assert w.data_page.advanced and w.settings.advanced


def test_session_ticks_levels() -> None:
    d = pd.bdate_range("2020-01-01", "2024-12-31")
    kind, pos = plotkit.session_ticks(d, 0, len(d) - 1, 8)
    assert kind == "Y" and all(d[p].month == 1 for p in pos)
    kind, pos = plotkit.session_ticks(d, 0, 60, 8)
    assert kind in ("M", "W")
    assert plotkit.positions(pd.DatetimeIndex([d[3], pd.Timestamp("2020-01-04")]), d)[0] == 3
    assert np.isnan(
        plotkit.positions(pd.DatetimeIndex([pd.Timestamp("2020-01-04")]), d)[0]
    )  # sábado


def test_period_returns_and_squarify() -> None:
    from PySide6.QtCore import QRectF

    from polinvest.gui.overview import squarify
    from polinvest.market.overview import period_returns

    idx = pd.bdate_range("2020-01-01", "2025-06-30")
    s = pd.Series(100 * 1.10 ** ((idx - idx[0]).days / 365), index=idx)  # 10% a.a.
    r = period_returns(s)
    assert r["5 anos a.a."] == pytest.approx(0.10, abs=0.002)
    assert r["12 meses"] == pytest.approx(0.10, abs=0.003)
    assert r["Dia"] is not None and r["Dia"] > 0
    rects = squarify([6, 6, 4, 3, 2, 2, 1], QRectF(0, 0, 600, 400))
    assert sum(q.width() * q.height() for q in rects) == pytest.approx(600 * 400, rel=1e-6)
    assert rects[0].width() * rects[0].height() == pytest.approx(600 * 400 * 6 / 24, rel=1e-6)


def test_overview_page_renders(qtbot: QtBot) -> None:
    from polinvest.gui.overview import OverviewPage
    from polinvest.market.overview import MapCell, OverviewData, Row, period_returns

    idx = pd.bdate_range("2024-01-01", periods=400)
    s = pd.Series(np.linspace(100, 120, len(idx)), index=idx)
    row = Row("IBOV", "Ibovespa", 120.0, idx[-1], period_returns(s), s.tail(60), True)
    data = OverviewData([row], [row], [MapCell("PETR4", "PETROBRAS", 1e9, {"Dia": 0.01})])
    page = OverviewPage(builder=lambda: data)
    qtbot.addWidget(page)
    opened: list[str] = []
    page.open_in_chart.connect(opened.append)
    page.refresh()
    qtbot.waitUntil(lambda: page.data is not None, timeout=3000)
    assert page.table.rowCount() == 1 and page.tiles.count() == 1
    assert "ao vivo" in page.status.text()
    page.map.resize(400, 300)
    page.map.repaint()
    page.map.clicked.emit("PETR4")
    assert opened == ["PETR4"]


def test_color_cycle_shortcut_and_curve_config(qtbot: QtBot) -> None:
    from PySide6.QtCore import Qt

    from polinvest.gui.workspace import PALETTE

    ws = _workspace(qtbot)
    ws.show()
    ws.add_key("IBOV")
    ws.add_key("CDI")
    qtbot.waitUntil(lambda: "CDI" in ws.items, timeout=3000)
    assert ws.colors["IBOV"] != ws.colors["CDI"]  # cores distintas no mesmo gráfico
    ws._focus("IBOV")
    first = ws.colors["IBOV"]
    qtbot.keyClick(ws, Qt.Key.Key_C)
    assert ws.colors["IBOV"] == PALETTE[(PALETTE.index(first) + 1) % len(PALETTE)]
    qtbot.keyClick(ws, Qt.Key.Key_C, Qt.KeyboardModifier.ShiftModifier)
    assert ws.colors["IBOV"] == first
    # digitar "c" na busca não troca cor
    ws.browser.search.setFocus()
    qtbot.keyClicks(ws.browser.search, "c")
    assert ws.colors["IBOV"] == first and ws.browser.search.text() == "c"
    ws.set_curve("IBOV", "#123456", 3.0, "dot")
    preset = ws.current_preset("p")
    assert preset.colors["IBOV"] == "#123456" and preset.styles["IBOV"]["style"] == "dot"
    # o mesmo ticker em outro gráfico tem a cor própria
    ws2 = _workspace(qtbot)
    ws2.add_key("IBOV")
    assert ws2.colors["IBOV"] == PALETTE[0]


def test_browser_shows_curve_color_only_for_items_on_chart(qtbot: QtBot) -> None:
    from polinvest.gui.workspace import AssetBrowser

    b = AssetBrowser()
    qtbot.addWidget(b)
    rows = {key: row for _h, row, key in b._rows}
    some = next(iter(rows))
    other = next(k for k in rows if k != some)
    b.set_active({some}, {some: "#ff0000"})
    assert not rows[some].icon(2).isNull()
    assert rows[other].icon(2).isNull() and rows[other].icon(0).isNull()
    b.set_active(set(), {})
    assert rows[some].icon(2).isNull()


def test_candle_interval_selector(qtbot: QtBot) -> None:
    ws = _workspace(qtbot)
    ws.add_key("PETR4")
    qtbot.waitUntil(lambda: "PETR4" in ws.items, timeout=3000)
    ws.periods.select("1A")
    ws.interval.setCurrentText("Diário")
    daily = len(ws.pi.getAxis("bottom").dates)
    ws.interval.setCurrentText("Semanal")
    weekly = ws.pi.getAxis("bottom").dates
    assert ws.bar_interval() == "W" and len(weekly) < daily / 4
    assert all(d.weekday() == 4 for d in weekly)  # semana fecha na sexta
    ws.interval.setCurrentText("Auto")
    assert ws.bar_interval() == "D"  # 1 ano: diário
    assert ws.current_preset("x").interval == "Auto"


def test_candles_also_in_log_scale(qtbot: QtBot) -> None:
    from polinvest.gui.chart import CandlestickItem

    ws = _workspace(qtbot)
    ws.add_key("PETR4")
    qtbot.waitUntil(lambda: "PETR4" in ws.items, timeout=3000)
    ws.base.set_mode(plotkit_none())
    ws.log_box.setChecked(True)
    candles = [i for i in ws.pi.items if isinstance(i, CandlestickItem)]
    assert candles, "com escala log os candles continuam"
    top = candles[0].boundingRect().bottom()  # em log10: preços 100–131 viram ~2,0–2,12
    assert 1.9 < top < 2.3


def plotkit_none() -> str:
    from polinvest.gui import plotkit

    return plotkit.BASE_NONE


def test_monthly_contributions_toggle(qtbot: QtBot) -> None:
    from polinvest.gui.workspace import Preset

    ws = _workspace(qtbot)
    for k in ("IBOV", "PETR4", "BR10Y"):
        ws.add_key(k)
    qtbot.waitUntil(lambda: all(k in ws.items for k in ("IBOV", "PETR4", "BR10Y")), timeout=3000)
    ws.periods.select("Máx")
    assert not ws.dca_amount.isEnabled()
    ws.dca_box.setChecked(True)
    assert ws.dca_amount.isEnabled() and not ws.base.isEnabled()
    labels = set(ws.cross.series)
    assert labels == {"Item IBOV", "Item PETR4", "Total aportado"}  # a taxa fica de fora
    assert "fora dos aportes" in ws.note.text() and "Item BR10Y" in ws.note.text()
    assert "TIR" in ws.note.text() and "Aportes mensais de 1.000" in ws.note.text()
    balance, _c = ws.cross.series["Item IBOV"]
    invested, _c = ws.cross.series["Total aportado"]
    assert balance.iloc[-1] > invested.iloc[-1] > 0  # preço subindo: saldo acima do aportado
    assert not ws.pi.getAxis("right").isVisible()
    ws.dca_amount.setValue(2000.0)
    assert ws.cross.series["Total aportado"][0].iloc[-1] == pytest.approx(2 * invested.iloc[-1])
    # preset guarda e restaura
    p = ws.current_preset("dca")
    assert p.contributions is True and p.contribution_amount == 2000.0
    ws.dca_box.setChecked(False)
    assert "Total aportado" not in ws.cross.series and ws.base.isEnabled()
    ws.apply_preset(p)
    assert ws.dca_box.isChecked() and ws.dca_amount.value() == 2000.0
    # presets antigos (sem os campos) continuam valendo, com aportes desligados
    old = Preset.from_dict({"name": "velho", "keys": ["IBOV"]})
    assert old.contributions is False and old.contribution_amount == 1000.0


def test_waits_for_series_still_loading_and_retries(qtbot: QtBot) -> None:
    """Base ainda carregando (1ª execução): não é falha; aparece sozinho depois da carga."""
    from polinvest.gui.workspace import WAITING, ChartWorkspace
    from polinvest.market.history import MissingSeries

    ready: set[str] = set()

    def loader(k: str):  # type: ignore[no-untyped-def]
        if k not in ready:
            raise MissingSeries(f"série {k} ainda não está na base local")
        return _item(k)

    ws = ChartWorkspace(None, loader=loader)
    qtbot.addWidget(ws)
    ws.add_key("IBOV")
    qtbot.waitUntil(lambda: ws.errors.get("IBOV") == WAITING, timeout=3000)
    assert "aguardando" in ws.note.text()
    ready.add("IBOV")
    ws.reload_after_update()
    qtbot.waitUntil(lambda: "IBOV" in ws.items, timeout=3000)
    assert "IBOV" not in ws.errors


def test_moving_averages_follow_focused_item(qtbot: QtBot) -> None:
    ws = _workspace(qtbot)
    ws.add_key("IBOV")
    ws.add_key("BOVA11")
    qtbot.waitUntil(lambda: {"IBOV", "BOVA11"} <= set(ws.items), timeout=3000)
    ws.ma_edit.setText("5, 20")
    assert not ws.ma_edit.isEnabled()
    ws.ma_box.setChecked(True)
    assert ws.ma_edit.isEnabled() and ws.ma_periods() == [5, 20]
    names = [i.name() for i in ws.pi.listDataItems()]
    assert "MMS 5 · Item BOVA11" in names and "MMS 20 · Item BOVA11" in names
    ws._focus("IBOV")
    ws.ma_type.setCurrentText("MME")
    names = [i.name() for i in ws.pi.listDataItems()]
    assert "MME 5 · Item IBOV" in names and not any(
        "BOVA11" in (n or "") and "MM" in (n or "") for n in names
    )
    assert "médias (MME 5, 20)" in ws.note.text()
    p = ws.current_preset("x")
    assert p.moving_averages and p.ma_periods == "5, 20" and p.ma_type == "MME"


def test_on_demand_fetch_ids() -> None:
    from polinvest.market.ondemand import fetch_ids, waiting_reason

    assert fetch_ids("CDI", "CDI") == ["CDI"]
    assert fetch_ids("BOVA11", "BOVA11") == ["IBOV"]  # ETF: mostra o índice até as cotações
    assert fetch_ids("PETR4", "PETR4") == []  # só com o COTAHIST (mercado inteiro)
    assert fetch_ids("IPCA_6", "IPCA_6") == ["IPCA", "IPCA_6"]
    assert "CVM" in waiting_reason("FI:123") and "B3" in waiting_reason("PETR4")
