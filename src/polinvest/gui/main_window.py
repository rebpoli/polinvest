from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import (
    QComboBox,
    QLabel,
    QListWidget,
    QMainWindow,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QToolBar,
    QWidget,
)

from polinvest import __version__
from polinvest.gui.chart import ChartWindow
from polinvest.gui.data_page import DataPage, Updater, default_updater
from polinvest.gui.market_panel import Fetcher, MarketPanel, default_fetcher
from polinvest.gui.pages import PAGES, InfoPage
from polinvest.market.history import HISTORY
from polinvest.quotes import DEFAULT_PANEL
from polinvest.settings import Settings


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
    ) -> None:
        super().__init__()
        self.settings = settings or Settings()
        self._persist = persist
        self.setWindowTitle(f"Polinvest {__version__}")
        self.resize(1280, 780)

        self._build_toolbar()

        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(190)
        self.stack = QStackedWidget()
        self.data_page = DataPage(db_path, updater=updater)
        self.data_page.data_changed.connect(self._on_data_changed)
        for spec in PAGES:
            self.nav.addItem(spec.nav)
            self.stack.addWidget(self.data_page if spec.key == "data" else InfoPage(spec))
        self.nav.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.nav.setCurrentRow(0)

        self.market = MarketPanel(
            self.settings.panel_keys or DEFAULT_PANEL,
            enable_yahoo=self.settings.enable_yahoo,
            refresh_seconds=self.settings.refresh_seconds,
            fetcher=fetcher,
            auto_refresh=auto_refresh,
        )
        self.market.yahoo_toggled.connect(self._on_yahoo)
        self.market.open_chart.connect(self.open_chart)
        self.data_page.open_chart.connect(self.open_chart)
        self._db_path = db_path
        self.charts: list[ChartWindow] = []

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.nav)
        splitter.addWidget(self.stack)
        splitter.addWidget(self.market)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([190, 760, 330])
        splitter.setCollapsible(1, False)
        self.setCentralWidget(splitter)

        self._on_data_changed()

    # barra superior ---------------------------------------------------------------------------
    def _build_toolbar(self) -> None:
        bar = QToolBar("Principal")
        bar.setMovable(False)
        self.addToolBar(bar)

        brand = QLabel("  Polinvest  ")
        brand.setStyleSheet("font-weight: 700; font-size: 12pt;")
        bar.addWidget(brand)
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

    def open_chart(self, key: str) -> ChartWindow | None:
        if key not in HISTORY:
            self.statusBar().showMessage(f"Sem histórico disponível para {key}.", 5000)
            return None
        win = ChartWindow(key, enable_yahoo=self.settings.enable_yahoo, db_path=self._db_path)
        win.setStyleSheet(self.styleSheet())
        win.show()
        self.charts = [c for c in self.charts if c.isVisible()] + [win]
        return win

    def _on_data_changed(self) -> None:
        summary = self.data_page.summary()
        self.snapshot_label.setText(summary + "  ")
        self.statusBar().showMessage(
            f"{summary}  ·  Fontes: Banco Central (SGS)  ·  versões congeladas (snapshots) na F1.4"
        )

    # preferências -----------------------------------------------------------------------------
    def _save(self) -> None:
        if self._persist:
            self.settings.save()

    def _on_currency(self, value: str) -> None:
        self.settings.currency = value
        self._save()

    def _on_real(self, checked: bool) -> None:
        self.settings.real_terms = checked
        self._save()

    def _on_yahoo(self, checked: bool) -> None:
        self.settings.enable_yahoo = checked
        self._save()
