"""Tela "Dados": cobertura e qualidade da base local, atualização e gráfico das séries."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from pathlib import Path

import pandas as pd
import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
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
from polinvest.data.groups import is_advanced, ordered
from polinvest.data.store import DataStore, DataStoreBusy, SeriesStatus
from polinvest.data.transforms import accumulate, epoch_seconds
from polinvest.data.update import UpdateResult, scopes, update_all
from polinvest.gui import icons, plotkit, theme, workers
from polinvest.gui.plotkit import series_color

COLUMNS = ["Série", "Nome", "Fonte", "Unidade", "Início", "Fim", "Obs.", "Qualidade"]

Updater = Callable[[DataStore, Callable[[str], None], list[str] | None], list[UpdateResult]]


def default_updater(
    store: DataStore, progress: Callable[[str], None], ids: list[str] | None = None
) -> list[UpdateResult]:
    from polinvest.settings import Settings

    return update_all(store, ids, progress=progress, enable_yahoo=Settings.load().enable_yahoo)


def _chart_keys() -> dict[str, str]:
    """Série da base → chave do visualizador completo (quando existe)."""
    from polinvest.market.history import HISTORY

    keys = {h.symbol: k for k, h in HISTORY.items() if h.provider == "local"}
    keys["IPCA"] = "IPCA12"
    return keys


CHART_KEYS = _chart_keys()


def _swatch(color: str) -> QIcon:
    pm = QPixmap(12, 12)
    pm.fill(QColor(color))
    return QIcon(pm)


class DataPage(QWidget):
    """Base local. Também é quem roda as atualizações (uma por vez), inclusive as pedidas por
    outras telas com escopo (ex.: só fundos, pela sessão Fundos)."""

    data_changed = Signal()
    update_running = Signal(bool)
    update_progress = Signal(str)
    update_finished = Signal(str, bool)  # mensagem, falhou?
    store_busy = Signal(str)  # base em uso por outro processo ("" = liberada)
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

        self.title = QLabel("Base de dados local")
        self.title.setObjectName("pageTitle")
        lay.addWidget(self.title)

        bar = QHBoxLayout()
        self.update_btn = icons.button(
            "Atualizar dados",
            "refresh",
            "Atualizar a base local",
            "Baixa das fontes oficiais só o que falta (e revisa os últimos 30 dias), valida e "
            "guarda uma cópia do arquivo original. Roda em segundo plano.",
            "O primeiro download completo leva alguns minutos.",
        )
        self.scope = QComboBox()
        self.update_btn.clicked.connect(self._update_clicked)
        for label, ids in scopes().items():
            self.scope.addItem(label, ids)
        self.scope.setToolTip(
            icons.tip(
                "Escopo da atualização", "Atualiza só um grupo de dados, mais rápido que tudo."
            )
        )
        self.progress = QLabel("")
        self.progress.setObjectName("muted")
        self.update_progress.connect(self.progress.setText)
        bar.addWidget(self.update_btn)
        bar.addWidget(self.scope)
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
                self._statuses = store.status() + store.dataset_status()
        except DataStoreBusy as exc:
            # outro processo atualizando: não trava o app; tenta de novo em alguns segundos
            self.progress.setText(f"{exc}. Nova tentativa em 10 s…")
            self.store_busy.emit(str(exc))
            QTimer.singleShot(10_000, self.reload)
            return
        self.store_busy.emit("")
        by_id = {
            st.series_id: st
            for st in self._statuses
            if self.advanced or not is_advanced(st.series_id)
        }
        groups = ordered(list(by_id))
        self.table.clearSpans()
        self.table.setRowCount(sum(len(ids) + 1 for _g, ids in groups))
        r = 0
        for group, ids in groups:
            # linha de título do grupo (não selecionável)
            head = QTableWidgetItem(group.name)
            head.setFlags(Qt.ItemFlag.ItemIsEnabled)
            font = head.font()
            font.setBold(True)
            head.setFont(font)
            head.setForeground(
                pg.mkColor(
                    series_color(ids[0]) if not group.name.startswith("Conjuntos") else theme.MUTED
                )
            )
            head.setBackground(pg.mkColor("#1c2128"))
            self.table.setItem(r, 0, head)
            for c in range(1, len(COLUMNS)):
                filler = QTableWidgetItem("")
                filler.setFlags(Qt.ItemFlag.ItemIsEnabled)
                filler.setBackground(pg.mkColor("#1c2128"))
                self.table.setItem(r, c, filler)
            self.table.setSpan(r, 0, 1, len(COLUMNS))
            r += 1
            for sid in ids:
                st = by_id[sid]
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
                color = series_color(sid)
                for c, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    if c == 0:
                        item.setIcon(_swatch(color))
                        item.setForeground(pg.mkColor(color))
                    if c == 7 and st.errors:
                        item.setForeground(pg.mkColor(theme.DOWN))
                    self.table.setItem(r, c, item)
                r += 1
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

    def last_dates(self) -> list[tuple[str, str]]:
        """Último dado por conjunto (sinalizador de status): conjuntos grandes + séries por fonte."""
        from polinvest.data.update import DATASETS

        out: list[tuple[str, str]] = []
        by_source: dict[str, date] = {}
        for st in self._statuses:
            if st.last_date is None:
                continue
            if st.series_id in DATASETS:
                out.append((st.series_id, f"{st.last_date:%d/%m/%Y}"))
            else:
                key = f"Séries {st.source}"
                by_source[key] = max(by_source.get(key, st.last_date), st.last_date)
        out += [(k, f"{d:%d/%m/%Y}") for k, d in sorted(by_source.items())]
        return out

    # atualização ----------------------------------------------------------------------------
    def _update_clicked(self) -> None:
        ids = self.scope.currentData()
        self.start_update(list(ids) if ids else None)

    @property
    def updating(self) -> bool:
        return not self.update_btn.isEnabled()

    def start_update(self, ids: list[str] | None = None) -> bool:
        """Atualiza a base (ids = escopo; None = tudo). Falso se já há uma atualização rodando."""
        if self.updating:
            return False
        self.update_btn.setEnabled(False)
        self.update_running.emit(True)
        self.update_progress.emit("iniciando…")
        db_path, updater, scope = self._db_path, self._updater, list(ids) if ids else None

        def task(progress: Callable[[str], None]) -> list[UpdateResult]:
            with DataStore(db_path) as store:
                return updater(store, progress, scope)

        job = workers.Job(task, "atualizando a base local")
        job.signals.progress.connect(self.update_progress.emit)
        job.signals.done.connect(self._update_done)
        job.signals.failed.connect(self._update_failed)
        workers.start(job)
        return True

    def _update_done(self, results: object) -> None:
        assert isinstance(results, list)
        failed = [r for r in results if r.failure]
        new = sum(r.new_rows for r in results)
        msg = (
            f"Concluído: {len(results) - len(failed)} séries atualizadas, +{new} observações novas"
        )
        if failed:
            msg += f"; falha em {', '.join(r.series_id for r in failed)}"
        self.update_btn.setEnabled(True)
        self.update_running.emit(False)
        self.update_progress.emit(msg)
        self.update_finished.emit(msg, bool(failed))
        self.reload()

    def _update_failed(self, message: str) -> None:
        self.update_btn.setEnabled(True)
        self.update_running.emit(False)
        self.update_progress.emit(f"Falha na atualização: {message}")
        self.update_finished.emit(message, True)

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
                "Devolve o gráfico para Status → Séries da base e fecha a janela separada.",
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

    advanced = False

    def set_advanced(self, on: bool) -> None:
        self.advanced = on
        self.reload()

    def row_of(self, series_id: str) -> int:
        for r in range(self.table.rowCount()):
            item = self.table.item(r, 0)
            if item is not None and item.text() == series_id:
                return r
        return -1

    def select_series(self, series_ids: list[str]) -> None:
        """Seleciona as séries (como Ctrl+clique em cada uma)."""
        from PySide6.QtCore import QItemSelectionModel

        sm = self.table.selectionModel()
        sm.clearSelection()
        flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
        for sid in series_ids:
            r = self.row_of(sid)
            if r >= 0:
                sm.select(self.table.model().index(r, 0), flags)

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
        for sid, s in raw.items():
            color = series_color(sid)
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
        any_level = any(
            (self.accum_box.isChecked() and SERIES[k].kind.compounds)
            or SERIES[k].kind.name in ("PRICE", "INDEX_LEVEL")
            for k in raw
        )
        if any_level and (self.base.mode != plotkit.BASE_NONE or multi):
            mode = self.base.mode if self.base.mode != plotkit.BASE_NONE else plotkit.BASE_PERIOD
            base_note = (
                "índices e preços em " + plotkit.base_description(mode, first).split(" (")[0]
            )
        if multi:
            self.plot_title.setText(
                f"{len(drawn)} séries"
                + (f" · {base_note}" if base_note else " · taxas em % a.a. (valores originais)")
            )
            names = {
                "bcb": "Banco Central",
                "b3": "B3",
                "anbima": "ANBIMA",
                "derivado": "derivadas (Tesouro/BCB)",
            }
            sources = ", ".join(
                sorted({names.get(SERIES[k].source, SERIES[k].source) for k in raw})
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
