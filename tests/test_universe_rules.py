"""Universos predefinidos (definidos por regra): nomes PREV/XP, resolução na base, compatibilidade
do carteiras.json, só leitura + duplicar, e o pré-filtro do otimizador."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from pytestqt.qtbot import QtBot

from polinvest.data.catalog import SERIES
from polinvest.data.store import DataStore
from polinvest.market import optimizer as opt
from polinvest.market import universe as U
from polinvest.market import universe_rules as ur
from polinvest.market.portfolios import Holding, PortfolioLibrary, SavedPortfolio, Universe


@pytest.fixture(autouse=True)
def _fresh_cache() -> Iterator[None]:
    U.clear_cache()
    ur._CACHE.clear()
    yield
    U.clear_cache()
    ur._CACHE.clear()


# ------------------------------------------------------------------ regra PREV + XP


@pytest.mark.parametrize(
    ("name", "ok"),
    [
        ("TREND PÓS-FIXADO XP SEGUROS PREV FIC RENDA FIXA", True),
        ("SPARTA PREVIDÊNCIA ADVISORY XP SEGUROS FIC RF", True),
        ("JIVE SOUL XP SEG PREVIDENCIÁRIO FC MULTIMERCADO", True),
        ("XP-SEG PREV FIC", True),
        ("ITAÚ FLEXPREV RENDA FIXA FIC", False),  # XP dentro de FLEXPREV não é a palavra XP
        ("ITAÚ FLEXPREV XPTO FIC", False),
        ("XP CORPORATE TOP PREV XP SEGUROS MASTER FIF RF", False),  # MASTER: fica o FIC
        ("XP INVESTOR FIC FIA", False),  # sem PREV
        ("KINEA SUPERPREV XP FIC", False),  # PREV no meio da palavra
    ],
)
def test_prev_xp_name_rule(name: str, ok: bool) -> None:
    assert ur.is_prev_xp(name) is ok


def _fund_store(path: Path) -> DataStore:
    st = DataStore(path)
    last = date(2026, 12, 18)
    rows = [  # fund_id, nome, situação, última cota, PL, estilo
        ("111", "TREND XP SEGUROS PREV FIC RF", "Em Funcionamento Normal", last, 9e9, "CDI"),
        ("222", "ALASKA XP SEG PREVIDENCIÁRIO FIC FIA", "Em Funcionamento Normal", last, 5e8, "IBOV"),
        ("333", "ITAÚ FLEXPREV RF FIC", "Em Funcionamento Normal", last, 7e9, "CDI"),
        ("444", "XP TOP PREV XP SEGUROS MASTER FIF RF", "Em Funcionamento Normal", last, 8e9, "CDI"),
        ("555", "VELHO XP PREV FIC", "CANCELADA", last, 1e8, "CDI"),
        ("666", "PARADO XP PREV FIC", "Em Funcionamento Normal", last - timedelta(200), 1e8, "CDI"),
        ("777", "OUTRO XP SEGUROS PREV FIC RF", "Em Funcionamento Normal", last, 1e9, "CDI"),
    ]  # fmt: skip
    for fid, name, sit, lastd, pl, style in rows:
        st.con.execute(
            "INSERT INTO fund_registry (fund_id, name, situacao, publico) VALUES (?, ?, ?, ?)",
            [fid, name, sit, "Profissional"],
        )
        st.con.execute(
            "INSERT INTO fund_stats (fund_id, first_date, last_date, pl) VALUES (?, ?, ?, ?)",
            [fid, date(2025, 1, 2), lastd, pl],
        )
        st.con.execute("INSERT INTO fund_style (fund_id, style_main) VALUES (?, ?)", [fid, style])
    return st


def test_resolve_prev_xp_on_synthetic_base(tmp_path: Path) -> None:
    st = _fund_store(tmp_path / "f.duckdb")
    res = ur.resolve({"tipo": "prev_xp"}, st)
    assert [m.key for m in res.members] == ["FI:111", "FI:777", "FI:222"]  # por PL
    assert all(m.group == "Fundos" and m.start == date(2025, 1, 2) for m in res.members)
    assert res.members[0].style == "CDI"
    assert any("MASTER" in n for n in res.notes)
    # pré-filtro: um por estilo (fica o maior CDI)
    pref = ur.prefilter(res.members, k=3, per_style=1)
    assert [m.key for m in pref.kept] == ["FI:111", "FI:222"]
    assert "estilo CDI" in dict((m.key, r) for m, r in pref.dropped)["FI:777"]
    st.close()


def test_resolve_prev_xp_trend_requires_the_word(tmp_path: Path) -> None:
    st = _fund_store(tmp_path / "t.duckdb")
    st.con.execute(
        "INSERT INTO fund_registry (fund_id, name, situacao) VALUES "
        "('888', 'TRENDY XP PREV FIC', 'Em Funcionamento Normal')"
    )  # TRENDY não é a palavra TREND
    st.con.execute(
        "INSERT INTO fund_stats (fund_id, first_date, last_date, pl) VALUES "
        "('888', DATE '2025-01-02', DATE '2026-12-18', 1e9)"
    )
    res = ur.resolve({"tipo": "prev_xp", "palavras": ["TREND"]}, st)
    assert [m.key for m in res.members] == ["FI:111"]
    assert "TREND" in ur.describe_rule({"tipo": "prev_xp", "palavras": ["trend"]})
    lib = PortfolioLibrary(None)
    u = lib.universe("pre:prev_xp_trend")
    assert u is not None and u.name == "PGBL XP TREND"
    st.close()


def test_resolve_indices_excludes_reference_and_rates(tmp_path: Path) -> None:
    st = DataStore(tmp_path / "i.duckdb")
    days = pd.bdate_range("2010-01-04", "2012-12-31")
    for sid, value in (("CDI", 0.04), ("IBOV", 100.0), ("IPCA_6", 0.5), ("SELIC_META", 10.0)):
        st.register_series(SERIES[sid])
        st.upsert_observations(
            sid, pd.DataFrame({"date": days, "value": np.full(len(days), value)}), None
        )
    res = ur.resolve({"tipo": "indices"}, st)
    assert [m.key for m in res.members] == ["CDI", "IBOV"]
    assert res.members[0].label == "Caixa (CDI)"
    assert any("não são investíveis" in n for n in res.notes)
    st.close()


# ------------------------------------------------------------------ biblioteca


def test_old_json_still_loads_and_predefined_are_not_saved(tmp_path: Path) -> None:
    path = tmp_path / "carteiras.json"
    old = {  # arquivo da versão anterior (sem regra nem predefinidos)
        "versao": 1,
        "universos": [{"name": "Meu", "assets": [{"key": "CDI", "label": "CDI"}], "id": "u1"}],
        "carteiras": [
            {"name": "A", "holdings": [{"key": "CDI", "weight": 1.0}], "universe_id": "u1"},
            {"name": "B", "holdings": [], "universe_id": "pre:prev_xp", "id": "b"},
        ],
    }
    path.write_text(json.dumps(old), encoding="utf-8")
    lib = PortfolioLibrary(path)
    assert not lib.error and [u.name for u in lib.universes] == ["Meu"]
    assert [u.id for u in lib.all_universes()][:4] == [
        "pre:etfs", "pre:prev_xp", "pre:prev_xp_trend", "pre:indices",
    ]  # fmt: skip
    pre = lib.universe("pre:prev_xp")
    mine = lib.universe("u1")
    assert pre is not None and pre.predefined and mine is not None and not mine.predefined
    assert [p.name for p in lib.portfolios_of("pre:prev_xp")] == ["B"]  # não é "sem universo"
    assert lib.portfolios_of("") == []
    pre.assets = [Holding("FI:1", 0.0, "Fundo", "Fundos")]  # resultado em memória
    lib.put(SavedPortfolio("C", universe_id="pre:etfs"))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert [u["id"] for u in data["universos"]] == ["u1"]  # predefinidos nunca gravados
    assert all("rule" not in u for u in data["universos"])
    with pytest.raises(ValueError):
        lib.put_universe(pre)
    with pytest.raises(ValueError):
        lib.remove_universe(pre.id)
    # um "pre:" gravado à mão no arquivo é ignorado (a regra vem do programa)
    data["universos"].append({"name": "Falso", "id": "pre:etfs", "assets": []})
    path.write_text(json.dumps(data), encoding="utf-8")
    again = PortfolioLibrary(path)
    assert [u.id for u in again.universes] == ["u1"]
    etfs = again.universe("pre:etfs")
    assert etfs is not None and etfs.name == "Só ETFs"


def test_duplicate_predefined_gives_editable_static_universe(tmp_path: Path) -> None:
    lib = PortfolioLibrary(tmp_path / "carteiras.json")
    pre = lib.universe("pre:indices")
    assert pre is not None
    pre.assets = [Holding("CDI", 0.0, "Caixa (CDI)", "Caixa"), Holding("IBOV", 0.0, "Ibov", "")]
    copy = lib.duplicate_universe(pre.id)
    assert not copy.predefined and copy.asset_keys() == ["CDI", "IBOV"]
    assert copy.name == "Só índices (cópia)" and "Cópia de “Só índices”" in copy.notes
    copy.assets.pop()
    lib.put_universe(copy)  # editável
    again = PortfolioLibrary(tmp_path / "carteiras.json").universe(copy.id)
    assert again is not None and again.asset_keys() == ["CDI"]


def test_universe_type_has_rule_field() -> None:
    u = Universe("x")
    assert u.rule is None and not u.predefined and "rule" not in u.to_dict()


# ------------------------------------------------------------------ pré-filtro


def _members(n: int, *, styles: int = 0) -> list[ur.Member]:
    end = date(2026, 12, 1)
    out = []
    for i in range(n):
        start = date(2010, 1, 1) if i % 3 else date(2025, 1, 1)  # 1 em 3 com histórico curto
        style = f"S{i % styles}" if styles else ""
        out.append(ur.Member(f"A{i}", f"Ativo {i}", "Fundos", float(i), style, start, end))
    return out


@pytest.mark.parametrize("k", [2, 3, 4, 5, 6, 8])
def test_prefilter_keeps_grid_under_max(k: int) -> None:
    pref = ur.prefilter(_members(360), k=k, min_years=0.0)
    assert opt.grid_size(len(pref.kept), k) <= ur.PREFILTER_GRID <= opt.MAX_GRID
    assert len(pref.kept) == min(pref.max_n, 360)
    if pref.max_n < 360:
        assert opt.grid_size(pref.max_n + 1, k) > ur.PREFILTER_GRID  # o maior que cabe
    assert [m.size for m in pref.kept] == sorted((m.size for m in pref.kept), reverse=True)
    assert len(pref.kept) + len(pref.dropped) == 360


def test_prefilter_history_style_and_twins() -> None:
    members = _members(30, styles=4)
    pref = ur.prefilter(members, k=3, min_years=5.0, per_style=2)
    assert all(m.years() >= 5 for m in pref.kept)
    per: dict[str, int] = {}
    for m in pref.kept:
        per[m.style] = per.get(m.style, 0) + 1
    assert max(per.values()) <= 2 and len(pref.kept) == 8
    reasons = dict((m.key, r) for m, r in pref.dropped)
    assert reasons["A0"].startswith("histórico curto (desde 01/2025)")
    s, e = pref.period()
    assert s == date(2010, 1, 1) and e == date(2026, 12, 1)
    # quase-duplicatas: o menor de dois ativos com retornos iguais sai
    rng = np.random.default_rng(0)
    idx = pd.date_range("2010-01-31", periods=60, freq="ME")
    base = rng.normal(0, 0.03, 60)
    rets = pd.DataFrame({"A1": base, "A2": base + 1e-5, "A4": rng.normal(0, 0.03, 60)}, index=idx)
    pref = ur.prefilter([members[1], members[2], members[4]], k=2, returns=rets)
    assert [m.key for m in pref.kept] == ["A4", "A2"]
    assert "quase igual a A2" in dict((m.key, r) for m, r in pref.dropped)["A1"]


# ------------------------------------------------------------------ telas


def _resolved() -> ur.Resolved:
    end = date(2026, 12, 18)
    members = [
        ur.Member("FI:1", "Fundo Um", "Fundos", 9e9, "CDI", date(2025, 1, 2), end, "fundo"),
        ur.Member("FI:2", "Fundo Dois", "Fundos", 5e9, "IBOV", date(2026, 3, 2), end, "fundo"),
        ur.Member("FI:3", "Fundo Três", "Fundos", 1e9, "CDI", date(2025, 1, 2), end, "fundo"),
    ]
    return ur.Resolved({"tipo": "prev_xp"}, members, ["2 fundos MASTER fora"])


def test_predefined_universe_is_read_only_in_portfolios(qtbot: QtBot, tmp_path: Path) -> None:
    from polinvest.gui.portfolios_page import PortfoliosPage
    from polinvest.market.catalog import CatalogItem
    from polinvest.market.universe import Asset

    item = CatalogItem(Asset("CDI", "Caixa (CDI)", "Caixa", "BRL"), "Índices", 1.0, 0.1)
    page = PortfoliosPage(
        tmp_path / "base.duckdb",
        library=PortfolioLibrary(tmp_path / "carteiras.json"),
        catalog=lambda _y: [item],
        resolver=lambda _rule: _resolved(),
    )
    qtbot.addWidget(page)
    page.resize(1500, 800)
    page.show()
    lib = page.library
    first = page.u_list.item(0).text()
    assert first.startswith("◆ Só ETFs") and "predefinido" in first
    page.select_universe("pre:prev_xp")
    qtbot.waitUntil(lambda: "pre:prev_xp" in page._resolved, timeout=5000)
    u = page.universe
    assert u is not None and u.asset_keys() == ["FI:1", "FI:2", "FI:3"]
    assert page.u_name.isReadOnly() and not page.u_search.isEnabled()
    assert not page.u_del_btn.isEnabled() and page.u_dup_btn.isEnabled()
    assert "PREDEFINIDO" in page.u_hint.text() and "3</b> ativos" in page.u_hint.text()
    assert "desde 03/2026" in page.u_assets.item(1).text()
    page.toggle_item(item)  # clique no mosaico não muda um predefinido
    assert u.asset_keys() == ["FI:1", "FI:2", "FI:3"]
    p = page.new_portfolio("Prev")
    assert p.universe_id == "pre:prev_xp"
    page.only_universe.setChecked(False)
    page.toggle_item(item)  # ativo de fora entra na carteira, não no universo predefinido
    assert "CDI" in page.picker.weights() and "CDI" not in u.asset_keys()
    page.save_now()
    page.select_universe("pre:prev_xp")
    page.duplicate_universe()
    copy = page.universe
    assert copy is not None and not copy.predefined
    assert copy.asset_keys() == ["FI:1", "FI:2", "FI:3"]
    saved = json.loads((tmp_path / "carteiras.json").read_text(encoding="utf-8"))
    assert {x["id"] for x in saved["universos"]} == {lib.universes[0].id, copy.id}


def test_optimizer_prefilters_predefined_universe(
    qtbot: QtBot, monkeypatch: pytest.MonkeyPatch
) -> None:
    from polinvest.gui import optimizer_page as page_mod

    calls: list[tuple[int, float, int]] = []

    def prepare(_db: object, rule: dict[str, object], k: int, years: float, per: int,
                _y: bool) -> tuple[ur.Resolved, ur.Prefiltered]:  # fmt: skip
        calls.append((k, years, per))
        res = _resolved()
        return res, ur.prefilter(res.members, k=k, min_years=years, per_style=per)

    monkeypatch.setattr(page_mod, "_prepare_rule", prepare)
    page = page_mod.OptimizerPage()
    qtbot.addWidget(page)
    page.set_library(PortfolioLibrary(None))
    assert any("◆ PGBL XP" in page.universe_combo.itemText(i)
               for i in range(page.universe_combo.count()))  # fmt: skip
    page.select_universe("pre:prev_xp")
    qtbot.waitUntil(lambda: page.rule_kept is not None, timeout=5000)
    assert calls[0][1] == 1.0  # histórico mínimo sugerido pela regra
    assert page.rule_box.isVisibleTo(page)
    # FI:2 tem menos de 1 ano; FI:3 é do mesmo estilo que FI:1 (maior)
    assert page.selected_keys() == ["FI:1"]
    assert page.universe_list.count() == 3
    assert "Pré-filtro: 1 de 3" in page.prefilter_label.text()
    assert "01/2025–12/2026" in page.prefilter_label.text()
    assert not page.save_subset_btn.isEnabled()
    page.per_style.setValue(0)  # sem limite por estilo
    qtbot.waitUntil(lambda: page.selected_keys() == ["FI:1", "FI:3"], timeout=5000)
    page.mode_subset.setChecked(True)  # no modo subconjunto, o usuário marca o que quiser
    page._check_all(True)
    assert len(page.selected_keys()) == 3
    page.mode_best.setChecked(True)
    assert page.selected_keys() == ["FI:1", "FI:3"]
    page.select_universe("")  # volta ao padrão: some o pré-filtro
    assert not page.rule_box.isVisibleTo(page) and page.rule_kept is None
