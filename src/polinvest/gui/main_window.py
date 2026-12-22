from __future__ import annotations

import contextlib
import html
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QLabel,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polinvest import __version__
from polinvest.data.store import DataStore, default_db_path
from polinvest.gui import icons, workers
from polinvest.gui.chart import ChartWindow
from polinvest.gui.curve import CurveWindow
from polinvest.gui.data_page import DataPage, Updater, default_updater
from polinvest.gui.funds import FundsPage
from polinvest.gui.info_dock import InfoDock
from polinvest.gui.market_panel import Fetcher, MarketPanel, default_fetcher
from polinvest.gui.optimizer_page import OptimizerPage
from polinvest.gui.overview import OverviewPage
from polinvest.gui.pages import PAGES
from polinvest.gui.portfolios_page import PortfoliosPage
from polinvest.gui.profile_page import ProfilePage
from polinvest.gui.simulator import SimulatorPage
from polinvest.gui.status import StatusIndicator
from polinvest.gui.status_page import StatusPage
from polinvest.gui.workspace import ChartWorkspace, Preset
from polinvest.market.history import HISTORY
from polinvest.market.portfolios import FILE_NAME as PORTFOLIOS_FILE
from polinvest.market.portfolios import PortfolioLibrary
from polinvest.market.profile import from_dict as profile_from_dict
from polinvest.market.profile import to_dict as profile_to_dict
from polinvest.quotes import DEFAULT_PANEL
from polinvest.settings import Settings

CATCH_UP_MINUTES = 60  # com o app aberto, verifica a base de hora em hora


