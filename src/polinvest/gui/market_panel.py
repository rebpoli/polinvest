"""Painel lateral direito "Mercado hoje" (RF-13)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.gui import icons, theme
from polinvest.gui.sparkline import Sparkline
from polinvest.quotes import INDICATORS, Quote, fetch_quotes

Fetcher = Callable[[Sequence[str], bool], list[Quote]]

STALE_MINUTES = 30  # acima disso, mostra "atrasado/encerrado"


def default_fetcher(keys: Sequence[str], enable_yahoo: bool) -> list[Quote]:
    return fetch_quotes(keys, enable_yahoo=enable_yahoo)


class _Signals(QObject):
    done = Signal(list)


class _FetchJob(QRunnable):
    def __init__(self, fetcher: Fetcher, keys: Sequence[str], enable_yahoo: bool) -> None:
        super().__init__()
        self.signals = _Signals()
        self._fetcher, self._keys, self._yahoo = fetcher, list(keys), enable_yahoo

    def run(self) -> None:
        self.signals.done.emit(self._fetcher(self._keys, self._yahoo))


class QuoteRow(QFrame):
    clicked = Signal(str)
    add_requested = Signal(str)

    def __init__(self, key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("quoteRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.key = key
        ind = INDICATORS[key]
        action = "a curva de juros" if ind.provider == "di1c" else "o gráfico completo"
        self.setToolTip(
            icons.tip(
                ind.label, ind.tip or f"Fonte: {ind.provider}", f"Clique para abrir {action}."
            )
        )
        grid = QGridLayout(self)
        grid.setContentsMargins(10, 6, 10, 6)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(1)

        self.name = QLabel(ind.label)
        self.value = QLabel("…")
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.value.setStyleSheet("font-weight: 600;")
        self.change = QLabel("")
        self.change.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.info = QLabel("")
        self.info.setObjectName("muted")
        self.spark = Sparkline()
        # textos longos (ex.: mensagem de erro) são cortados, nunca alargam o painel inteiro:
        # o texto completo fica na dica
        for label in (self.name, self.info):
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            label.setMinimumWidth(0)

        grid.addWidget(self.name, 0, 0)
        grid.addWidget(self.value, 0, 1)
        grid.addWidget(self.info, 1, 0)
        grid.addWidget(self.change, 1, 1)
        grid.addWidget(self.spark, 0, 2, 2, 1)
        self.plus = QToolButton()
        self.plus.setIcon(icons.icon("plus"))
        self.plus.setAutoRaise(True)
        self.plus.setToolTip(icons.tip("Adicionar ao gráfico", ind.label))
        self.plus.clicked.connect(lambda: self.add_requested.emit(self.key))
        self.plus.setVisible(False)
        grid.addWidget(self.plus, 0, 3, 2, 1)
        grid.setColumnStretch(0, 1)

        self.last_ok: Quote | None = None

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.key)
        super().mouseReleaseEvent(event)

    def show_quote(self, q: Quote) -> None:
        ind = INDICATORS[q.key]
        if (
            (not q.ok or q.value is None)
            and self.last_ok is not None
            and "desativado" not in q.note
        ):
            # falha temporária: mantém o último valor válido e avisa
            when = fmt.when(self.last_ok.timestamp, date_only=ind.provider == "bcb")
            self.info.setText(f"falha ao atualizar; valor de {when}")
            self.info.setToolTip(q.note)
            return
        if not q.ok or q.value is None:
            self.last_ok = None
            self.value.setText("—")
            self.change.setText("")
            self.info.setText(q.note)
            self.info.setToolTip(q.note)
            self.spark.set_values(())
            return
        self.value.setText(fmt.num(q.value, ind.decimals) + (f" {ind.unit}" if ind.unit else ""))
        is_rate = ind.unit == "%"
        self.change.setText(fmt.change(q.change_pct, q.change_abs, is_rate=is_rate))
        delta = q.change_abs if q.change_abs is not None else q.change_pct
        color = theme.MUTED if not delta else (theme.UP if delta > 0 else theme.DOWN)
        self.change.setStyleSheet(f"color: {color};")

        when = fmt.when(q.timestamp, date_only=ind.provider == "bcb")
        age = q.age_minutes()
        stale = ind.provider != "bcb" and age is not None and age > STALE_MINUTES
        self.info.setText(f"{when}{' · atrasado' if stale else ''}")
        tip = f"Fonte: {q.source}" + (f"\n{q.note}" if q.note else "")
        if stale:
            tip += "\nCotação com mais de 30 min (mercado fechado ou dado atrasado)."
        self.info.setToolTip(tip)
        self.spark.set_values(q.history[-30:])
        self.last_ok = q


class GroupHeader(QFrame):
    """Cabeçalho de grupo recolhível ("▾ Juros Brasil")."""

    toggled = Signal(bool)
    curve_requested = Signal()

    def __init__(
        self, title: str, *, curve_button: bool = False, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setObjectName("groupHeader")
        self.title = title
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 6, 8, 2)
        self.button = QToolButton()
        self.button.setObjectName("groupButton")
        self.button.setCheckable(True)
        self.button.setChecked(True)
        self.button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.button.setArrowType(Qt.ArrowType.DownArrow)
        self.button.setText(title)
        self.button.setToolTip(icons.tip(title, "Clique para recolher ou expandir o grupo."))
        self.button.toggled.connect(self._on_toggle)
        lay.addWidget(self.button)
        lay.addStretch(1)
        if curve_button:
            curve = QPushButton("Curva")
            curve.setObjectName("periodButton")
            icons.decorate(
                curve, "chart", "Curva de juros",
                "Abre a curva de DI futuro da B3 (todos os vencimentos, hoje e no ajuste anterior) "
                "com as curvas do Tesouro Direto prefixado e IPCA+, hoje e no passado.",
            )  # fmt: skip
            curve.clicked.connect(self.curve_requested.emit)
            lay.addWidget(curve)

    def _on_toggle(self, shown: bool) -> None:
        self.button.setArrowType(Qt.ArrowType.DownArrow if shown else Qt.ArrowType.RightArrow)
        self.toggled.emit(shown)

    @property
    def expanded(self) -> bool:
        return self.button.isChecked()

    def set_expanded(self, shown: bool) -> None:
        self.button.setChecked(shown)


class MarketPanel(QFrame):
    """Lista de indicadores do dia, atualizada em segundo plano."""

    yahoo_toggled = Signal(bool)
    open_chart = Signal(str)
    open_curve = Signal()
    add_to_chart = Signal(str)  # botão + (sessão Gráfico ativa)
    busy_changed = Signal(bool)  # buscando cotações ao vivo (sinalizador de status)

    def __init__(
        self,
        keys: Sequence[str],
        *,
        enable_yahoo: bool = False,
        refresh_seconds: int = 60,
        fetcher: Fetcher = default_fetcher,
        auto_refresh: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("panel")
        self.setMinimumWidth(300)
        self._keys = list(keys)
        self._fetcher = fetcher
        self._enable_yahoo = enable_yahoo
        self._busy = False
        self._pool = QThreadPool.globalInstance()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 8, 0, 6)

        header = QHBoxLayout()
        header.setContentsMargins(10, 0, 10, 4)
        title = QLabel("Mercado hoje")
        title.setObjectName("panelTitle")
        self.refresh_btn = QPushButton()
        icons.decorate(
            self.refresh_btn,
            "refresh",
            "Atualizar agora",
            "As cotações já se atualizam sozinhas a cada minuto, em segundo plano. "
            "Use para forçar uma atualização imediata.",
        )
        self.refresh_btn.setFixedWidth(34)
        self.refresh_btn.clicked.connect(self.refresh)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.refresh_btn)
        outer.addLayout(header)

        self.status = QLabel("carregando…")
        self.status.setObjectName("muted")
        self.status.setContentsMargins(10, 0, 10, 4)
        outer.addWidget(self.status)

        body = QWidget()
        rows = QVBoxLayout(body)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        self.rows: dict[str, QuoteRow] = {}
        self.headers: dict[str, GroupHeader] = {}
        self._group_rows: dict[str, list[QuoteRow]] = {}
        for k in self._keys:
            group = INDICATORS[k].group or "Outros"
            if group not in self.headers:
                gheader = GroupHeader(group, curve_button=group == "Juros Brasil")
                gheader.toggled.connect(lambda shown, g=group: self._show_group(g, shown))
                gheader.curve_requested.connect(self.open_curve.emit)
                self.headers[group] = gheader
                self._group_rows[group] = []
                rows.addWidget(gheader)
            row = QuoteRow(k)
            row.clicked.connect(self._row_clicked)
            row.add_requested.connect(self.add_to_chart.emit)
            self.rows[k] = row
            self._group_rows[group].append(row)
            rows.addWidget(row)
        self._apply_default_collapse(enable_yahoo)
        rows.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        self.yahoo_box = QCheckBox(
            "Ativar provedor opcional Yahoo\n(EUA, commodities, ETFs americanos; uso pessoal)"
        )
        self.yahoo_box.setToolTip(
            icons.tip(
                "Provedor opcional Yahoo",
                "Habilita S&amp;P 500, Nasdaq, VIX, Treasuries, ETFs americanos e commodities, "
                "além dos candles e do histórico de preço dos ETFs da B3 no visualizador.",
                "Fonte não oficial, com termos de uso restritivos: desligada por padrão (D-10).",
            )
        )
        self.yahoo_box.setChecked(enable_yahoo)
        self.yahoo_box.toggled.connect(self._on_yahoo)
        box_wrap = QHBoxLayout()
        box_wrap.setContentsMargins(10, 6, 10, 0)
        box_wrap.addWidget(self.yahoo_box)
        outer.addLayout(box_wrap)

        self._interval = max(15, refresh_seconds)
        self._updated_at = ""
        self._ok = 0
        self._total = 0
        self.timer = QTimer(self)
        self.timer.setInterval(self._interval * 1000)
        self.timer.timeout.connect(self.refresh)
        self.countdown = QTimer(self)  # atualiza o texto "próxima em Ns" a cada segundo
        self.countdown.setInterval(1000)
        self.countdown.timeout.connect(self._tick)
        if auto_refresh:
            self.timer.start()
            self.countdown.start()
            QTimer.singleShot(0, self.refresh)

    def refresh(self) -> None:
        if self._busy:
            return
        self._busy = True
        self.refresh_btn.setEnabled(False)
        self.status.setText("atualizando…")
        self.busy_changed.emit(True)
        job = _FetchJob(self._fetcher, self._keys, self._enable_yahoo)
        job.signals.done.connect(self.apply_quotes)
        self._job = job  # mantém referência até terminar
        self._pool.start(job)

    def apply_quotes(self, quotes: list[Quote]) -> None:
        for q in quotes:
            if q.key in self.rows:
                self.rows[q.key].show_quote(q)
        self._ok = sum(q.ok for q in quotes)
        self._total = len(quotes)
        self._updated_at = f"{datetime.now():%H:%M:%S}"
        self._busy = False
        self.busy_changed.emit(False)
        self._tick()
        self.refresh_btn.setEnabled(True)

    @property
    def updated_at(self) -> str:
        """Hora da última busca de cotações ("" se ainda não houve)."""
        return self._updated_at

    @property
    def available(self) -> tuple[int, int]:
        return self._ok, self._total

    def _tick(self) -> None:
        if self._busy or not self._updated_at:
            return
        text = f"{self._ok}/{self._total} disponíveis · {self._updated_at}"
        if self.timer.isActive():
            text += f" · próxima em {max(0, self.timer.remainingTime()) // 1000}s"
        self.status.setText(text)

    def set_add_mode(self, on: bool, addable: set[str] | None = None) -> None:
        """Mostra o + ao lado dos tickers que podem ir para o gráfico."""
        for key, row in self.rows.items():
            row.plus.setVisible(on and (addable is None or key in addable))

    def _row_clicked(self, key: str) -> None:
        if INDICATORS[key].provider == "di1c":
            self.open_curve.emit()
        else:
            self.open_chart.emit(key)

    def _show_group(self, group: str, shown: bool) -> None:
        for row in self._group_rows.get(group, []):
            row.setVisible(shown)

    def _apply_default_collapse(self, yahoo: bool) -> None:
        """Grupos que dependem só do Yahoo ficam recolhidos enquanto ele está desativado."""
        for group, rows in self._group_rows.items():
            only_yahoo = all(INDICATORS[r.key].provider == "yahoo" for r in rows)
            self.headers[group].set_expanded(yahoo or not only_yahoo)
            title = group + ("  (Yahoo desativado)" if only_yahoo and not yahoo else "")
            self.headers[group].button.setText(title)

    def _on_yahoo(self, checked: bool) -> None:
        self._enable_yahoo = checked
        self._apply_default_collapse(checked)
        self.yahoo_toggled.emit(checked)
        self.refresh()
