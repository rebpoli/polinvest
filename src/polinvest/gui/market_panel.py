"""Painel lateral direito "Mercado hoje" (RF-13)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QMouseEvent, QResizeEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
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
from polinvest.gui import icons, theme, workers
from polinvest.gui.sparkline import Sparkline
from polinvest.quotes import INDICATORS, Quote, fetch_quotes

Fetcher = Callable[[Sequence[str], bool], list[Quote]]

STALE_MINUTES = 30  # acima disso, mostra "atrasado/encerrado"
FAV_GROUP = "★ Favoritos"
DEFAULT_FAVORITES = ("BOVA11", "CDI", "USDBRL", "BR10Y")  # até o usuário marcar os seus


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


class ElidedLabel(QLabel):
    """Rótulo que encolhe com reticências ("Juro prefixado…") em vez de cortar a seco."""

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self._full = text
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMinimumWidth(0)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        elided = self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideRight, self.width()
        )
        if elided != self.text():
            self.setText(elided)


class QuoteRow(QFrame):
    """Uma linha por indicador: ★ · nome · valor · variação · mini-gráfico · (+).
    A hora da cotação não aparece na linha (a hora da atualização fica no topo do painel);
    atraso ou falha viram um sinal discreto (⏱/⚠) com os detalhes na dica."""

    clicked = Signal(str)
    add_requested = Signal(str)
    star_toggled = Signal(str, bool)

    def __init__(self, key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("quoteRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.key = key
        ind = INDICATORS[key]
        action = "a curva de juros" if ind.provider == "di1c" else "o gráfico completo"
        self._tip_base = icons.tip(
            ind.label, ind.tip or f"Fonte: {ind.provider}", f"Clique para abrir {action}."
        )
        self.setToolTip(self._tip_base)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 1, 6, 1)
        lay.setSpacing(6)

        self.star = QToolButton()
        self.star.setObjectName("starButton")
        self.star.setCheckable(True)
        self.star.setAutoRaise(True)
        self.star.setFixedWidth(22)
        self.star.setCursor(Qt.CursorShape.PointingHandCursor)
        self.star.toggled.connect(self._star_changed)
        self._paint_star(False)

        self.name = ElidedLabel(ind.label)
        self.value = QLabel("…")
        self.value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.value.setStyleSheet("font-weight: 600;")
        self.change = QLabel("")
        self.change.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.change.setMinimumWidth(58)
        self.flag = QLabel("")  # ⏱ atrasado · ⚠ falha (detalhes na dica)
        self.flag.setFixedWidth(14)
        self.info = QLabel("")  # texto do estado (data, atraso, falha): vai para a dica do sinal
        self.spark = Sparkline()
        self.spark.setFixedSize(56, 18)

        lay.addWidget(self.star)
        lay.addWidget(self.name, 1)
        lay.addWidget(self.value)
        lay.addWidget(self.change)
        lay.addWidget(self.flag)
        lay.addWidget(self.spark)
        self.plus = QToolButton()
        self.plus.setIcon(icons.icon("plus"))
        self.plus.setAutoRaise(True)
        self.plus.setToolTip(icons.tip("Adicionar ao gráfico", ind.label))
        self.plus.clicked.connect(lambda: self.add_requested.emit(self.key))
        self.plus.setVisible(False)
        lay.addWidget(self.plus)

        self.last_ok: Quote | None = None

    # favorito -------------------------------------------------------------------------------
    def set_favorite(self, on: bool) -> None:
        self.star.blockSignals(True)
        self.star.setChecked(on)
        self.star.blockSignals(False)
        self._paint_star(on)

    def _star_changed(self, on: bool) -> None:
        self._paint_star(on)
        self.star_toggled.emit(self.key, on)

    def _paint_star(self, on: bool) -> None:
        self.star.setText("★" if on else "☆")
        self.star.setStyleSheet(
            f"color: {'#e3b341' if on else theme.MUTED}; border: none; background: transparent;"
        )
        self.star.setToolTip(
            "Tirar dos favoritos" if on else "Marcar como favorito (vai para o grupo do topo)"
        )

    def _set_state(self, text: str, flag: str, detail: str) -> None:
        self.info.setText(text)
        self.flag.setText(flag)
        self.flag.setStyleSheet(f"color: {theme.DOWN if flag == '⚠' else theme.MUTED};")
        self.flag.setToolTip(detail or text)
        self.setToolTip(self._tip_base + (f"<br><br>{text}" if text else ""))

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
            self._set_state(f"falha ao atualizar; valor de {when}", "⚠", q.note)
            return
        if not q.ok or q.value is None:
            self.last_ok = None
            self.value.setText("—")
            self.change.setText("")
            self._set_state(q.note, "" if "desativado" in q.note else "⚠", q.note)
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
        detail = f"Cotação de {when} · fonte: {q.source}" + (f"\n{q.note}" if q.note else "")
        if stale:
            detail += "\nCotação com mais de 30 min (mercado fechado ou dado atrasado)."
        self._set_state(f"cotação de {when}{' · atrasado' if stale else ''}",
                        "⏱" if stale else "", detail)  # fmt: skip
        self.spark.set_values(q.history[-30:], color)  # mesma cor da variação do dia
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
    favorites_changed = Signal(list)  # chaves favoritas, na ordem (para salvar)
    only_favorites_changed = Signal(bool)

    def __init__(
        self,
        keys: Sequence[str],
        *,
        enable_yahoo: bool = False,
        refresh_seconds: int = 60,
        fetcher: Fetcher = default_fetcher,
        auto_refresh: bool = True,
        favorites: Sequence[str] | None = None,
        only_favorites: bool = False,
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
        fav = DEFAULT_FAVORITES if favorites is None else favorites
        self.favorites: list[str] = [k for k in fav if k in self._keys]
        self.only_favorites = only_favorites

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
        self.star_filter = QToolButton()
        self.star_filter.setCheckable(True)
        self.star_filter.setChecked(only_favorites)
        self.star_filter.setFixedWidth(34)
        self.star_filter.toggled.connect(self.set_only_favorites)
        self._paint_filter()
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.star_filter)
        header.addWidget(self.refresh_btn)
        outer.addLayout(header)

        self.status = QLabel("carregando…")
        self.status.setObjectName("muted")
        self.status.setContentsMargins(10, 0, 10, 4)
        outer.addWidget(self.status)

        body = QWidget()
        body.setObjectName("panelBody")
        self._layout = QVBoxLayout(body)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self.rows: dict[str, QuoteRow] = {}
        self.headers: dict[str, GroupHeader] = {}
        self._group_rows: dict[str, list[QuoteRow]] = {}
        # cópia da linha no grupo Favoritos (a original continua no grupo de origem)
        self.fav_rows: dict[str, QuoteRow] = {}
        self.fav_header = GroupHeader(FAV_GROUP)
        self.fav_header.toggled.connect(lambda shown: self._show_group(FAV_GROUP, shown))
        self._fav_empty = QLabel("  Marque ☆ ao lado de um indicador para ele vir para cá.")
        self._fav_empty.setObjectName("muted")
        self._fav_empty.setWordWrap(True)
        self._fav_empty.setContentsMargins(10, 2, 10, 6)
        for k in self._keys:
            group = INDICATORS[k].group or "Outros"
            if group not in self.headers:
                gheader = GroupHeader(group, curve_button=group == "Juros Brasil")
                gheader.toggled.connect(lambda shown, g=group: self._show_group(g, shown))
                gheader.curve_requested.connect(self.open_curve.emit)
                self.headers[group] = gheader
                self._group_rows[group] = []
            row = self._new_row(k)
            self.rows[k] = row
            self._group_rows[group].append(row)
        self._layout.addStretch(1)
        self._apply_default_collapse(enable_yahoo)
        self._relayout()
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
                "Fonte não oficial, com termos de uso restritivos (uso pessoal): ligada por padrão, "
                "desligue para usar só as fontes oficiais (D-10).",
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
        workers.collect_garbage_in_gui_thread()
        self._pool.start(job)

    def apply_quotes(self, quotes: list[Quote]) -> None:
        for q in quotes:
            if q.key in self.rows:
                self.rows[q.key].show_quote(q)
            if q.key in self.fav_rows:
                self.fav_rows[q.key].show_quote(q)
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
        text = f"Atualizado às {self._updated_at} · {self._ok}/{self._total} com valor"
        if self.timer.isActive():
            text += f" · próxima em {max(0, self.timer.remainingTime()) // 1000}s"
        self.status.setText(text)

    def set_add_mode(self, on: bool, addable: set[str] | None = None) -> None:
        """Mostra o + ao lado dos tickers que podem ir para o gráfico."""
        for rows in (self.rows, self.fav_rows):
            for key, row in rows.items():
                row.plus.setVisible(on and (addable is None or key in addable))

    def _row_clicked(self, key: str) -> None:
        if INDICATORS[key].provider == "di1c":
            self.open_curve.emit()
        else:
            self.open_chart.emit(key)

    # favoritos -------------------------------------------------------------------------------
    def _new_row(self, key: str) -> QuoteRow:
        row = QuoteRow(key)
        row.clicked.connect(self._row_clicked)
        row.add_requested.connect(self.add_to_chart.emit)
        row.star_toggled.connect(self._star_toggled)
        row.set_favorite(key in self.favorites)
        return row

    def _fav_row(self, key: str) -> QuoteRow:
        row = self.fav_rows.get(key)
        if row is None:
            row = self.fav_rows[key] = self._new_row(key)
            origin = self.rows[key]
            if origin.last_ok is not None:
                row.show_quote(origin.last_ok)
            row.plus.setVisible(origin.plus.isVisible())
        return row

    def _star_toggled(self, key: str, on: bool) -> None:
        if on and key not in self.favorites:
            self.favorites.append(key)
        elif not on and key in self.favorites:
            self.favorites.remove(key)
        self.rows[key].set_favorite(on)
        if not on and key in self.fav_rows:
            self.fav_rows.pop(key).deleteLater()  # sai dos favoritos: a cópia vai embora
        self._relayout()
        self.favorites_changed.emit(list(self.favorites))

    def set_only_favorites(self, on: bool) -> None:
        self.only_favorites = on
        if self.star_filter.isChecked() != on:
            self.star_filter.setChecked(on)
        self._paint_filter()
        self._relayout()
        self.only_favorites_changed.emit(on)

    def _paint_filter(self) -> None:
        on = self.star_filter.isChecked()
        self.star_filter.setText("★" if on else "☆")
        self.star_filter.setStyleSheet(
            f"color: {'#e3b341' if on else theme.MUTED}; font-size: 15px;"
        )
        self.star_filter.setToolTip(
            icons.tip(
                "Só favoritos" if on else "Todos os indicadores",
                "Clique para mostrar todos (favoritos continuam no topo)." if on
                else "Clique para mostrar só os favoritos (marcados com ★ na lista).",
            )
        )  # fmt: skip

    def _relayout(self) -> None:
        """Favoritos no topo (na ordem em que foram marcados); depois todos os grupos de origem,
        onde o favorito também aparece."""
        lay = self._layout
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.setParent(None)  # sai do layout sem ser apagado (é reposto abaixo)
        fav_rows = [self._fav_row(k) for k in self.favorites]
        lay.addWidget(self.fav_header)
        self.fav_header.button.setText(f"{FAV_GROUP} ({len(fav_rows)})")
        lay.addWidget(self._fav_empty)
        self._fav_empty.setVisible(not fav_rows and self.fav_header.expanded)
        for row in fav_rows:
            lay.addWidget(row)
            row.setVisible(self.fav_header.expanded)
        for group, header in self.headers.items():
            rest = self._group_rows[group]
            show_group = not self.only_favorites and bool(rest)
            lay.addWidget(header)
            header.setVisible(show_group)
            for row in rest:
                lay.addWidget(row)
                row.setVisible(show_group and header.expanded)
        lay.addStretch(1)

    def _show_group(self, group: str, shown: bool) -> None:
        if group == FAV_GROUP:
            for row in self.fav_rows.values():
                row.setVisible(shown)
            self._fav_empty.setVisible(shown and not self.favorites)
            return
        for row in self._group_rows.get(group, []):
            row.setVisible(shown and not self.only_favorites)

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
