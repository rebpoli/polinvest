"""Fumaça da GUI: janela monta, navegação funciona, painel exibe cotações (sem rede)."""

import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest
from pytestqt.qtbot import QtBot

from polinvest.data.catalog import SERIES
from polinvest.data.store import DataStore
from polinvest.data.update import UpdateResult
from polinvest.gui.main_window import MainWindow
from polinvest.quotes import Quote
from polinvest.quotes.model import unavailable
from polinvest.settings import Settings


def fake_fetcher(keys: Sequence[str], enable_yahoo: bool) -> list[Quote]:
    now = datetime.now(UTC)
    out = []
    for k in keys:
        if k == "SPX" and not enable_yahoo:
            out.append(
                unavailable(k, "S&P 500", "Yahoo (opcional)", "provedor opcional desativado")
            )
        else:
            out.append(Quote(k, k, "teste", 100.0, 1.0, 1.0, now, (99.0, 100.0)))
    return out


def make(qtbot: QtBot) -> MainWindow:
    w = MainWindow(Settings(), fetcher=fake_fetcher, auto_refresh=False, persist=False)
    qtbot.addWidget(w)
    return w


def test_sessions_in_top_bar(qtbot: QtBot) -> None:
    w = make(qtbot)
    assert w.session == "chart"  # sessão padrão
    assert [k for k, _l, _w in w.sessions] == [
        "overview", "chart", "funds",
        "profile", "portfolios", "simulator", "optimizer",
        "status",
    ]  # fmt: skip
    assert not hasattr(w, "tips_action") and not hasattr(w, "ticker_edit")
    w.set_session("status")
    assert w.stack.currentWidget() is w.status_page
    assert w.session_actions["status"].isChecked()
    assert w.status_page.tabs.widget(1) is w.data_page  # séries da base dentro de Status


def test_market_panel_refresh_shows_values(qtbot: QtBot) -> None:
    w = make(qtbot)
    panel = w.market
    panel.refresh_btn.click()
    qtbot.waitUntil(lambda: panel.rows["USDBRL"].value.text() != "…", timeout=3000)
    assert panel.rows["USDBRL"].value.text() == "100,0000"
    assert panel.rows["USDBRL"].change.text() == "+1,00%"
    assert panel.rows["SPX"].value.text() == "—"
    assert "desativado" in panel.rows["SPX"].info.text()


def test_yahoo_toggle_updates_settings_and_refreshes(qtbot: QtBot) -> None:
    w = make(qtbot)
    w.market.yahoo_box.setChecked(True)
    assert w.settings.enable_yahoo
    qtbot.waitUntil(lambda: w.market.rows["SPX"].value.text() not in ("—", "…"), timeout=3000)


def test_currency_and_real_toggles(qtbot: QtBot) -> None:
    """Base de cálculo: mudar numa tela (Simulador) muda nas outras (Perfil, Otimizador)."""
    w = make(qtbot)
    sim, prof, opt = w.basis_bars()
    sim.currency.setCurrentText("USD")
    sim.real.setCurrentIndex(1)
    assert w.settings.currency == "USD" and w.settings.real_terms
    assert prof.currency.currentText() == "USD" and opt.real.currentIndex() == 1
    assert w.profile.currency.currentText() == "USD"
    opt.real.setCurrentIndex(0)
    assert not w.settings.real_terms and sim.real.currentIndex() == 0


# --- painel não bloqueia a interface -------------------------------------------------------------
def slow_fetcher(keys: Sequence[str], enable_yahoo: bool) -> list[Quote]:
    time.sleep(0.8)
    return fake_fetcher(keys, enable_yahoo)


def test_market_refresh_does_not_block_gui(qtbot: QtBot) -> None:
    w = MainWindow(Settings(), fetcher=slow_fetcher, auto_refresh=False, persist=False)
    qtbot.addWidget(w)
    t0 = time.monotonic()
    w.market.refresh()
    assert time.monotonic() - t0 < 0.2  # retorna na hora; a busca segue em outra thread
    assert w.market.status.text() == "atualizando…"
    qtbot.waitUntil(lambda: w.market.rows["USDBRL"].value.text() == "100,0000", timeout=5000)


def test_market_keeps_last_value_on_failure(qtbot: QtBot) -> None:
    w = make(qtbot)
    row = w.market.rows["USDBRL"]
    w.market.apply_quotes(fake_fetcher(["USDBRL"], False))
    w.market.apply_quotes([unavailable("USDBRL", "Dólar", "AwesomeAPI", "indisponível: timeout")])
    assert row.value.text() == "100,0000"
    assert "falha ao atualizar" in row.info.text()


