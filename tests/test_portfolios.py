"""Sessão Carteiras: biblioteca em JSON, mosaico e editor."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

from polinvest.gui.portfolios_page import AssetMosaic, PortfoliosPage
from polinvest.market.catalog import CatalogItem
from polinvest.market.portfolios import Holding, PortfolioLibrary, SavedPortfolio
from polinvest.market.universe import Asset


def _items() -> list[CatalogItem]:
    return [
        CatalogItem(Asset("CDI", "Caixa (CDI)", "Caixa", "BRL"), "Índices", 1.0, 0.11),
        CatalogItem(Asset("IMAB", "IPCA+ (IMA-B)", "Renda fixa", "BRL"), "Índices", 1.0, 0.05),
        CatalogItem(Asset("BOVA11", "Ibovespa (BOVA11)", "Ações Brasil", "BRL"), "ETFs", 9e8, 0.1),
        CatalogItem(Asset("PETR4", "PETR4 — Petrobras", "Ações Brasil", "BRL"), "Ações", 2e9, 0.3),
        CatalogItem(Asset("HGLG11", "HGLG11 — Fii", "Imobiliário", "BRL"), "FIIs", 1e7, -0.02),
    ]


def test_library_roundtrip_and_atomic_save(tmp_path: Path) -> None:
    path = tmp_path / "carteiras.json"
    lib = PortfolioLibrary(path)
    p = SavedPortfolio(
        "Minha", [Holding("CDI", 0.6, "Caixa (CDI)", "Caixa"), Holding("BOVA11", 0.4)]
    )
    lib.put(p)
    again = PortfolioLibrary(path)
    assert [x.name for x in again.items] == ["Minha"]
    assert again.items[0].weights() == {"CDI": 0.6, "BOVA11": 0.4}
    assert again.items[0].by_group() == {"Caixa": 0.6, "Outros": 0.4}
    assert again.unique_name("Minha") == "Minha (2)"
    assert not list(tmp_path.glob(".carteiras-*"))  # sem temporário esquecido
    again.remove(p.id)
    assert PortfolioLibrary(path).items == []


def test_unreadable_file_is_never_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "carteiras.json"
    path.write_text("{ isto não é json", encoding="utf-8")
    lib = PortfolioLibrary(path)
    assert lib.items == [] and "não foi possível ler" in lib.error
    with pytest.raises(OSError):
        lib.put(SavedPortfolio("x"))
    assert path.read_text(encoding="utf-8") == "{ isto não é json"


def test_mosaic_filters_and_hit_test(qtbot: QtBot) -> None:
    m = AssetMosaic()
    qtbot.addWidget(m)
    m.resize(600, 400)
    m.set_items(_items())
    assert len(m.visible_items()) == 5
    m.set_filter({"Ações", "FIIs"}, "")
    assert {i.key for i in m.visible_items()} == {"PETR4", "HGLG11"}
    m.set_filter({"Índices", "ETFs", "Ações", "FIIs"}, "petro")
    assert [i.key for i in m.visible_items()] == ["PETR4"]
    _it, rect = m._cells[0]
    assert m.item_at(rect.center().x(), rect.center().y()).key == "PETR4"  # type: ignore[union-attr]


def _page(qtbot: QtBot, tmp_path: Path) -> PortfoliosPage:
    page = PortfoliosPage(
        tmp_path / "base.duckdb",
        library=PortfolioLibrary(tmp_path / "carteiras.json"),
        catalog=lambda _y: _items(),
    )
    qtbot.addWidget(page)
    page.resize(1500, 800)
    page.show()
    qtbot.waitUntil(lambda: bool(page.mosaic.items), timeout=5000)
    return page


def test_default_universe_and_universe_editing(qtbot: QtBot, tmp_path: Path) -> None:
    page = _page(qtbot, tmp_path)
    lib = page.library
    assert [u.name for u in lib.universes] == ["Universo padrão"]  # criado na 1ª vez
    u = page.new_universe("Renda fixa e bolsa")
    assert page.universe is u and page.current is None  # editando o universo
    cat = {i.key: i for i in _items()}
    page.toggle_item(cat["CDI"])  # sem carteira aberta: clique põe/tira do universo
    page.toggle_item(cat["BOVA11"])
    page.toggle_item(cat["PETR4"])
    page.toggle_item(cat["PETR4"])
    assert u.asset_keys() == ["CDI", "BOVA11"]
    assert page.mosaic.selected == {"CDI", "BOVA11"}
    again = PortfolioLibrary(tmp_path / "carteiras.json")
    assert again.universe(u.id) is not None and again.universe(u.id).asset_keys() == [  # type: ignore[union-attr]
        "CDI",
        "BOVA11",
    ]


def test_portfolio_from_universe_autosaves(qtbot: QtBot, tmp_path: Path) -> None:
    page = _page(qtbot, tmp_path)
    u = page.new_universe("U")
    cat = {i.key: i for i in _items()}
    for k in ("CDI", "BOVA11", "IMAB"):
        page.toggle_item(cat[k])
    p = page.new_portfolio("Meio a meio")
    assert p.universe_id == u.id and page.current is p
    # "Só o universo": o mosaico mostra só os ativos do universo
    assert {i.key for i in page.mosaic.visible_items()} == {"CDI", "BOVA11", "IMAB"}
    page.toggle_item(cat["CDI"])
    page.toggle_item(cat["BOVA11"])
    assert page.picker.weights() == pytest.approx({"CDI": 0.5, "BOVA11": 0.5})
    page.save_now()
    data = json.loads((tmp_path / "carteiras.json").read_text(encoding="utf-8"))
    saved = next(c for c in data["carteiras"] if c["name"] == "Meio a meio")
    assert saved["universe_id"] == u.id
    assert {h["key"]: h["weight"] for h in saved["holdings"]} == pytest.approx(
        {"CDI": 0.5, "BOVA11": 0.5}
    )
    # ativo de fora do universo (filtro desligado) entra na carteira e no universo
    page.only_universe.setChecked(False)
    page.toggle_item(cat["PETR4"])
    assert "PETR4" in u.asset_keys()
    page.toggle_item(cat["CDI"])  # clicar de novo tira
    assert "CDI" not in page.picker.weights()


def test_manual_weights_stop_auto_equal(qtbot: QtBot, tmp_path: Path) -> None:
    page = _page(qtbot, tmp_path)
    page.new_portfolio()
    cat = {i.key: i for i in _items()}
    page.only_universe.setChecked(False)
    page.toggle_item(cat["CDI"])
    page.toggle_item(cat["IMAB"])
    page.picker._rows[0].spin.setValue(70.0)  # o usuário mexe num peso
    page.picker._rows[1].spin.setValue(30.0)
    page.toggle_item(cat["PETR4"])  # entra com 0%, sem desfazer os pesos dele
    assert page.picker.weights() == pytest.approx({"CDI": 0.7, "IMAB": 0.3, "PETR4": 0.0})


def test_delete_universe_keeps_portfolios_as_orphans(qtbot: QtBot, tmp_path: Path) -> None:
    page = _page(qtbot, tmp_path)
    u = page.new_universe("Some")
    p = page.new_portfolio("Fica")
    page.select_universe(u.id)
    page.delete_universe(confirm=False)
    assert page.library.universe(u.id) is None
    assert page.library.get(p.id) is not None
    assert p in page.library.portfolios_of("")


def test_list_duplicate_delete_and_simulate(qtbot: QtBot, tmp_path: Path) -> None:
    page = _page(qtbot, tmp_path)
    p = page.save_from({"CDI": 0.3, "BOVA11": 0.7}, "Otimizada #1")
    assert page.list.count() == 1 and page.current is p
    approved = page.add_approved({"CDI": 1.0}, "Aprovada", "nota", page.universe.id)  # type: ignore[union-attr]
    assert approved.universe_id == p.universe_id and page.list.count() == 2
    page.library.remove(approved.id)
    page.select(p.id)
    page.duplicate()
    assert page.list.count() == 2
    assert page.current is not None and page.current.name == "Otimizada #1 (cópia)"
    page.select(p.id)
    with qtbot.waitSignal(page.simulate) as sig:
        page.sim_btn.click()
    assert sig.args[1] == "Otimizada #1"
    assert sig.args[0] == pytest.approx({"CDI": 0.3, "BOVA11": 0.7})
    page.delete_current(confirm=False)
    assert page.list.count() == 1
    assert [x.name for x in PortfolioLibrary(tmp_path / "carteiras.json").items] == [
        "Otimizada #1 (cópia)"
    ]
