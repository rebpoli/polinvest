"""Tela "Dados": cobertura e qualidade da base local, atualização e gráfico das séries."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from polinvest.data.catalog import SERIES
from polinvest.data.store import DataStore, SeriesStatus
from polinvest.data.transforms import accumulate, epoch_seconds
from polinvest.data.update import UpdateResult, update_all
from polinvest.gui import theme, workers

COLUMNS = ["Série", "Nome", "Fonte", "Unidade", "Início", "Fim", "Obs.", "Qualidade"]

Updater = Callable[[DataStore, Callable[[str], None]], list[UpdateResult]]


def default_updater(store: DataStore, progress: Callable[[str], None]) -> list[UpdateResult]:
    return update_all(store, progress=progress)


class DataPage(QWidget):
    data_changed = Signal()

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
        self.update_btn = QPushButton("Atualizar dados")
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
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.itemSelectionChanged.connect(self.plot_selected)

        plot_box = QWidget()
        plot_lay = QVBoxLayout(plot_box)
        plot_lay.setContentsMargins(0, 6, 0, 0)
        opts = QHBoxLayout()
        self.plot_title = QLabel("Selecione uma série")
        self.accum_box = QCheckBox("Acumulado (índice)")
        self.accum_box.setChecked(True)
        self.log_box = QCheckBox("Escala log")
        self.log_box.setChecked(True)
        self.since_real = QCheckBox("Desde o Plano Real (07/1994)")
        self.since_real.setChecked(True)
        for box in (self.accum_box, self.log_box, self.since_real):
            box.toggled.connect(self.plot_selected)
        opts.addWidget(self.plot_title, 1)
        opts.addWidget(self.since_real)
        opts.addWidget(self.accum_box)
        opts.addWidget(self.log_box)
        plot_lay.addLayout(opts)

        pg.setConfigOptions(antialias=True, background="#16191d", foreground="#c9d1d9")
        self.plot = pg.PlotWidget(axisItems={"bottom": pg.DateAxisItem()})
        self.plot.showGrid(x=True, y=True, alpha=0.15)
        plot_lay.addWidget(self.plot)
        self.source_note = QLabel("")
        self.source_note.setObjectName("muted")
        self.source_note.setWordWrap(True)
        plot_lay.addWidget(self.source_note)

        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.table)
        split.addWidget(plot_box)
        split.setSizes([260, 420])
        lay.addWidget(split, 1)

        self.reload()

    # dados ----------------------------------------------------------------------------------
    def _store(self) -> DataStore:
        return DataStore(self._db_path)

    def reload(self) -> None:
        with self._store() as store:
            self._statuses = store.status()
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

    # gráfico --------------------------------------------------------------------------------
    def selected_id(self) -> str | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        return item.text() if item else None

    def plot_selected(self) -> None:
        sid = self.selected_id()
        self.plot.clear()
        if sid is None or sid not in SERIES:
            return
        spec = SERIES[sid]
        with self._store() as store:
            s = store.get_series(sid, start=None)
        if self.since_real.isChecked():
            s = s[s.index >= "1994-07-01"]
        accum = self.accum_box.isChecked() and spec.kind.compounds
        self.accum_box.setEnabled(spec.kind.compounds)
        if accum:
            s = accumulate(s, base=100.0)
        if s.empty:
            return
        x = epoch_seconds(s.index)
        y = s.to_numpy(dtype=float)
        log = self.log_box.isChecked() and bool(np.all(y > 0))
        self.plot.setLogMode(y=log)
        self.plot.plot(x, y, pen=pg.mkPen(theme.ACCENT, width=1.4))
        what = "índice acumulado (base 100)" if accum else spec.unit
        self.plot_title.setText(f"{spec.name}: {what}")
        self.source_note.setText(
            f"Fonte: {spec.source.upper()} (código {spec.source_code}) · {spec.license} · "
            f"{s.index[0]:%d/%m/%Y} a {s.index[-1]:%d/%m/%Y} · {spec.description}"
        )