def test_market_auto_refresh_interval_is_one_minute(qtbot: QtBot) -> None:
    w = MainWindow(Settings(), fetcher=fake_fetcher, auto_refresh=True, persist=False)
    qtbot.addWidget(w)
    assert w.market.timer.isActive() and w.market.timer.interval() == 60_000
    qtbot.waitUntil(lambda: "próxima em" in w.market.status.text(), timeout=3000)


# --- tela Dados ---------------------------------------------------------------------------------
def fake_updater(
    store: DataStore, progress: Callable[[str], None], ids: list[str] | None = None
) -> list[UpdateResult]:
    store.register_series(SERIES["CDI"])
    idx = pd.bdate_range("2020-01-01", periods=300)
    store.upsert_observations("CDI", pd.DataFrame({"date": idx, "value": 0.03}), None)
    progress("CDI ok")
    return [UpdateResult("CDI", 300, 300, idx[-1].date(), 0, 0)]


def test_data_page_update_and_plot(qtbot: QtBot, tmp_path: Path) -> None:
    w = MainWindow(
        Settings(),
        fetcher=fake_fetcher,
        auto_refresh=False,
        persist=False,
        db_path=tmp_path / "db.duckdb",
        updater=fake_updater,
    )
    qtbot.addWidget(w)
    page = w.data_page
    assert page.table.rowCount() == 0
    page.update_btn.click()
    qtbot.waitUntil(lambda: page.row_of("CDI") >= 0, timeout=5000)
    assert "Concluído" in page.progress.text()
    assert "1 séries" in w.snapshot_label.text()
    page.select_series(["CDI"])
    assert "CDI" in page.plot_title.text()
    assert len(page.plot.listDataItems()) == 1


def test_status_indicator_states(qtbot: QtBot) -> None:
    from polinvest.gui import workers
    from polinvest.gui.status import StatusIndicator

    workers._activity = None  # registro novo: tarefas de outros testes não contam aqui
    ind = StatusIndicator()
    qtbot.addWidget(ind)
    ind.set_data("18/12/2026", [("FUNDOS", "18/12/2026")])
    assert ind.state == "idle" and "dados até 18/12/2026" in ind.text.text()
    workers.activity().begin(1, "carregando BOVA11")
    assert ind.state == "busy" and "carregando BOVA11" in ind.text.text()
    ind.set_updating(True)
    ind.set_step("Fundos: informe diário 03/2024…")
    assert ind.state == "updating" and "03/2024" in ind.text.text()
    ind.update_finished("rede fora", failed=True)
    assert ind.state == "failed"
    workers.activity().end(1)
    ind.set_updating(True)
    ind.update_finished("Concluído", failed=False)
    assert ind.state == "idle" and "Base atualizada às" in ind.text.text()
    assert "FUNDOS" in ind.toolTip()


def test_detached_info_panel_is_placed_on_screen(qtbot: QtBot) -> None:
    w = MainWindow(Settings(), fetcher=fake_fetcher, auto_refresh=False, persist=False)
    qtbot.addWidget(w)
    w.show()
    w.info.setFloating(True)
    w.info.place_detached()
    screen = w.info.screen().availableGeometry()
    g = w.info.frameGeometry()
    assert (w.info.width(), w.info.height()) == w.info.DETACHED_SIZE
    assert screen.contains(g.center())  # à esquerda da janela ou no meio da tela, sempre visível


