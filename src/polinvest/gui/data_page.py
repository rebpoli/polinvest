"""Tela "Dados": cobertura e qualidade da base local, atualização e gráfico das séries."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from polinvest.data.catalog import SERIES
from polinvest.data.store import DataStore, DataStoreBusy, SeriesStatus
from polinvest.data.transforms import accumulate, epoch_seconds
from polinvest.data.update import UpdateResult, update_all
from polinvest.gui import icons, plotkit, theme, workers

SERIES_COLORS = [
    theme.ACCENT,
    "#f0b429",
    "#98c379",
    "#e06c75",
    "#c678dd",
    "#56b6c2",
    "#d19a66",
    "#be5046",
]
COLUMNS = ["Série", "Nome", "Fonte", "Unidade", "Início", "Fim", "Obs.", "Qualidade"]

Updater = Callable[[DataStore, Callable[[str], None]], list[UpdateResult]]


def default_updater(store: DataStore, progress: Callable[[str], None]) -> list[UpdateResult]:
    return update_all(store, progress=progress)


# séries da base que têm visualizador (chave do HISTORY)
CHART_KEYS = {"CDI": "CDI", "PTAX_USD": "USDBRL", "SELIC_META": "SELIC", "IPCA": "IPCA12"}


class DataPage(QWidget):
    data_changed = Signal()
    open_chart = Signal(str)
    focused = Signal(str)  # série em foco (painel de descrição)

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        updater: Updater = default_updater,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._db_path = db_path
        self._updater = updater
        self._statuses: list[SeriesStatus] = []

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 12)

        title = QLabel("Base de dados local")
        title.setObjectName("pageTitle")
        lay.addWidget(title)

        bar = QHBoxLayout()
        self.update_btn = icons.button(
            "Atualizar dados",
            "refresh",
            "Atualizar a base local",
            "Baixa das fontes oficiais só o que falta (e revisa os últimos 30 dias), valida e "
            "guarda uma cópia do arquivo original. Roda em segundo plano.",
            "O primeiro download completo leva alguns minutos.",
        )
        self.update_btn.clicked.connect(self.start_update)
        self.progress = QLabel("")
        self.progress.setObjectName("muted")
        bar.addWidget(self.update_btn)
        bar.addWidget(self.progress, 1)
        lay.addLayout(bar)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self.plot_selected)
        self.table.cellDoubleClicked.connect(self._on_double_click)
        self.table.setToolTip(
            icons.tip(
                "Séries da base local",
                "<b>Clique</b>: mostra a série no gráfico.<br><b>Ctrl+clique</b>: adiciona ou remove "
                "séries para comparar.<br><b>Shift+clique</b>: seleciona um intervalo de linhas.<br>"
                "<b>Duplo clique</b>: abre o visualizador completo (candles, médias, referências).",
            )
        )

        plot_box = QWidget()
        plot_lay = QVBoxLayout(plot_box)
        plot_lay.setContentsMargins(0, 6, 0, 0)
        opts = QHBoxLayout()
        self.plot_title = QLabel("Selecione uma série (Ctrl+clique para comparar várias)")
        self.accum_box = icons.toggle(
            "Acumulado",
            "accum",
            "Acumular taxas",
            "Transforma taxas por período (CDI diário, IPCA mensal…) num número-índice "
            "acumulado, que mostra quanto R$ 100 teriam virado. Desligado, mostra a taxa de cada período.",
            checked=True,
        )
        self.log_box = icons.toggle(
            "Log",
            "log",
            "Escala logarítmica",
            "Distâncias iguais no eixo vertical = variações percentuais iguais. Essencial para "
            "séries longas ou com inflação alta.",
            checked=True,
        )
        self.since_real = icons.toggle(
            "Plano Real",
            "flag",
            "Só desde o Plano Real (07/1994)",
            "Ignora dados anteriores a 01/07/1994: moedas antigas (cruzeiro, cruzado…) e "
            "hiperinflação distorcem gráficos e comparações.",
            checked=True,
        )
        for box in (self.accum_box, self.log_box, self.since_real):
            box.toggled.connect(self.plot_selected)
        self.base = plotkit.BaseSelector(plotkit.BASE_PERIOD)
        self.base.changed.connect(self.plot_selected)
        self.periods = plotkit.PeriodBar("Máx")
        self.periods.changed.connect(self.plot_selected)
        opts.addWidget(self.plot_title, 1)
        opts.addWidget(self.since_real)
        opts.addWidget(self.accum_box)
        opts.addWidget(self.log_box)
        plot_lay.addLayout(opts)
        opts2 = QHBoxLayout()
        opts2.addWidget(self.base)
        opts2.addStretch(1)
        opts2.addWidget(self.periods)
        self.detach_btn = icons.button(
            "Destacar",
            "detach",
            "Abrir o gráfico numa janela separada",
            "Move o gráfico para uma janela própria, que pode ser maximizada ou levada para "
            "outro monitor. A seleção de séries continua sendo feita nesta tabela.",
            "Feche a janela (ou clique em Recolocar) para devolvê-lo.",
        )
        self.detach_btn.clicked.connect(self.toggle_detach)
        opts2.addSpacing(10)
        opts2.addWidget(self.detach_btn)
        plot_lay.addLayout(opts2)

        pg.setConfigOptions(antialias=True, background="#16191d", foreground="#c9d1d9")
        self.plot = pg.PlotWidget(axisItems=plotkit.new_plot_item())
        self.plot.showGrid(x=True, y=True, alpha=0.15)
        self.legend = self.plot.addLegend(offset=(10, 10))
        self.plot.hideAxis("bottom")  # sem série selecionada, não mostra eixo vazio
        self.plot.hideAxis("left")
        plot_lay.addWidget(self.plot)
        self.readout = QLabel(" ")
        plot_lay.addWidget(self.readout)
        self.cross = plotkit.Crosshair(self.plot.getPlotItem(), self.readout)
        self.source_note = QLabel("")
        self.source_note.setObjectName("muted")
        self.source_note.setWordWrap(True)
        plot_lay.addWidget(self.source_note)

        self.plot_box = plot_box
        self.detached: DetachedWindow | None = None
        split = QSplitter(Qt.Orientation.Vertical)
        self.split = split
        split.addWidget(self.table)
        split.addWidget(plot_box)
        split.setSizes([260, 420])
        lay.addWidget(split, 1)

        self.reload()

    # dados ----------------------------------------------------------------------------------
    def _store(self) -> DataStore:
        return DataStore(self._db_path)

    def reload(self) -> None:
        try:
            with self._store() as store:
                self._statuses = store.status()
        except DataStoreBusy as exc:
            # outro processo atualizando: não trava o app; tenta de novo em alguns segundos
            self.progress.setText(f"{exc}. Nova tentativa em 10 s…")
            QTimer.singleShot(10_000, self.reload)
            return
        self.table.setRowCount(len(self._statuses))
        for r, st in enumerate(self._statuses):
            quality = (
                "ok"
                if not (st.errors or st.warnings)
                else f"{st.errors} erros, {st.warnings} avisos"
            )
            cells = [
                st.series_id,
                st.name,
                st.source,
                st.unit,
                f"{st.first_date:%d/%m/%Y}" if st.first_date else "—",
                f"{st.last_date:%d/%m/%Y}" if st.last_date else "—",
                f"{st.n_obs:,}".replace(",", "."),
                quality,
            ]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c == 7 and st.errors:
                    item.setForeground(pg.mkColor(theme.DOWN))
                self.table.setItem(r, c, item)
        if not self._statuses:
            self.progress.setText(
                'Base vazia. Clique em "Atualizar dados" (o primeiro download leva alguns minutos).'
            )
        self.data_changed.emit()

    def summary(self) -> str:
        filled = [s for s in self._statuses if s.n_obs]
        if not filled:
            return "Base local: vazia"
        last = max(s.last_date for s in filled if s.last_date)
        return f"Base local: {len(filled)} séries · até {last:%d/%m/%Y}"

    # atualização ----------------------------------------------------------------------------
    def start_update(self) -> None:
        self.update_btn.setEnabled(False)
        self.progress.setText("iniciando…")
        db_path, updater = self._db_path, self._updater

        def task(progress: Callable[[str], None]) -> list[UpdateResult]:
            with DataStore(db_path) as store:
                return updater(store, progress)

        job = workers.Job(task)
        job.signals.progress.connect(self.progress.setText)
        job.signals.done.connect(self._update_done)
        job.signals.failed.connect(self._update_failed)
        workers.start(job)

    def _update_done(self, results: object) -> None:
        assert isinstance(results, list)
        failed = [r for r in results if r.failure]
        new = sum(r.new_rows for r in results)
        msg = (
            f"Concluído: {len(results) - len(failed)} séries atualizadas, +{new} observações novas"
        )
        if failed:
            msg += f"; falha em {', '.join(r.series_id for r in failed)}"
        self.progress.setText(msg)
        self.update_btn.setEnabled(True)
        self.reload()

    def _update_failed(self, message: str) -> None:
        self.progress.setText(f"Falha na atualização: {message}")
        self.update_btn.setEnabled(True)

    def _on_double_click(self, row: int, _col: int) -> None:
        item = self.table.item(row, 0)
        if item and item.text() in CHART_KEYS:
            self.open_chart.emit(CHART_KEYS[item.text()])

    # janela destacada ------------------------------------------------------------------------
    def toggle_detach(self) -> None:
        if self.detached is None:
            self.detached = DetachedWindow(self)
            self.detached.setStyleSheet(self.window().styleSheet())
            self.detached.take(self.plot_box)
            self.detach_btn.setText("Recolocar")
            icons.decorate(
                self.detach_btn,
                "attach",
                "Recolocar o gráfico",
                "Devolve o gráfico para a tela Dados e fecha a janela separada.",
            )
            self.detached.show()
        else:
            self.detached.close()

    def _reattach(self) -> None:
        self.split.addWidget(self.plot_box)
        self.plot_box.show()
        self.split.setSizes([260, 420])
        self.detach_btn.setText("Destacar")
        icons.decorate(
            self.detach_btn,
            "detach",
            "Abrir o gráfico numa janela separada",
            "Move o gráfico para uma janela própria, que pode ser maximizada ou levada "
            "para outro monitor.",
        )
        self.detached = None

    # gráfico --------------------------------------------------------------------------------
    def selected_ids(self) -> list[str]:
        rows = sorted(i.row() for i in self.table.selectionModel().selectedRows())
        out = []
        for r in rows:
            item = self.table.item(r, 0)
            if item and item.text() in SERIES:
                out.append(item.text())
        return out

    def selected_id(self) -> str | None:
        ids = self.selected_ids()
        return ids[0] if ids else None

    def plot_selected(self) -> None:
        ids = self.selected_ids()
        current = self.table.currentRow()
        item = self.table.item(current, 0) if current >= 0 else None
        if item is not None and item.text() in ids:
            self.focused.emit(item.text())
        elif ids:
            self.focused.emit(ids[-1])
        self.plot.clear()
        self.legend.clear()
        self.cross.set_series({})
        self.readout.setText(" ")
        if not ids:
            return
        raw: dict[str, pd.Series] = {}
        with self._store() as store:
            for sid in ids:
                s = store.get_series(sid)
                if self.since_real.isChecked():
                    s = s[s.index >= "1994-07-01"]
                if not s.empty:
                    raw[sid] = s
        if not raw:
            return
        self.accum_box.setEnabled(any(SERIES[k].kind.compounds for k in raw))
        end = max(s.index[-1] for s in raw.values())
        multi = len(raw) > 1
        drawn: dict[str, tuple[pd.Series, str]] = {}
        for color, (sid, s) in zip(SERIES_COLORS, raw.items(), strict=False):
            spec = SERIES[sid]
            accum = self.accum_box.isChecked() and spec.kind.compounds
            if accum:
                s = accumulate(s, base=100.0)
            is_level = accum or spec.kind.name in ("PRICE", "INDEX_LEVEL")
            mode = self.base.mode
            if multi and mode == plotkit.BASE_NONE and is_level:
                mode = plotkit.BASE_PERIOD  # várias séries: precisa de base comum
            full = s
            s = plotkit.clip_period(s, self.periods.days, end)
            if s.empty:
                continue
            if is_level and mode == plotkit.BASE_PERIOD:
                s = s / s.iloc[0] * 100.0
            elif is_level and mode == plotkit.BASE_SERIES:
                s = s / full.iloc[0] * 100.0
            drawn[spec.name if multi else sid] = (s.astype(float), color)
        if not drawn:
            return
        self.plot.showAxis("bottom")
        self.plot.showAxis("left")
        log = self.log_box.isChecked() and all(bool((s > 0).all()) for s, _ in drawn.values())
        self.plot.setLogMode(y=log)
        for label, (s, color) in drawn.items():
            self.plot.plot(
                epoch_seconds(s.index),
                s.to_numpy(),
                pen=pg.mkPen(color, width=1.4),
                name=label if multi else None,
            )
        self.cross.set_series(drawn)
        self.cross.attach()
        self.plot.enableAutoRange()

        first = min(s.index[0] for s, _ in drawn.values())
        base_note = ""
        if self.base.mode != plotkit.BASE_NONE or multi:
            mode = self.base.mode if self.base.mode != plotkit.BASE_NONE else plotkit.BASE_PERIOD
            base_note = (
                "índices e preços em " + plotkit.base_description(mode, first).split(" (")[0]
            )
        if multi:
            self.plot_title.setText(f"{len(drawn)} séries · {base_note}")
            sources = "; ".join(
                f"{SERIES[k].name}: {SERIES[k].source.upper()} {SERIES[k].source_code}" for k in raw
            )
            self.source_note.setText(f"{first:%d/%m/%Y} a {end:%d/%m/%Y} · Fontes: {sources}")
        else:
            sid = next(iter(raw))
            spec = SERIES[sid]
            accum = self.accum_box.isChecked() and spec.kind.compounds
            is_level = accum or spec.kind.name in ("PRICE", "INDEX_LEVEL")
            what = "índice acumulado" if accum else spec.unit
            if is_level and base_note:
                what += " · " + base_note.removeprefix("índices e preços em ")
            self.plot_title.setText(f"{spec.name}: {what}")
            self.source_note.setText(
                (
                    f"Série derivada: {spec.source_code} · "
                    if spec.source == "derivado"
                    else f"Fonte: {spec.source.upper()} (código {spec.source_code}) · "
                )
                + f"{spec.license} · "
                f"{first:%d/%m/%Y} a {end:%d/%m/%Y} · {spec.description}"
            )


class DetachedWindow(QWidget):
    """Janela independente que hospeda o gráfico; ao fechar, devolve-o à tela Dados."""

    def __init__(self, page: DataPage) -> None:
        super().__init__(None, Qt.WindowType.Window)
        self._page = page
        self.setWindowTitle("Gráfico · Base de dados local · Polinvest")
        self.resize(1200, 700)
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(12, 10, 12, 10)

    def take(self, widget: QWidget) -> None:
        self._lay.addWidget(widget)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._page._reattach()
        super().closeEvent(event)