class TipFilter(QObject):
    """Bloqueia as dicas em pop-up quando o usuário as desliga na barra "Exibir"."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.enabled = True

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not self.enabled and event.type() == QEvent.Type.ToolTip:
            return True
        return super().eventFilter(watched, event)


_GROUP_ENDS = {"funds", "optimizer"}  # separador na barra depois destas sessões


Seeder = Callable[[DataStore, Callable[[str], None]], object]


def _default_seeder(store: DataStore, say: Callable[[str], None]) -> object:
    from polinvest.data import seed

    return seed.install(store, say)


class MainWindow(QMainWindow):
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        fetcher: Fetcher = default_fetcher,
        auto_refresh: bool = True,
        persist: bool = True,
        db_path: Path | None = None,
        updater: Updater = default_updater,
        seeder: Seeder | None = None,
    ) -> None:
        super().__init__()
        self.settings = settings or Settings()
        self._seeder = seeder or _default_seeder
        self._seed_tried = False
        self._persist = persist
        self.setWindowTitle(f"Polinvest {__version__}")
        self.resize(1280, 780)

        self._db_path = db_path
        self.data_page = DataPage(db_path, updater=updater)
        self.data_page.data_changed.connect(self._on_data_changed)
        self.workspace = ChartWorkspace(
            db_path,
            presets=self.settings.chart_presets,
            enable_yahoo=lambda: self.settings.enable_yahoo,
        )
        self.data_page.update_finished.connect(lambda _m, _f: self.workspace.reload_after_update())
        self.overview = OverviewPage(db_path, enable_yahoo=lambda: self.settings.enable_yahoo)
        self.funds = FundsPage(db_path)
        # provedor opcional Yahoo: o botão fica na sessão Status (e no painel Mercado hoje)
        self.yahoo_action = QAction(icons.icon("refresh"), "Yahoo", self)
        self.yahoo_action.setCheckable(True)
        self.yahoo_action.setChecked(self.settings.enable_yahoo)
        self.yahoo_action.setToolTip(
            icons.tip(
                "Provedor opcional Yahoo",
                "Liga a fonte não oficial (uso pessoal) para EUA, commodities e preços de ETFs. "
                "Ligada por padrão; desligue para usar só as fontes oficiais (decisão D-10).",
            )
        )
        self.status_page = StatusPage(self.data_page, db_path, self.yahoo_action)
        # MVP: Simulador (F2), Perfil (F3) e Otimizador (F4). Perfil → Otimizador → Simulador.
        lib_dir = (db_path or default_db_path()).parent  # carteiras ao lado da base
        self.portfolios = PortfoliosPage(
            db_path, library=PortfolioLibrary(lib_dir / PORTFOLIOS_FILE)
        )
        self.simulator = SimulatorPage(db_path)
        self.simulator.set_library(lambda: list(self.portfolios.library.items))
        self.portfolios.simulate.connect(self._simulate_current)
        self.simulator.manage_portfolios.connect(lambda: self.set_session("portfolios"))
        self.simulator.edit_portfolio.connect(self._edit_portfolio)
        self.portfolios.library_changed.connect(self.simulator.refresh_from_library)
        self.profile = ProfilePage(db_path)
        self.optimizer = OptimizerPage(db_path)
        self.profile.bands_changed.connect(self.optimizer.set_bands)
        self.optimizer.send_to_simulator.connect(self._optimized_to_simulator)
        self.optimizer.approved.connect(self._approve_portfolio)
        self.optimizer.set_library(self.portfolios.library)
        self.optimizer.save_subset.connect(self.portfolios.save_subset)
        self.portfolios.library_changed.connect(self.optimizer.refresh_universes)
        self.portfolios.optimize_universe.connect(self._optimize_universe)
        self.portfolios.optimize_portfolio.connect(self._optimize_portfolio)
        for page in (self.portfolios, self.simulator, self.profile, self.optimizer):
            page.set_enable_yahoo(self.settings.enable_yahoo)
        self.optimizer.set_bands(self.profile.current_bands())
        self.funds.reg_running.connect(self.status_page.set_reg_running)
        self.status_page.reg_btn.clicked.connect(self.funds.toggle_regulations)
        pages = {p.key: p for p in PAGES}
        # sessões (barra superior): o que aparece na área principal
        self.sessions: list[tuple[str, str, QWidget]] = [
            # explorar o mercado
            ("overview", "Overview", self.overview),
            ("chart", "Gráfico", self.workspace),
            ("funds", "Fundos", self.funds),
            # montar a carteira
            ("profile", pages["profile"].nav, self.profile),
            ("portfolios", "Carteiras", self.portfolios),
            ("simulator", pages["simulator"].nav, self.simulator),
            ("optimizer", pages["optimizer"].nav, self.optimizer),
            # a base de dados
            ("status", "Status", self.status_page),
        ]  # "Minha carteira" (acompanhamento) fica para depois
        self.stack = QStackedWidget()
        wide = (self.portfolios, self.simulator, self.profile, self.optimizer)
        for _key, _label, widget in self.sessions:
            # telas largas rolam na horizontal em vez de alargar a janela (painéis laterais abertos)
            _relax_widths(widget)  # nenhuma sessão deve alargar a janela além da tela
            self.stack.addWidget(_scrolling(widget) if widget in wide else widget)
        # a largura mínima vale só para a sessão visível (senão a mais larga trava a janela toda)
        self.stack.currentChanged.connect(self._fit_stack)
        self._build_toolbar()

        self.market = MarketPanel(
            self.settings.panel_keys or DEFAULT_PANEL,
            enable_yahoo=self.settings.enable_yahoo,
            refresh_seconds=self.settings.refresh_seconds,
            fetcher=fetcher,
            auto_refresh=auto_refresh,
            favorites=self.settings.market_favorites,
            only_favorites=self.settings.market_only_favorites,
        )
        self.market.favorites_changed.connect(self._on_favorites)
        self.market.only_favorites_changed.connect(self._on_only_favorites)
        self.market.yahoo_toggled.connect(self._on_yahoo)
        self.market.open_chart.connect(self.open_chart)
        self.market.open_curve.connect(self.open_curve)
        self.data_page.open_chart.connect(self.open_chart)
        self.charts: list[QWidget] = []
        self._b3_tickers: set[str] = set()

        self.info = InfoDock(db_path, self)
        self.optimizer.details.connect(self.info.show_html)
        self.simulator.details.connect(self.info.show_html)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.info)

        workers.activity().log_file = (db_path or default_db_path()).parent / "atividades.log"
        self.data_page.focused.connect(self.info.show_key)
        self._tip_filter = TipFilter(self)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self._tip_filter)

        self.market.add_to_chart.connect(self.add_to_chart)
        self.workspace.focused.connect(self.info.show_key)
        self.workspace.open_detail.connect(self.open_chart)
        self.workspace.presets_changed.connect(self._on_presets)
        self.overview.open_in_chart.connect(self.add_to_chart)
        self.funds.focused.connect(self.info.show_key)
        self.funds.fund_changed.connect(lambda k: self.info.show_key(k, force=True))
        self.funds.add_to_chart.connect(self._add_fund)
        self.funds.remove_from_chart.connect(self.workspace.remove_key)
        self.funds.update_requested.connect(self._scoped_update)
        self.funds.message.connect(lambda m: self.statusBar().showMessage(m, 4000))
        self.indicator = StatusIndicator()
        self.statusBar().addPermanentWidget(self.indicator)
        self.indicator.clicked.connect(self.show_status)
        self.data_page.update_running.connect(self.indicator.set_updating)
        self.data_page.store_busy.connect(self.indicator.set_store_busy)
        self.data_page.update_progress.connect(self.indicator.set_step)
        self.data_page.update_finished.connect(
            lambda m, f: self.indicator.update_finished(m, failed=f)
        )
        self.market.busy_changed.connect(
            lambda b: self.indicator.set_quotes(b, self.market.updated_at, self.market.available)
        )
        self.market.busy_changed.connect(
            lambda b: (
                None
                if b
                else self.status_page.set_quotes(self.market.updated_at, self.market.available)
            )
        )
        self.data_page.update_running.connect(self.funds.set_updating)
        self.data_page.update_progress.connect(self.funds.show_progress)
        self.workspace.keys_changed.connect(self.funds.set_active)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.stack)
        splitter.addWidget(self.market)
        splitter.setStretchFactor(0, 1)
        splitter.setSizes([1000, 320])
        splitter.setCollapsible(0, False)
        # aviso da carga inicial: o que só funciona por inteiro depois dela
        self.load_banner = QLabel()
        self.load_banner.setObjectName("loadBanner")
        self.load_banner.setWordWrap(True)
        self.load_banner.setStyleSheet(
            "QLabel#loadBanner { background: #4a3a12; color: #f3d48a; padding: 6px 10px; "
            "border-bottom: 1px solid #6b5418; }"
        )
        self.load_banner.hide()
        central = QWidget()
        cl = QVBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(self.load_banner)
        cl.addWidget(splitter, 1)
        self.setCentralWidget(central)

        self._build_view_bar()
        self._on_data_changed()
        self.set_advanced(self.settings.advanced)
        known = {k for k, _l, _w in self.sessions}
        if self.settings.session == "data":  # a antiga sessão Dados agora faz parte de Status
            self.settings.session = "status"
        self.restore_view_state(self.settings.view_state)
        self._apply_basis()  # moeda e nominal/real globais (também sem estado salvo)
        self.set_session(self.settings.session if self.settings.session in known else "chart")
        if auto_refresh and self.settings.auto_update:
            # ao abrir e de hora em hora: atualiza em segundo plano o que estiver desatualizado
            QTimer.singleShot(1500, self._auto_update)
            self._catch_up_timer = QTimer(self)
            self._catch_up_timer.timeout.connect(self._auto_update)
            self._catch_up_timer.start(CATCH_UP_MINUTES * 60_000)

    # barra superior ---------------------------------------------------------------------------
    def _build_toolbar(self) -> None:
        bar = QToolBar("Principal")
        bar.setObjectName("mainBar")
        bar.setMovable(False)
        self.addToolBar(bar)

        self.brand = QToolButton()
        self.brand.setText("Polinvest")
        self.brand.setAutoRaise(True)
        self.brand.setCursor(Qt.CursorShape.PointingHandCursor)
        self.brand.setStyleSheet("font-weight: 700; font-size: 12pt; padding: 2px 10px;")
        self.brand.setToolTip(
            icons.tip(
                "Recarregar o Polinvest",
                "Fecha e abre o app de novo, já com o código e os dados mais recentes. "
                "Sessão, painéis e presets ficam como estão.",
            )
        )
        self.brand.clicked.connect(self.reload_app)
        bar.addWidget(self.brand)
        bar.addSeparator()

        self.session_actions: dict[str, QAction] = {}
        sgroup = QActionGroup(self)
        for key, label, _w in self.sessions:
            act = bar.addAction(label)
            act.setCheckable(True)
            sgroup.addAction(act)
            act.triggered.connect(lambda _c=False, k=key: self.set_session(k))
            self.session_actions[key] = act
            btn = bar.widgetForAction(act)
            if btn is not None:
                btn.setObjectName("sessionButton")
            if key in _GROUP_ENDS:
                bar.addSeparator()
        bar.addSeparator()

        bar.addWidget(QLabel("Moeda:"))
        self.currency = QComboBox()
        self.currency.addItems(["BRL", "USD"])
        self.currency.setCurrentText(self.settings.currency)
        self.currency.currentTextChanged.connect(self._on_currency)
        bar.addWidget(self.currency)

        group = QActionGroup(self)
        self.nominal_action = bar.addAction("Nominal")
        self.real_action = bar.addAction("Real (descontada a inflação)")
        for act in (self.nominal_action, self.real_action):
            act.setCheckable(True)
            group.addAction(act)
        (self.real_action if self.settings.real_terms else self.nominal_action).setChecked(True)
        self.real_action.toggled.connect(self._on_real)

        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        bar.addWidget(spacer)
        self.snapshot_label = QLabel("")
        self.snapshot_label.setObjectName("muted")
        bar.addWidget(self.snapshot_label)
        self.advanced_action = QAction(icons.icon("gear"), "", self)
        self.advanced_action.setCheckable(True)
        self.advanced_action.setChecked(self.settings.advanced)
        self.advanced_action.setToolTip(
            icons.tip(
                "Modo avançado",
                "Mostra séries técnicas, como as curvas de prazo constante (BR10Y_CM e similares), "
                "nas abas do gráfico e em Status → Séries da base.",
            )
        )
        self.advanced_action.toggled.connect(self.set_advanced)
        bar.addAction(self.advanced_action)

    def _build_view_bar(self) -> None:
        """Barra "Exibir": liga/desliga painéis e ajudas da janela principal."""
        self.addToolBarBreak()
        bar = QToolBar("Exibir")
        bar.setObjectName("viewBar")
        bar.setMovable(False)
        bar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(bar)
        bar.addWidget(QLabel("  Exibir: "))

        def toggle(text: str, icon: str, title: str, body: str, checked: bool) -> QAction:
            act = QAction(icons.icon(icon), text, self)
            act.setCheckable(True)
            act.setChecked(checked)
            act.setToolTip(icons.tip(title, body))
            bar.addAction(act)
            return act

        self.market_action = toggle(
            "Mercado hoje", "chart", "Painel 'Mercado hoje'",
            "Mostra ou esconde a coluna de cotações do dia à direita (continua se atualizando em segundo plano).",
            self.settings.show_market,
        )  # fmt: skip
        self.info_action = toggle(
            "Sobre", "flag", "Painel de descrição",
            "Explica o ticker ou a série em foco: o que é, como ler, cuidados e números do histórico. "
            "Pode ser solto como janela à parte.",
            self.settings.show_info,
        )  # fmt: skip
        self.market_action.toggled.connect(self._on_show_market)
        self.info_action.toggled.connect(self._on_show_info)
        self.info.visibilityChanged.connect(self._info_visibility)
        self.yahoo_action.toggled.connect(self.market.yahoo_box.setChecked)
        self.market.yahoo_toggled.connect(self._sync_yahoo_action)
        self._on_show_market(self.settings.show_market)
        self._on_show_info(self.settings.show_info)
        self._on_show_tips(True)  # dicas sempre ligadas (o botão saiu da barra)
        self._load_tickers()

    def _on_show_market(self, shown: bool) -> None:
        self.market.setVisible(shown)
        self.settings.show_market = shown
        self._save()

    def _on_show_info(self, shown: bool) -> None:
        self.info.setVisible(shown)
        self.settings.show_info = shown
        self._save()

    def _fit_stack(self, index: int) -> None:
        ignored = QSizePolicy.Policy.Ignored
        for i in range(self.stack.count()):
            page = self.stack.widget(i)
            if page is None:
                continue
            if i == index:
                page.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
            else:
                page.setSizePolicy(ignored, ignored)
        self.stack.adjustSize()

    def _info_visibility(self, visible: bool) -> None:
        # fechado pelo "x" do próprio painel (sem minimizar a janela): reflete na barra
        if (
            not visible
            and not self.isMinimized()
            and self.isVisible()
            and self.info_action.isChecked()
        ):
            self.info_action.setChecked(False)

    def _on_show_tips(self, shown: bool) -> None:
        self._tip_filter.enabled = shown
        self.settings.show_tips = shown
        self._save()

    def _sync_yahoo_action(self, checked: bool) -> None:
        if self.yahoo_action.isChecked() != checked:
            self.yahoo_action.setChecked(checked)

    def _load_tickers(self) -> None:
        try:
            with DataStore(self._db_path, wait_seconds=0) as store:
                tickers = store.b3_tickers(date.today() - timedelta(days=730))
        except Exception:
            return
        self._b3_tickers = set(tickers)
        self.workspace.browser.set_tickers(sorted(self._b3_tickers))

    def show_status(self) -> None:
        """Clique no sinalizador da barra de status: sessão Status, aba Atividades."""
        self.set_session("status")
        self.status_page.tabs.setCurrentIndex(0)

    def set_session(self, key: str) -> None:
        key = "status" if key == "data" else key  # nome antigo
        if key not in self.session_actions:  # sessão que saiu (ex.: Sintéticos e futuros)
            key = "overview"
        idx = next(i for i, (k, _l, _w) in enumerate(self.sessions) if k == key)
        self.stack.setCurrentIndex(idx)
        self.session_actions[key].setChecked(True)
        self.market.set_add_mode(key == "chart", set(HISTORY) | self._b3_tickers)
        if key == "overview" and self.overview.data is None:
            self.overview.refresh()
        if key == "funds":
            self.funds.ensure_loaded()
        if self.settings.session != key:
            self.settings.session = key
            self._save()

    @property
    def session(self) -> str:
        return self.sessions[self.stack.currentIndex()][0]

    def add_to_chart(self, key: str) -> None:
        """Adiciona ao gráfico da sessão Gráfico (e vai para ela)."""
        if self.session != "chart":
            self.set_session("chart")
        self.workspace.add_key(key)

    def _scoped_update(self, ids: list[str]) -> None:
        if not self.data_page.start_update(ids):
            self.statusBar().showMessage(
                "Já há uma atualização em andamento (veja a sessão Status).", 5000
            )

    def _add_fund(self, key: str) -> None:
        """+ na tela Fundos: adiciona ao gráfico sem sair da tela (dá para escolher vários)."""
        self.workspace.add_key(key)
        self.statusBar().showMessage(
            f"Adicionado ao gráfico: {self.workspace.items[key].label if key in self.workspace.items else key}"
            " (sessão Gráfico)",
            4000,
        )

    def set_advanced(self, on: bool) -> None:
        if self.advanced_action.isChecked() != on:
            self.advanced_action.setChecked(on)
        self.data_page.set_advanced(on)
        self.workspace.browser.set_advanced(on)
        if self.settings.advanced != on:
            self.settings.advanced = on
            self._save()

    def _on_presets(self, presets: list[dict[str, object]]) -> None:
        self.settings.chart_presets = presets
        self._save()

    def open_chart(self, key: str) -> ChartWindow | None:
        self.info.show_key(key)
        if key not in HISTORY and key not in self._b3_tickers:
            self.statusBar().showMessage(f"Sem histórico disponível para {key}.", 5000)
            return None
        win = ChartWindow(key, enable_yahoo=self.settings.enable_yahoo, db_path=self._db_path)
        win.setStyleSheet(self.styleSheet())
        win.yahoo_requested.connect(lambda: self.market.yahoo_box.setChecked(True))
        win.activated.connect(self.info.show_key)
        win.show()
        self.charts = [c for c in self.charts if c.isVisible()] + [win]
        return win

    def open_curve(self) -> CurveWindow:
        self.info.show_key("CURVA")
        win = CurveWindow(db_path=self._db_path)
        win.setStyleSheet(self.styleSheet())
        win.show()
        self.charts = [c for c in self.charts if c.isVisible()] + [win]
        return win

    def _auto_update(self) -> None:
        """Mesmo comportamento sempre (ao abrir, de hora em hora, na primeira execução): verifica
        o que está desatualizado e atualiza só isso, do mais leve ao mais pesado. A primeira
        execução e uma carga interrompida são só casos de "muita coisa desatualizada"."""
        if not self.data_page.update_btn.isEnabled() or getattr(self, "_stages", None):
            return  # já há uma atualização rodando
        from polinvest.data import freshness

        try:
            with DataStore(self._db_path, wait_seconds=0) as store:
                plan = freshness.plan(store)
        except Exception as exc:  # base ocupada por outro processo etc.: tenta na próxima vez
            self.statusBar().showMessage(f"Verificação da base adiada: {exc}")
            return
        if not plan.groups:
            return
        if plan.needs_seed and not self._seed_tried:
            # B3/CVM incompletos (1ª execução, carga interrompida): baixa a base pronta (um
            # arquivo) e depois atualiza só o que mudou; o que já está na base local fica
            self._seed_tried = True
            if plan.empty:
                self._welcome_dialog()
            self._install_seed()
            return
        self._stages = list(plan.groups)
        self._incomplete = set(plan.incomplete)
        self.data_page.update_finished.connect(self._next_stage)
        self._next_stage("", False)

    def _install_seed(self) -> None:
        db_path, seeder = self._db_path, self._seeder
        self.load_banner.setText(
            "<b>Baixando a base de dados pronta (~300 MB)…</b> Aguarde para usar ações, ETFs, "
            "FIIs e fundos. Índices, juros e câmbio os gráficos buscam sozinhos na hora."
        )
        self.load_banner.show()
        self.data_page.update_btn.setEnabled(False)  # uma carga por vez

        def task(progress: Callable[[str], None]) -> object:
            with DataStore(db_path) as store:
                return seeder(store, progress)

        def finished(ok: bool, message: str = "") -> None:
            self.data_page.update_btn.setEnabled(True)
            self.load_banner.hide()
            if not ok:
                self.statusBar().showMessage(
                    f"Base pronta indisponível ({message}); baixando das fontes oficiais…"
                )
            self.data_page.reload()
            self.workspace.reload_after_update()
            self._auto_update()  # agora: só o que mudou desde a base pronta (ou tudo, se falhou)

        job = workers.Job(task, "baixando a base de dados pronta")
        job.signals.progress.connect(lambda m: self.statusBar().showMessage(m))
        job.signals.progress.connect(self.indicator.set_step)
        job.signals.done.connect(lambda _r: finished(True))
        job.signals.failed.connect(lambda m: finished(False, m))
        workers.start(job)

    def _welcome_dialog(self) -> None:
        box = QMessageBox(self)
        box.setWindowTitle("Bem-vindo ao Polinvest")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(
            "<b>Primeira execução: carregando a base de dados histórica.</b><br><br>"
            "O app baixa uma base pronta (~300 MB, montada toda semana a partir das fontes "
            "públicas: Banco Central, Tesouro, B3, CVM, ANBIMA) e depois atualiza só o que mudou "
            "desde então. Tudo fica no seu computador.<br><br>"
            "Leva poucos minutos, conforme a conexão. Pode usar o app enquanto isso: os gráficos "
            "buscam na hora o que faltar e as telas se atualizam ao fim. Se a base pronta não "
            "estiver disponível, o app baixa direto das fontes (mais demorado). O progresso "
            "aparece na barra de baixo e em <b>Status</b>."
        )
        box.setModal(False)
        box.open()
        self._welcome = box

    def _next_stage(self, _msg: str, _failed: bool) -> None:
        stages = getattr(self, "_stages", [])
        if not stages:
            with contextlib.suppress(RuntimeError, TypeError):
                self.data_page.update_finished.disconnect(self._next_stage)
            self.load_banner.hide()
            return
        title, ids = stages[0]
        self._show_load_banner(title, [i for _t, group in stages for i in group])
        if not self.data_page.start_update(ids):
            return  # já havia uma rodando (botão Atualizar): tenta ao fim dela
        stages.pop(0)
        self.statusBar().showMessage(f"Atualizando: {title}…")

    def _show_load_banner(self, title: str, pending: list[str]) -> None:
        """Gráficos buscam sozinhos o que falta; o que vem em arquivos do mercado inteiro
        (cotações da B3, fundos da CVM) e ainda está incompleto só fica pronto ao fim: avisa."""
        missing: set[str] = getattr(self, "_incomplete", set()) & set(pending)
        waits = []
        if "COTAHIST" in missing:
            waits.append("ações, ETFs e FIIs (cotações da B3)")
        if "FUNDOS" in missing:
            waits.append("a aba Fundos e os fundos nas carteiras (CVM)")
        if not waits:
            self.load_banner.hide()  # atualização rotineira: só a barra de baixo
            return
        self.load_banner.setText(
            f"<b>Carregando a base: {html.escape(title)}…</b> Aguarde para usar "
            + " e ".join(waits)
            + ": vêm em arquivos do mercado inteiro e só ficam completos ao fim da carga "
            "(Simulador e Otimizador dependem deles). Índices, juros e câmbio os gráficos "
            "buscam sozinhos na hora."
        )
        self.load_banner.show()

    def _on_data_changed(self) -> None:
        summary = self.data_page.summary()
        self.snapshot_label.setText(summary + "  ")
        self.statusBar().showMessage(
            f"{summary}  ·  Fontes: Banco Central, B3, ANBIMA, Tesouro Direto, CVM"
        )
        filled = [st.last_date for st in self.data_page._statuses if st.last_date]
        self.indicator.set_data(
            f"{max(filled):%d/%m/%Y}" if filled else "", self.data_page.last_dates()
        )
        if self.funds._loaded_once:  # tela Fundos já aberta: recarrega com os dados novos
            self.funds.refresh()

    # preferências -----------------------------------------------------------------------------
    restart_requested = False

    # estado da tela (reabre como foi deixado) -------------------------------------------------
    def capture_view_state(self) -> dict[str, object]:
        chart = self.workspace.current_preset("_atual").__dict__.copy()
        return {
            "geometry": bytes(self.saveGeometry().toBase64().data()).decode(),
            "docks": bytes(self.saveState().toBase64().data()).decode(),
            "chart": chart,
            "funds": self.funds.view_state(),
            "info_key": self.info.key or "",
            "profile": profile_to_dict(self.profile.current_bands()),
        }

    def restore_view_state(self, state: dict[str, object]) -> None:
        if not state:
            return
        for key, apply in (("geometry", self.restoreGeometry), ("docks", self.restoreState)):
            raw = state.get(key)
            if isinstance(raw, str) and raw:
                apply(QByteArray.fromBase64(raw.encode()))
        chart = state.get("chart")
        if isinstance(chart, dict) and chart.get("keys"):
            self.workspace.apply_preset(Preset.from_dict(chart))
        funds = state.get("funds")
        if isinstance(funds, dict):
            self.funds.restore_view(funds)
        bands = state.get("profile")
        if isinstance(bands, dict):
            with contextlib.suppress(KeyError, TypeError, ValueError):  # versão antiga: padrão
                self.profile.set_bands(profile_from_dict(bands))
        self._apply_basis()  # moeda e nominal/real globais valem sobre o perfil salvo
        self.optimizer.set_bands(self.profile.current_bands())
        info_key = state.get("info_key")
        if isinstance(info_key, str) and info_key:
            self.info.show_key(info_key)

    def save_view_state(self) -> None:
        self.settings.view_state = self.capture_view_state()
        self._save()

    def closeEvent(self, event: QCloseEvent) -> None:
        self.save_view_state()
        super().closeEvent(event)

    def reload_app(self) -> None:
        """Pede ao app para reiniciar (app.main reabre o processo depois que o Qt fecha)."""
        if self.data_page.updating:
            answer = QMessageBox.question(
                self,
                "Recarregar o Polinvest",
                "Há uma atualização da base em andamento. Recarregar agora interrompe o download "
                "(o que já foi gravado fica). Recarregar mesmo assim?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.save_view_state()
        self.restart_requested = True
        self.statusBar().showMessage("Recarregando o Polinvest…")
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _save(self) -> None:
        if self._persist:
            self.settings.save()

    def _on_currency(self, value: str) -> None:
        self.settings.currency = value
        self._apply_basis()
        self._save()

    def _on_real(self, checked: bool) -> None:
        self.settings.real_terms = checked
        self._apply_basis()
        self._save()

    def _apply_basis(self) -> None:
        """Moeda e nominal/real são globais: valem para Perfil, Otimizador e Simulador."""
        cur, real = self.settings.currency, self.settings.real_terms
        self.simulator.set_basis(cur, real)
        self.profile.set_currency(cur)
        self.profile.set_real(real)

    def _on_yahoo(self, checked: bool) -> None:
        self.settings.enable_yahoo = checked
        for page in (self.portfolios, self.simulator, self.profile, self.optimizer):
            page.set_enable_yahoo(checked)
        self._save()

    def _on_favorites(self, keys: list[str]) -> None:
        self.settings.market_favorites = list(keys)
        self._save()

    def _on_only_favorites(self, on: bool) -> None:
        self.settings.market_only_favorites = on
        self._save()

    def _edit_portfolio(self, pid: str) -> None:
        """Simulador → Carteiras: abre a carteira para editar."""
        self.portfolios.select(pid)
        self.set_session("portfolios")

    def _approve_portfolio(
        self, weights: dict[str, float], name: str, notes: str, universe_id: str
    ) -> None:
        """Otimizador → carteiras do universo, sem sair da revisão das candidatas."""
        self.portfolios.add_approved(
            weights, name, notes, universe_id, self.optimizer.asset_labels(list(weights))
        )

    def _optimize_universe(self, universe_id: str) -> None:
        """Carteiras → Otimizador com o universo escolhido."""
        self.optimizer.refresh_universes()
        self.optimizer.select_universe(universe_id)
        self.set_session("optimizer")

    def _optimize_portfolio(self, portfolio_id: str) -> None:
        """Carteiras → Otimizador realocando os pesos de uma carteira."""
        self.optimizer.refresh_universes()
        self.optimizer.select_portfolio(portfolio_id)
        self.set_session("optimizer")

    def _simulate_current(self, _weights: dict[str, float], _name: str) -> None:
        """Carteiras → Simulador: a carteira em edição (já salva) entra na simulação."""
        p = self.portfolios.current
        if p is not None:
            self.simulator.show_portfolio(p.id)
            self.set_session("simulator")

    def _optimized_to_simulator(self, weights: dict[str, float], name: str) -> None:
        """Otimizador → Simulador: o Simulador só usa carteiras da sessão Carteiras, então a
        candidata é guardada lá (no universo do otimizador) antes de ir para a simulação."""
        p = self.portfolios.add_approved(
            weights,
            name,
            "Levada do Otimizador ao Simulador.",
            self.optimizer.universe_id,
            self.optimizer.asset_labels(list(weights)),
        )
        self.simulator.show_portfolio(p.id)
        self.set_session("simulator")


def _relax_widths(page: QWidget) -> None:
    """Tira as larguras mínimas "acidentais" que empurram a janela para fora da tela: textos
    longos passam a quebrar linha e caixas de seleção não exigem caber o item mais longo (a
    lista aberta mostra tudo)."""
    for label in page.findChildren(QLabel):
        if not label.wordWrap() and len(label.text()) > 40:
            label.setWordWrap(True)
    for combo in page.findChildren(QComboBox):
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(8)
        combo.view().setMinimumWidth(combo.view().sizeHintForColumn(0) + 24)


class _HScroll(QScrollArea):
    """Rola só na horizontal (tela estreita): a sessão tem sempre a altura da área visível.
    O QScrollArea comum calcula a altura por heightForWidth e, com textos que quebram linha,
    esticava a sessão para baixo depois de preenchida (barra vertical ou parte cortada)."""

    def __init__(self, page: QWidget) -> None:
        super().__init__()
        self.setWidgetResizable(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidget(page)
        page.installEventFilter(self)

    def _fit(self) -> None:
        page = self.widget()
        if page is None:
            return
        vp = self.viewport().size()
        page.resize(max(vp.width(), page.minimumSizeHint().width()), vp.height())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self.widget() and event.type() == QEvent.Type.LayoutRequest:
            QTimer.singleShot(0, self._fit)
        return super().eventFilter(obj, event)


def _scrolling(page: QWidget) -> QScrollArea:
    return _HScroll(page)