def test_brand_click_requests_restart(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication

    quits: list[int] = []
    monkeypatch.setattr(QApplication, "quit", lambda *a: quits.append(1))
    w = MainWindow(Settings(), fetcher=fake_fetcher, auto_refresh=False, persist=False)
    qtbot.addWidget(w)
    assert not w.restart_requested
    w.brand.click()
    assert w.restart_requested and quits == [1]


def test_reload_reopens_same_view(qtbot: QtBot, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtWidgets import QApplication

    monkeypatch.setattr(QApplication, "quit", lambda *a: None)
    settings = Settings()
    w = MainWindow(settings, fetcher=fake_fetcher, auto_refresh=False, persist=False)
    qtbot.addWidget(w)
    w.set_session("funds")
    w.funds.search.setText("trend xp")
    w.funds.min_pl.setCurrentIndex(0)
    label = next(iter(w.funds.quick.buttons))
    w.funds.quick.buttons[label][1].setChecked(True)
    w.reload_app()
    state = settings.view_state
    assert isinstance(state, dict) and state["funds"]["search"] == "trend xp"  # type: ignore[index]

    w2 = MainWindow(settings, fetcher=fake_fetcher, auto_refresh=False, persist=False)
    qtbot.addWidget(w2)
    assert w2.session == "funds"
    assert w2.funds.search.text() == "trend xp" and w2.funds.min_pl.currentIndex() == 0
    assert w2.funds.quick.buttons[label][1].isChecked()


def test_status_flags_stale_series() -> None:
    from datetime import date

    from polinvest.data.store import SeriesStatus
    from polinvest.gui.status_page import stale_series

    def st(sid: str, freq: str, last: date | None, errors: int = 0) -> SeriesStatus:
        return SeriesStatus(sid, sid, "x", "", freq, None, last, 1, None, 0, errors)

    today = date(2026, 12, 21)
    out = stale_series([
        st("CDI", "D", date(2026, 12, 18)),  # 3 dias: ok
        st("BR1Y", "D", date(2026, 11, 30)),  # diária parada há 3 semanas
        st("IPCA", "M", date(2026, 11, 1)),  # mensal: ok
        st("IGPM", "M", None),
        st("SMLL", "D", date(2026, 12, 18), errors=2),
    ], today)  # fmt: skip
    assert [o.split(":")[0] for o in out] == ["BR1Y", "IGPM", "SMLL"]


def test_market_favorites_on_top_and_filter(qtbot: QtBot) -> None:
    from polinvest.gui.market_panel import MarketPanel

    panel = MarketPanel(["IBOV", "CDI", "USDBRL"], fetcher=lambda _k, _y: [], auto_refresh=False,
                        favorites=["USDBRL"])  # fmt: skip
    qtbot.addWidget(panel)
    panel.show()
    order = [panel._layout.itemAt(i).widget() for i in range(panel._layout.count())]
    rows = [w.key for w in order if w is not None and hasattr(w, "key")]
    assert rows[0] == "USDBRL"  # favorito no topo e também no grupo de origem
    assert rows.count("USDBRL") == 2 and rows.count("IBOV") == 1
    with qtbot.waitSignal(panel.favorites_changed) as sig:
        panel.rows["CDI"].star.click()
    assert sig.args == [["USDBRL", "CDI"]]
    assert panel.fav_rows["CDI"].star.isChecked() and panel.rows["CDI"].star.isChecked()
    panel.fav_rows["USDBRL"].star.click()  # desmarcar na cópia desmarca a original
    assert "USDBRL" not in panel.fav_rows and not panel.rows["USDBRL"].star.isChecked()
    panel.set_only_favorites(True)
    assert not panel.rows["IBOV"].isVisible() and panel.fav_rows["CDI"].isVisible()
    panel.set_only_favorites(False)
    assert panel.rows["IBOV"].isVisible()


def test_background_jobs_keep_garbage_collection_in_gui_thread(qtbot: QtBot) -> None:
    """O coletor cíclico rodando numa thread do pool destruiria objetos do Qt fora da thread
    da interface (impasse GIL × mutex do Qt): com tarefa em segundo plano, só a GUI coleta."""
    import gc

    from polinvest.gui import workers

    job = workers.Job(lambda _p: 42, "teste")
    with qtbot.waitSignal(job.signals.done, timeout=3000) as blocker:
        workers.start(job)
    assert blocker.args == [42]
    assert not gc.isenabled()
    assert workers._collector is not None and workers._collector.timer.isActive()


def test_removed_session_falls_back_to_overview(qtbot: QtBot) -> None:
    w = MainWindow(Settings(), persist=False, auto_refresh=False, fetcher=lambda k, y: [])
    qtbot.addWidget(w)
    w.set_session("synthetic")
    assert w.stack.currentWidget() is w.overview


def test_first_run_loads_in_stages(qtbot: QtBot, tmp_path: Path) -> None:
    """Base vazia: boas-vindas e tudo desatualizado, do mais leve ao mais pesado."""
    calls: list[list[str] | None] = []

    def updater(
        store: DataStore, progress: Callable[[str], None], ids: list[str] | None = None
    ) -> list[UpdateResult]:
        calls.append(ids)
        return fake_updater(store, progress, ids)

    def no_seed(_store: DataStore, _say: Callable[[str], None]) -> object:
        raise RuntimeError("sem rede")  # base pronta indisponível: baixa das fontes

    w = MainWindow(Settings(), fetcher=fake_fetcher, auto_refresh=False, persist=False,
                   db_path=tmp_path / "db.duckdb", updater=updater, seeder=no_seed)  # fmt: skip
    qtbot.addWidget(w)
    w._auto_update()
    assert "Primeira execução" in w._welcome.text()
    qtbot.waitUntil(lambda: bool(getattr(w, "_stages", None)) or len(calls) > 0, timeout=5000)
    assert not w.load_banner.isHidden() and "Aguarde" in w.load_banner.text()
    qtbot.waitUntil(lambda: len(calls) == 3 and w.data_page.update_btn.isEnabled(), timeout=10000)
    assert calls[0] is not None and "CDI" in calls[0] and "TESOURO" in calls[0]
    assert calls[1] == ["COTAHIST", "PROVENTOS"]
    assert calls[2] == ["FUNDOS"]
    qtbot.waitUntil(lambda: w.load_banner.isHidden(), timeout=5000)  # fim da carga: some
    w._welcome.close()


def test_catch_up_updates_only_what_is_stale(qtbot: QtBot, tmp_path: Path) -> None:
    """Mesmo comportamento ao abrir de novo: só o desatualizado, sem boas-vindas; carga
    interrompida (B3/CVM incompletos) continua com o aviso."""
    from polinvest.data.catalog import SERIES as ALL

    calls: list[list[str] | None] = []

    def updater(
        store: DataStore, progress: Callable[[str], None], ids: list[str] | None = None
    ) -> list[UpdateResult]:
        calls.append(ids)
        return []

    db = tmp_path / "db.duckdb"
    with DataStore(db) as store:
        fake_updater(store, lambda _m: None, ["CDI"])
        for sid in [*ALL, "TESOURO", "OHLC", "PROVENTOS"]:
            store.record_check(sid, True)  # verificados agora (os sem dados contam como faltando)
    w = MainWindow(Settings(), fetcher=fake_fetcher, auto_refresh=False, persist=False,
                   db_path=db, updater=updater)  # fmt: skip
    qtbot.addWidget(w)
    w._auto_update()
    assert not hasattr(w, "_welcome")
    qtbot.waitUntil(lambda: not getattr(w, "_stages", None) and w.data_page.update_btn.isEnabled()
                    and len(calls) >= 2, timeout=10000)  # fmt: skip
    flat = [i for c in calls for i in (c or [])]
    assert "CDI" not in flat  # em dia
    assert "COTAHIST" in flat and "FUNDOS" in flat  # sem dados: carga não terminou


def test_first_run_uses_prebuilt_base_then_updates_only_the_rest(
    qtbot: QtBot, tmp_path: Path
) -> None:
    """Base vazia: carrega a base pronta e depois atualiza só o que ela não trouxe em dia."""
    from polinvest.data.catalog import SERIES as ALL

    calls: list[list[str] | None] = []

    def updater(
        store: DataStore, progress: Callable[[str], None], ids: list[str] | None = None
    ) -> list[UpdateResult]:
        calls.append(ids)
        return []

    def seeder(store: DataStore, say: Callable[[str], None]) -> object:
        say("Base pronta: 10 de 10 MB (100%)")
        fake_updater(store, say, ["CDI"])  # a base pronta traz o CDI, verificado agora
        for sid in [*ALL, "TESOURO", "OHLC", "PROVENTOS"]:
            store.record_check(sid, True)
        return None

    w = MainWindow(Settings(), fetcher=fake_fetcher, auto_refresh=False, persist=False,
                   db_path=tmp_path / "db.duckdb", updater=updater, seeder=seeder)  # fmt: skip
    qtbot.addWidget(w)
    w._auto_update()
    assert "base pronta" in w._welcome.text()
    qtbot.waitUntil(lambda: len(calls) >= 1 and not getattr(w, "_stages", None)
                    and w.data_page.update_btn.isEnabled(), timeout=10000)  # fmt: skip
    flat = [i for c in calls for i in (c or [])]
    assert "CDI" not in flat and "FUNDOS" in flat  # só o que faltou
    w._welcome.close()


def test_status_footer_credits_signing_and_links_privacy(qtbot: QtBot) -> None:
    from polinvest.gui.status_page import about_label

    label = about_label()
    qtbot.addWidget(label)
    text = label.text()
    assert "SignPath Foundation" in text and "PRIVACY.md" in text and "AGPL" in text
    assert label.openExternalLinks()
