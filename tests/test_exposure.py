"""Aversão a riscos: mapa de exposições por ativo (tabela, fundos com origem), soma ponderada da
carteira, níveis → limites, persistência no perfil, filtro do otimizador e a seção do Perfil."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import numpy as np
import pandas as pd
import pytest
from pytestqt.qtbot import QtBot
from test_optimizer import _panel, _synthetic

from polinvest.market import exposure as ex
from polinvest.market import optimizer as opt
from polinvest.market import profile as pf
from polinvest.market.profile import Bands

# ------------------------------------------------------------------ por ativo


def test_risk_list() -> None:
    assert ex.KEYS == ["bolsa", "dolar", "rv_eua", "duration_br", "ipca", "credito_privado",
                       "liquidez", "cripto"]  # fmt: skip
    assert ex.ALL_KEYS[-1] == ex.CONCENTRATION
    assert ex.is_floor("ipca") and not ex.is_floor("bolsa")
    assert ex.BY_KEY["duration_br"].unit == "anos"


def test_table_vectors() -> None:
    bova = ex.asset_exposure("BOVA11")
    assert bova.values["bolsa"] == 1 and bova.values["dolar"] == 0
    assert bova.origin["bolsa"] == "tabela" and bova.measured("bolsa") and not bova.estimated
    ivvb = ex.asset_exposure("IVVB11").values  # conta em bolsa, dólar e RV EUA
    assert ivvb["bolsa"] == ivvb["dolar"] == ivvb["rv_eua"] == 1
    gold = ex.asset_exposure("GOLD11").values  # ouro conta em dólar
    assert gold["dolar"] == 1 and gold["bolsa"] == 0
    hash11 = ex.asset_exposure("HASH11").values
    assert hash11["cripto"] == 1 and hash11["dolar"] == 1
    imab5m = ex.asset_exposure("IMAB5MAIS")
    assert imab5m.values["duration_br"] > 8 and imab5m.values["ipca"] == 1
    assert ex.asset_exposure("IMAB5").values["duration_br"] == pytest.approx(2.1)
    assert ex.asset_exposure("CDI").values["duration_br"] == 0
    assert ex.asset_exposure("IRFM1MAIS").values["ipca"] == 0
    assert ex.asset_exposure("IFIX").values["bolsa"] == 0  # FII: não é bolsa
    # ETF curado fora da tabela herda o índice que replica (proxy)
    assert ex.asset_exposure("B5P211").values == ex.asset_exposure("IMAB5").values
    # BDR: ação americana pelo código
    aapl = ex.asset_exposure("AAPL34")
    assert aapl.values["rv_eua"] == 1 and aapl.estimated
    # ticker fora da tabela: pelo grupo, estimado
    petr = ex.asset_exposure("PETR4")
    assert petr.values["bolsa"] == 1 and petr.origin["bolsa"] == "grupo" and petr.estimated
    # fundo sem base: exposto a tudo e sem proteção (cautela)
    fund = ex.asset_exposure("FI:123")
    assert fund.values["bolsa"] == 1 and fund.values["credito_privado"] == 1
    assert fund.values["duration_br"] == ex.WORST_DURATION and fund.values["ipca"] == 0
    assert fund.estimated


def test_bond_duration() -> None:
    on = date(2026, 12, 1)
    assert ex.bond_duration("LFT", 2030, on) == 0
    assert ex.bond_duration("LTN", 2030, on) == pytest.approx(3.6, abs=0.1)
    ntnb = ex.bond_duration("NTN-B", 2050, on)
    assert 10 < ntnb < 24  # cupom encurta a duration


def _info(**kw: object) -> dict[str, object]:
    return {k.replace("__", "."): v for k, v in kw.items()}


def test_fund_from_portfolio_lamina_class_regression_extrato() -> None:
    info = _info(
        portfolio__date="2026-11-30", portfolio__SOB=0.4, portfolio__BAN=0.1, portfolio__CRED=0.2,
        portfolio__ACOES=0.2, portfolio__EXT=0.1, portfolio__CAIXA=0.0, portfolio__FUNDO=0.0,
        portfolio__CONF=0.0, portfolio__OUTRO=0.0,
        lamina__date="2026-10-31", lamina__pct_exterior=40.0, lamina__pct_credito_privado=100.0,
        registry__classe_anbima="Multimercados Livre", registry__name="FUNDO TESTE MULTI",
        registry__gestor="GESTORA X",
        style__r2=0.8, style__w_CDI=0.7, style__w_IBOV=0.3,
        extrato__date="2025-06-01", extrato__dias_resgate=31.0, extrato__carencia=0.0,
    )  # fmt: skip
    holdings = [("LFT 2028", "SOB", 0.2), ("NTN-B 2035", "SOB", 0.1), ("LTN 2029", "SOB", 0.1)]
    it = ex.fund_exposure(info, "FI:1", holdings)
    assert it.values["bolsa"] == pytest.approx(0.2) and it.origin["bolsa"] == "carteira"
    assert it.values["dolar"] == pytest.approx(0.1) and it.origin["dolar"] == "carteira"
    assert it.values["credito_privado"] == pytest.approx(0.2)  # a carteira vence a lâmina
    assert it.values["ipca"] == pytest.approx(0.1) and it.origin["ipca"] == "carteira"
    on = date(2026, 11, 30)
    expect = 0.1 * ex.bond_duration("NTN-B", 2035, on) + 0.1 * ex.bond_duration("LTN", 2029, on)
    assert it.values["duration_br"] == pytest.approx(expect)
    assert it.values["liquidez"] == 1 and it.origin["liquidez"] == "extrato"
    assert it.values["cripto"] == 0 and it.manager == "GESTORA X"
    assert it.dates["carteira"] == "30/11/2026" and it.dates["extrato"] == "01/06/2025"
    assert it.source_text("bolsa") == "medida (carteira 30/11/2026)"
    # sem as maiores posições, a duration sai da regressão (estimada)
    it2 = ex.fund_exposure(info, "FI:1")
    assert it2.origin["duration_br"] == "regressão" and not it2.measured("duration_br")


def test_fund_derivatives_class_name_and_missing_data() -> None:
    # fundo cambial: a CDA só vê títulos públicos (o dólar vem por futuro): vale a classe
    cambial = ex.fund_exposure(_info(
        portfolio__SOB=1.0, portfolio__date="2026-11-30",
        registry__classe_anbima="Cambial", registry__name="X CAMBIAL DOLAR",
        style__r2=0.9, style__w_PTAX_USD=1.0,
    ))  # fmt: skip
    assert cambial.values["dolar"] == 1 and cambial.origin["dolar"] == "classe"
    # fundo S&P 500 pelo nome; ações no exterior pela classe
    sp = ex.fund_exposure(_info(registry__classe_anbima="Ações Invest. no Exterior",
                                registry__name="FIA S&P 500 IE"))  # fmt: skip
    assert sp.values["rv_eua"] == sp.values["bolsa"] == sp.values["dolar"] == 1
    cripto = ex.fund_exposure(_info(registry__classe_anbima="Multimercados Invest. no Exterior",
                                    registry__name="HASHDEX BITCOIN FIM"))  # fmt: skip
    assert cripto.values["cripto"] == 1 and cripto.values["dolar"] == 1
    # previdência: liquidez
    prev = ex.fund_exposure(_info(registry__classe_anbima="Previdência RF Duração Baixa "
                                  "Grau de Inv", registry__name="ALFA PREVIDENCIA XP FIC"))  # fmt: skip
    assert prev.values["liquidez"] == 1 and prev.values["duration_br"] == 0.5
    assert prev.values["bolsa"] == 0
    # renda fixa indexada sem carteira: IPCA e duration do IMA-B pela classe
    idx = ex.fund_exposure(_info(registry__classe_anbima="Renda Fixa Indexados",
                                 registry__name="RF IMA-B"))  # fmt: skip
    assert idx.values["ipca"] == 0.9 and idx.values["duration_br"] == pytest.approx(6.6)
    # só a classe de ações: o que ela não diz conta como exposto; IPCA como não protegido
    acoes = ex.fund_exposure(_info(registry__classe_anbima="Ações Livre",
                                   registry__name="FIA TESTE"))  # fmt: skip
    assert acoes.values["bolsa"] == 1 and acoes.values["duration_br"] == 0
    assert acoes.values["liquidez"] == 1 and acoes.origin["liquidez"] == "sem dado"
    assert acoes.values["ipca"] == 0 and acoes.estimated
    # nada conhecido
    none = ex.fund_exposure({}, "FI:9")
    assert none.origin["bolsa"] == "sem dado" and none.values["cripto"] == 1


def test_portfolio_exposure_and_manager_concentration() -> None:
    w = {"BOVA11": 0.5, "IVVB11": 0.2, "IMAB5": 0.3}
    e = ex.portfolio_exposure(w)
    assert e["bolsa"] == pytest.approx(0.7)
    assert e["dolar"] == pytest.approx(0.2) and e["rv_eua"] == pytest.approx(0.2)
    assert e["duration_br"] == pytest.approx(0.3 * 2.1)
    assert e["ipca"] == pytest.approx(0.3)
    assert e[ex.CONCENTRATION] == pytest.approx(0.5)
    # o caixa não conta na concentração; fundos da mesma gestora somam
    assert ex.portfolio_exposure({"CDI": 0.9, "BOVA11": 0.1})[ex.CONCENTRATION] == 0.1
    assert ex.concentration({"FI:a": 0.3, "FI:b": 0.3, "CDI": 0.4},
                            {"FI:a": "G", "FI:b": "G"}) == pytest.approx(0.6)  # fmt: skip


# ------------------------------------------------------------------ níveis e perfil


def test_levels_limits_and_label_defaults() -> None:
    assert ex.limit("bolsa", "evitar") == 0 and ex.limit("duration_br", "pouca") == 2
    assert ex.caps(ex.default_levels("Agressivo")) == {} and ex.floors({}) == {}
    caps = ex.caps(ex.default_levels("Conservador"))
    assert caps["bolsa"] == 0.15 and caps["duration_br"] == 2 and "ipca" not in caps
    assert ex.floors({"ipca": "boa"}) == {"ipca": 0.25}
    assert "evitar ≤ 0,5 anos" in ex.levels_text("duration_br")
    assert ex.levels_text("ipca").startswith("sem exigência · alguma ≥ 10%")
    # as carteiras-modelo respeitam os níveis padrão do próprio rótulo
    for label, weights in pf.REFERENCE_PORTFOLIOS.items():
        e = ex.portfolio_exposure(weights)
        for k, c in ex.caps(ex.default_levels(label)).items():
            assert e[k] <= c + 1e-9, (label, k, e[k], c)
    # nível desconhecido vira o neutro
    lv = ex.normalize_levels({"bolsa": "xyz", "ipca": "evitar"})
    assert lv["bolsa"] == ex.NO_LIMIT and lv["ipca"] == ex.NO_FLOOR


def test_bands_roundtrip_and_old_settings() -> None:
    b = pf.default_bands("Conservador")
    assert pf.levels(b) == ex.default_levels("Conservador")
    b2 = pf.with_levels(b, {**pf.levels(b), "dolar": "evitar", "ipca": "alta"})
    d = pf.to_dict(b2)
    assert d["aversion"]["dolar"] == "evitar" and d["aversion"]["ipca"] == "alta"
    assert pf.from_dict(d) == b2
    # preferências salvas antes da aversão a riscos: níveis do rótulo mais próximo
    old = {k: v for k, v in pf.to_dict(pf.default_bands("Arrojado")).items() if k != "aversion"}
    assert pf.levels(pf.from_dict(old)) == ex.default_levels("Arrojado")
    # concentração × k incoerente → aviso
    tight = pf.with_levels(replace(b, k=2), {**pf.levels(b), ex.CONCENTRATION: "evitar"})
    assert "100%" in (pf.coherence(tight) or "")


# ------------------------------------------------------------------ otimizador


def _named() -> object:
    rng = np.random.default_rng(3)
    n = 180
    return _panel({
        "CDI": 0.006 + rng.normal(0, 0.001, n),
        "BOVA11": 0.012 + rng.normal(0, 0.05, n),  # melhor retorno: bolsa
        "IMAB": 0.009 + rng.normal(0, 0.02, n),
        "IVVB11": 0.011 + rng.normal(0, 0.045, n),
    })  # fmt: skip


def test_optimizer_respects_exposure_limits() -> None:
    free = Bands(vol=(0.0, 1.0), max_dd=1.0, potential=(0, 0), k=3)
    res0 = opt.optimize(_named(), free, top=5, windows=())
    assert res0.exposure_caps == {} and res0.excluded_by_exposure == 0
    assert res0.candidates.iloc[0]["exp_bolsa"] > 0.5
    lv = {"bolsa": "pouca", "dolar": "evitar", "duration_br": "pouca", ex.CONCENTRATION: "moderada"}
    res = opt.optimize(_named(), pf.with_levels(free, lv), top=5, windows=())
    assert res.tested == res0.tested and res.excluded_by_exposure > 0
    assert res.exposure_excluded["bolsa"] > 0 and res.exposure_excluded["dolar"] > 0
    c = res.candidates
    assert (c["exp_bolsa"] <= 0.15 + 1e-9).all()
    assert (c["exp_duration_br"] <= 2 + 1e-9).all()
    assert (c["IVVB11"] == 0).all()
    assert (c[["BOVA11", "IMAB"]].max(axis=1) <= 0.60 + 1e-9).all()  # CDI fica fora do teto
    assert "bolsa" in res.exposure_binding
    assert any("excluiu" in n for n in res.notes) and any("Limitaram" in n for n in res.notes)
    assert any("aversão a riscos" in p for p in res.premises)
    assert any("duration Brasil" in p for p in res.premises)
    assert "exp_bolsa" in res.comparison.columns  # 1/N e modelo também medidos
    # IPCA é piso: exige ao menos 25% em IPCA (só o IMAB tem)
    res_i = opt.optimize(_named(), pf.with_levels(free, {"ipca": "boa"}), top=5, windows=())
    assert (res_i.candidates["exp_ipca"] >= 0.25 - 1e-9).all()
    assert (res_i.candidates["IMAB"] >= 0.25 - 1e-9).all()


def test_optimizer_manager_concentration_and_given_matrix() -> None:
    bands = pf.with_levels(Bands(vol=(0, 1), max_dd=1, potential=(0, 0), k=2),
                           {"bolsa": "evitar"})  # fmt: skip
    # todos os ativos sintéticos (fora da tabela) contam como "Ações Brasil" pelo grupo
    res = opt.optimize(_synthetic(), bands, top=3, windows=())
    assert res.candidates.empty and res.excluded_by_exposure == res.tested
    assert any("Nenhuma carteira do universo respeitou a aversão" in n for n in res.notes)
    # matriz dada (ex.: fundos com a base): só "BOM" tem bolsa
    mat = pd.DataFrame(0.0, index=["BOM", "MEDIO", "RUIM", "VOLATIL"], columns=ex.KEYS)
    mat.loc["BOM", "bolsa"] = 1.0
    res2 = opt.optimize(_synthetic(), bands, top=3, windows=(), exposures=mat)
    assert not res2.candidates.empty and (res2.candidates["BOM"] == 0).all()
    # BOM e MEDIO da mesma gestora: juntos no máximo 40%
    mat2 = pd.DataFrame(0.0, index=["BOM", "MEDIO", "RUIM", "VOLATIL"], columns=ex.KEYS)
    mat2.attrs["manager"] = {"BOM": "G", "MEDIO": "G"}
    b2 = pf.with_levels(Bands(vol=(0, 1), max_dd=1, potential=(0, 0), k=3),
                        {ex.CONCENTRATION: "pouca"})  # fmt: skip
    res3 = opt.optimize(_synthetic(), b2, top=5, windows=(), exposures=mat2)
    c = res3.candidates
    assert not c.empty and ((c["BOM"] + c["MEDIO"]) <= 0.40 + 1e-9).all()
    assert (c["exp_concentracao"] <= 0.40 + 1e-9).all()


def test_optimizer_filter_is_fast_on_big_grid() -> None:
    rng = np.random.default_rng(1)
    cols = {f"A{i}": 0.005 + rng.normal(0, 0.02, 120) for i in range(16)}
    mat = pd.DataFrame(rng.random((16, len(ex.KEYS))), index=list(cols), columns=ex.KEYS)
    bands = pf.with_levels(Bands(vol=(0, 1), max_dd=1, potential=(0, 0), k=2),
                           {"bolsa": "moderada"})  # fmt: skip
    res = opt.optimize(_panel(cols), bands, top=3, windows=(), exposures=mat)
    assert res.tested == opt.grid_size(16, 2)


# ------------------------------------------------------------------ tela do Perfil


def test_profile_page_aversion_section(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    from polinvest.gui import profile_page as pp

    monkeypatch.setattr(pp.ProfilePage, "_ensure_calibration", lambda self: None)
    page = pp.ProfilePage(None)
    qtbot.addWidget(page)
    assert page.aversion.levels() == ex.default_levels("Moderado")
    got: list[Bands] = []
    page.bands_changed.connect(got.append)
    page.aversion.sliders["bolsa"].slider.setValue(0)  # evitar
    assert pf.levels(got[-1])["bolsa"] == "evitar"
    assert "(ajustado)" in page.label_view.text()
    assert not page.label_buttons["Moderado"].isChecked()
    # IPCA tem níveis de mínimo
    ipca = page.aversion.sliders["ipca"]
    assert ipca.levels == list(ex.MIN_LEVELS)
    ipca.slider.setValue(ex.MIN_LEVELS.index("boa"))
    assert ipca.risk_index() == 1  # mínimo: mais exigência = mais protegido (verde)
    assert pf.levels(got[-1])["ipca"] == "boa"
    # rótulo traz os níveis dele
    page.choose_label("Conservador")
    assert page.aversion.levels() == ex.default_levels("Conservador")
    assert pf.levels(got[-1]) == ex.default_levels("Conservador")
    # mexer e voltar ao padrão do rótulo restaura os níveis
    page.aversion.sliders["dolar"].slider.setValue(0)
    assert pf.levels(got[-1])["dolar"] == "evitar"
    page.reset_btn.click()
    assert page.aversion.levels() == ex.default_levels("Conservador")
    assert page.label_buttons["Conservador"].isChecked()
    # restaurar de preferências
    page.set_bands(pf.with_levels(pf.default_bands("Arrojado"), {"liquidez": "evitar"}))
    assert page.aversion.levels()["liquidez"] == "evitar"
    assert page.aversion.levels()["bolsa"] == ex.NO_LIMIT
    # a dica traz a tabela nível → limite
    assert "pouca ≤ 15%" in page.aversion.sliders["bolsa"].toolTip()
    assert "anos" in page.aversion.sliders["duration_br"].toolTip()
