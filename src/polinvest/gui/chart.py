"""Visualizador gráfico de séries: linha/candles, médias móveis, tendência, comparação com
referências (CDI, IPCA + X%, outros indicadores) e cursor com valores."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import pyqtgraph as pg
import shiboken6
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QAction, QPainter, QPicture
from PySide6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.data.catalog import SERIES
from polinvest.data.store import DataStore
from polinvest.data.update import update_all
from polinvest.gui import icons, plotkit, theme, workers
from polinvest.market import indicators as ind
from polinvest.market import ondemand
from polinvest.market.history import (
    HISTORY,
    History,
    MissingSeries,
    ProviderDisabled,
    load_history,
    spec_for,
    with_live_today,
)

MA_COLORS = ["#f0b429", "#c678dd", "#56b6c2", "#e5c07b"]
CMP_COLORS = ["#98c379", "#e06c75", "#d19a66", "#61afef", "#be5046"]
DAY = 86400.0


class CandlestickItem(pg.GraphicsObject):  # type: ignore[misc]
    """Candles desenhados numa QPicture (rápido para milhares de barras)."""

    def __init__(
        self,
        x: np.ndarray,
        o: np.ndarray,
        h: np.ndarray,
        low: np.ndarray,
        c: np.ndarray,
        width: float,
    ) -> None:
        super().__init__()
        self._picture = QPicture()
        p = QPainter(self._picture)
        up_pen, down_pen = pg.mkPen(theme.UP), pg.mkPen(theme.DOWN)
        up_brush, down_brush = pg.mkBrush(theme.UP), pg.mkBrush(theme.DOWN)
        w = width * 0.35
        for xi, oi, hi, li, ci in zip(x, o, h, low, c, strict=True):
            if np.isnan(oi) or np.isnan(hi) or np.isnan(li):
                continue
            up = ci >= oi
            p.setPen(up_pen if up else down_pen)
            p.drawLine(QPointF(xi, li), QPointF(xi, hi))
            p.setBrush(up_brush if up else down_brush)
            p.drawRect(QRectF(xi - w, oi, 2 * w, ci - oi))
        p.end()
        # área exata (a da QPicture é em inteiros: grosseira em escala log, onde y ≈ 2,0–2,1)
        ok = ~(np.isnan(h) | np.isnan(low))
        if ok.any():
            x0, x1 = float(np.min(x[ok])) - w, float(np.max(x[ok])) + w
            y0, y1 = float(np.nanmin(low[ok])), float(np.nanmax(h[ok]))
            self._rect = QRectF(x0, y0, x1 - x0, max(y1 - y0, 1e-9))
        else:
            self._rect = QRectF()

    def paint(self, painter: QPainter, *args: object) -> None:
        painter.drawPicture(0, 0, self._picture)

    def boundingRect(self) -> QRectF:
        return self._rect


@dataclass
class Reference:
    key: str
    label: str
    series: pd.Series  # fechamento diário


Loader = Callable[[str, bool], History]


def default_loader(db_path: Path | None) -> Loader:
    def load(key: str, enable_yahoo: bool) -> History:
        with DataStore(db_path) as store:
            hist = load_history(key, store, enable_yahoo=enable_yahoo)
        # pregão de hoje ao vivo (fora do bloco: não segura a base durante a rede)
        return with_live_today(key, hist)

    return load


class ChartWindow(QWidget):
    """Janela independente com o gráfico de um indicador."""

    yahoo_requested = Signal()
    activated = Signal(str)  # janela ganhou o foco: chave do ticker (painel de descrição)

    def __init__(
        self,
        key: str,
        *,
        enable_yahoo: bool = False,
        db_path: Path | None = None,
        loader: Loader | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, Qt.WindowType.Window)
        self.key = key
        self.spec = spec_for(key)
        self._enable_yahoo = enable_yahoo
        self._db_path = db_path
        self._loader = loader or default_loader(db_path)
        self.history: History | None = None
        self._tried_download = False
        self.refs: dict[str, Reference] = {}
        self.setWindowTitle(f"{self.spec.label} · Polinvest")
        self.resize(1200, 720)
        self._build()
        self._load_main()

    # interface ------------------------------------------------------------------------------
    def _build(self) -> None:
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 8)

        top = QHBoxLayout()
        self.title = QLabel(self.spec.label)
        self.title.setObjectName("pageTitle")
        top.addWidget(self.title)
        top.addStretch(1)
        self.periods = plotkit.PeriodBar("5A")
        self.periods.changed.connect(lambda _d: self.redraw())
        top.addWidget(self.periods)
        lay.addLayout(top)

        bar = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItem(icons.icon("line"), "Linha")
        self.mode.addItem(icons.icon("candles"), "Candles")
        self.mode.setToolTip(
            icons.tip(
                "Tipo de gráfico",
                "<b>Linha</b>: só o fechamento de cada período.<br>"
                "<b>Candles</b>: abertura, máxima, mínima e fechamento. Verde = fechou acima da "
                "abertura; vermelho = abaixo. O pavio mostra a amplitude do período.",
                "Candles só existem para fontes com OHLC (Yahoo, Bitstamp).",
            )
        )
        self.interval = QComboBox()
        for name in ("Auto", "Diário", "Semanal", "Mensal"):
            self.interval.addItem(icons.icon("calendar"), name)
        self.interval.setToolTip(
            icons.tip(
                "Intervalo de cada barra",
                "Agrupa os dados diários em semanas ou meses. <b>Auto</b> escolhe diário até 2 anos, "
                "semanal até 10 anos e mensal acima disso.",
            )
        )
        self.log_box = icons.toggle(
            "Log",
            "log",
            "Escala logarítmica",
            "Distâncias iguais no eixo vertical = variações percentuais iguais. Essencial para "
            "séries longas: uma alta de 100 para 200 ocupa o mesmo espaço que de 1.000 para 2.000.",
        )
        self.ma_edit = QLineEdit("50, 200")
        self.ma_edit.setFixedWidth(90)
        self.ma_edit.setToolTip(
            icons.tip(
                "Médias móveis",
                "Períodos separados por vírgula (até 4), contados em barras do intervalo escolhido. "
                "Ex.: <b>50, 200</b> no diário. Deixe vazio para ocultar.",
                "Cruzamentos de médias são descritivos, não previsões.",
            )
        )
        self.ma_type = QComboBox()
        self.ma_type.addItems(["MMS", "MME"])
        self.ma_type.setToolTip(
            icons.tip(
                "Tipo de média",
                "<b>MMS</b>: média simples, peso igual para todas as barras.<br>"
                "<b>MME</b>: média exponencial, dá mais peso às barras recentes e reage mais rápido.",
            )
        )
        self.trend_box = icons.toggle(
            "Tendência",
            "trend",
            "Linha de tendência",
            "Ajuste exponencial (regressão do logaritmo do preço no tempo) no período exibido. "
            "A legenda mostra o crescimento anual implícito.",
            "Mostra o ritmo médio do passado; não é projeção.",
        )
        self.dd_box = icons.toggle(
            "Drawdown",
            "drawdown",
            "Drawdown (queda desde o pico)",
            "Painel inferior com quanto a série estava abaixo do seu maior valor anterior, em %. "
            "Mede o tamanho e a duração das perdas que um investidor teria enfrentado.",
        )

        self.cmp_btn = QToolButton()
        self.cmp_btn.setText("Comparar com")
        self.cmp_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        icons.decorate(
            self.cmp_btn,
            "compare",
            "Comparar com referências",
            "Sobrepõe CDI, IPCA, IPCA + X% a.a. ou outros indicadores. Todas as séries passam "
            "a começar em 100 na data-base, para comparar o desempenho.",
            "Atenção à moeda: CDI e IPCA são em reais.",
        )
        self.cmp_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.cmp_menu = QMenu(self.cmp_btn)
        self.cmp_actions: dict[str, QAction] = {}
        for ref_key, label in [
            ("REF_CDI", "CDI"),
            ("REF_IPCA_PLUS", "IPCA + X% a.a."),
            ("REF_IPCA", "IPCA"),
        ]:
            self._add_cmp_action(ref_key, label)
        self.cmp_menu.addSeparator()
        for k, h in HISTORY.items():
            if k != self.key and h.currency != "%":
                self._add_cmp_action(k, h.label)
        self.cmp_btn.setMenu(self.cmp_menu)
        self.spread = QDoubleSpinBox()
        self.spread.setRange(-5, 20)
        self.spread.setSingleStep(0.5)
        self.spread.setValue(6.0)
        self.spread.setSuffix("% a.a.")
        self.spread.setToolTip(
            icons.tip(
                "X do IPCA + X%",
                "Juro real anual da referência IPCA + X%. Ex.: 6% ≈ meta de longo prazo comum em "
                "previdência; NTN-B longas pagaram entre 3% e 7% reais nas últimas décadas.",
            )
        )
        self.base = plotkit.BaseSelector()
        self.base.changed.connect(self.redraw)
        self.brl_box = icons.toggle(
            "Em BRL",
            "brl",
            "Converter para reais",
            "Multiplica a série em dólar pela PTAX de cada dia: mostra o resultado de um "
            "investidor brasileiro, incluindo a variação cambial.",
            "Só a partir de 07/1994 (Plano Real).",
        )
        self.brl_box.setVisible(self.spec.currency == "USD")
        self.tr_box = icons.toggle(
            "Proventos",
            "accum",
            "Retorno total (proventos reinvestidos)",
            "Ajusta o histórico pelos dividendos, JCP e rendimentos pagos, como se cada provento "
            "fosse reinvestido no próprio ativo. Desdobramentos e grupamentos já são sempre ajustados.",
            "A B3 publica só ~12 meses de proventos: a base acumula a partir da 1ª atualização.",
        )
        self.tr_box.setVisible(False)

        for w in (
            QLabel("Gráfico:"),
            self.mode,
            self.interval,
            self.log_box,
            QLabel("Médias:"),
            self.ma_edit,
            self.ma_type,
            self.trend_box,
            self.dd_box,
            self.cmp_btn,
            self.spread,
            self.base,
            self.brl_box,
            self.tr_box,
        ):
            bar.addWidget(w)
        bar.addStretch(1)
        lay.addLayout(bar)

        pg.setConfigOptions(antialias=True, background="#16191d", foreground="#c9d1d9")
        self.glw = pg.GraphicsLayoutWidget()
        self.plot = self.glw.addPlot(row=0, col=0, axisItems=plotkit.new_plot_item(sessions=True))
        self.plot.showGrid(x=True, y=True, alpha=0.15)
        self.plot.setMouseEnabled(x=True, y=False)
        self.plot.getViewBox().setAutoVisible(y=True)
        self.plot.addLegend(offset=(10, 10))
        self.dd_plot = self.glw.addPlot(
            row=1, col=0, axisItems=plotkit.new_plot_item(sessions=True)
        )
        self.dd_plot.setXLink(self.plot)
        self.dd_plot.setMouseEnabled(x=True, y=False)
        self.dd_plot.setMaximumHeight(140)
        self.dd_plot.showGrid(x=True, y=True, alpha=0.15)
        self.dd_plot.hide()
        lay.addWidget(self.glw, 1)

        # mensagem em destaque quando não há o que desenhar (substitui o gráfico vazio)
        self.message = QFrame()
        self.message.setObjectName("chartMessage")
        mlay = QVBoxLayout(self.message)
        mlay.addStretch(1)
        self.message_text = QLabel("")
        self.message_text.setWordWrap(True)
        self.message_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.message_text.setStyleSheet("font-size: 13pt;")
        mlay.addWidget(self.message_text)
        brow = QHBoxLayout()
        brow.addStretch(1)
        self.yahoo_btn = icons.button(
            "Ativar Yahoo e carregar", "refresh", "Ativar o provedor opcional Yahoo",
            "Liga o Yahoo (fonte não oficial, uso pessoal) para este e os demais gráficos e "
            "cotações que dependem dele. Pode ser desligado no painel 'Mercado hoje'.",
        )  # fmt: skip
        self.yahoo_btn.clicked.connect(self._enable_yahoo_and_reload)
        self.retry_btn = icons.button(
            "Tentar de novo", "refresh", "Tentar de novo", "Carrega o histórico outra vez."
        )
        self.retry_btn.clicked.connect(self._load_main)
        brow.addWidget(self.yahoo_btn)
        brow.addWidget(self.retry_btn)
        brow.addStretch(1)
        mlay.addLayout(brow)
        mlay.addStretch(2)
        self.message.hide()
        lay.addWidget(self.message, 1)

        self.readout = QLabel(" ")
        lay.addWidget(self.readout)
        self.footer = QLabel("carregando…")
        self.footer.setObjectName("muted")
        self.footer.setWordWrap(True)
        lay.addWidget(self.footer)
        self.cross = plotkit.Crosshair(self.plot, self.readout)
        self.cross.extra = self._candle_text

        for sig in (
            self.mode.currentIndexChanged,
            self.interval.currentIndexChanged,
            self.ma_type.currentIndexChanged,
        ):
            sig.connect(self.redraw)
        for box in (self.log_box, self.trend_box, self.dd_box, self.brl_box, self.tr_box):
            box.toggled.connect(self.redraw)
        self.ma_edit.editingFinished.connect(self.redraw)
        self.spread.valueChanged.connect(self._on_spread)

    def _add_cmp_action(self, key: str, label: str) -> None:
        act = QAction(label, self)
        act.setCheckable(True)
        act.toggled.connect(lambda checked, k=key: self._toggle_ref(k, checked))
        self.cmp_menu.addAction(act)
        self.cmp_actions[key] = act

    # dados ----------------------------------------------------------------------------------
    def _run(
        self, fn: Callable[[Callable[[str], None]], object], done: Callable[[object], None]
    ) -> None:
        job = workers.Job(fn, f"carregando gráfico de {self.key}")
        job.signals.done.connect(done)
        job.signals.failed.connect(self._failed)
        workers.start(job)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            self.activated.emit(self.key)
        super().changeEvent(event)

    def show_message(self, text: str, *, yahoo: bool = False, retry: bool = False) -> None:
        self.glw.hide()
        self.message.show()
        self.message_text.setText(text)
        self.yahoo_btn.setVisible(yahoo)
        self.retry_btn.setVisible(retry)

    def _hide_message(self) -> None:
        self.message.hide()
        self.glw.show()

    def _failed(self, msg: str) -> None:
        self.footer.setText(f"Erro: {msg}")
        if self.history is None:
            self.show_message(f"Não foi possível carregar o histórico.\n{msg}", retry=True)

    def _load_main(self) -> None:
        key, yahoo, loader = self.key, self._enable_yahoo, self._loader
        self.footer.setText("carregando histórico…")
        self.show_message("Carregando o histórico…")

        def task(_p: Callable[[str], None]) -> object:
            try:
                return loader(key, yahoo)
            except (ProviderDisabled, MissingSeries) as exc:
                return exc  # tratado na interface

        self._run(task, self._main_loaded)

    def _on_load_problem(self, exc: Exception) -> None:
        if isinstance(exc, ProviderDisabled):
            self.show_message(
                f"{self.spec.label} vem do provedor opcional Yahoo, que está desligado.\n"
                "Ative-o para ver este gráfico.",
                yahoo=True,
            )
            self.footer.setText(
                "Yahoo: fonte não oficial, desligada nas preferências (decisão D-10)."
            )
        elif (
            isinstance(exc, MissingSeries)
            and (ids := ondemand.fetch_ids(self.key, exc.series_id))
            and not self._tried_download
        ):
            # busca só esta série, em paralelo com qualquer carga geral em andamento
            self._tried_download = True
            sid = ids[-1]
            self.show_message(
                f"Primeiro acesso: baixando {SERIES[sid].name} da fonte oficial ({SERIES[sid].source.upper()})…"
            )
            db_path = self._db_path

            def download(progress: Callable[[str], None]) -> object:
                with DataStore(db_path) as store:
                    return update_all(store, ids, progress=progress)

            job = workers.Job(download, f"baixando {sid}")
            job.signals.progress.connect(lambda m: self.footer.setText(m))
            job.signals.done.connect(lambda _r: self._load_main())
            job.signals.failed.connect(
                lambda m: self.show_message(f"Falha ao baixar a série: {m}", retry=True)
            )
            workers.start(job)
        elif isinstance(exc, MissingSeries):
            self.show_message(
                f"{self.spec.label}: {ondemand.waiting_reason(self.key)}.\n"
                "Não dá para buscar só este ativo: a fonte entrega o mercado inteiro de uma vez.",
                retry=True,
            )
        else:
            self.show_message(f"Não foi possível carregar: {exc}", retry=True)

    def _enable_yahoo_and_reload(self) -> None:
        self._enable_yahoo = True
        self.yahoo_requested.emit()
        self._load_main()

    def _main_loaded(self, hist: object) -> None:
        if isinstance(hist, Exception):
            self._on_load_problem(hist)
            return
        self._hide_message()
        assert isinstance(hist, History)
        self.history = hist
        self.tr_box.setVisible(hist.total_return is not None)
        self.mode.setCurrentIndex(1 if hist.has_ohlc else 0)
        self.mode.setEnabled(hist.has_ohlc)
        self.redraw()
        if self.spec.currency == "USD" or self.brl_box.isVisible():
            self._ensure_ref("PTAX", lambda: self._local_series("PTAX_USD"))

    def _local_series(self, series_id: str) -> pd.Series:
        with DataStore(self._db_path) as store:
            return store.get_series(series_id)

    def _ensure_ref(self, key: str, compute: Callable[[], pd.Series], label: str = "") -> None:
        if key in self.refs:
            return

        def done(series: object) -> None:
            assert isinstance(series, pd.Series)
            self.refs[key] = Reference(key, label or key, series)
            self.redraw()

        self._run(lambda _p: compute(), done)

    def _toggle_ref(self, key: str, checked: bool) -> None:
        if not checked:
            self.redraw()
            return
        if key == "REF_CDI":
            self._ensure_ref(
                key,
                lambda: ind.rebase(
                    (1 + self._local_series("CDI") / 100).cumprod(), pd.Timestamp("1900-01-01")
                ),
                "CDI",
            )
        elif key == "REF_IPCA":
            self._ensure_ref(
                key, lambda: (1 + self._local_series("IPCA") / 100).cumprod() * 100, "IPCA"
            )
        elif key == "REF_IPCA_PLUS":
            self.refs.pop(key, None)
            self._ensure_ref(key, self._ipca_plus, f"IPCA + {fmt.num(self.spread.value(), 1)}%")
        else:
            loader, yahoo = self._loader, self._enable_yahoo
            self._ensure_ref(key, lambda: loader(key, yahoo).frame["close"], HISTORY[key].label)
        self.redraw()

    def _ipca_plus(self) -> pd.Series:
        ipca = self._local_series("IPCA")
        idx = self.history.frame.index if self.history is not None else pd.DatetimeIndex([])
        return ind.ipca_plus_index(ipca, self.spread.value(), idx)

    def _on_spread(self) -> None:
        if self.cmp_actions["REF_IPCA_PLUS"].isChecked():
            self.refs.pop("REF_IPCA_PLUS", None)
            self._toggle_ref("REF_IPCA_PLUS", True)

    # desenho --------------------------------------------------------------------------------
    @property
    def _period_days(self) -> int:
        return self.periods.days

    def set_period(self, name: str) -> None:
        self.periods.select(name)

    def _auto_interval(self) -> str:
        choice = self.interval.currentText()
        if choice != "Auto":
            return {"Diário": "D", "Semanal": "W", "Mensal": "M"}[choice]
        days = self._period_days or 99999
        return "D" if days <= 2 * 365 else ("W" if days <= 10 * 365 else "M")

    def base_frame(self) -> pd.DataFrame:
        """OHLC do ativo; com Proventos marcado, a versão de retorno total."""
        assert self.history is not None
        if self.tr_box.isChecked() and self.history.total_return is not None:
            return self.history.total_return
        return self.history.frame

    def converted_frame(self) -> pd.DataFrame:
        """Série completa, já convertida para BRL se pedido."""
        df = self.base_frame()
        if self.brl_box.isChecked() and "PTAX" in self.refs:
            fx = self.refs["PTAX"].series
            fx = fx[fx.index >= "1994-07-01"].reindex(df.index, method="ffill")
            df = df.mul(fx, axis=0).dropna(subset=["close"])
        return df

    def visible_frame(self) -> pd.DataFrame:
        return plotkit.clip_period(self.converted_frame(), self._period_days)

    def _ma_periods(self) -> list[int]:
        out = []
        for part in self.ma_edit.text().replace(";", ",").split(","):
            part = part.strip()
            if part.isdigit() and 1 < int(part) < 2000:
                out.append(int(part))
        return out[:4]

    def comparing(self) -> list[str]:
        return [k for k, a in self.cmp_actions.items() if a.isChecked() and k in self.refs]

    def redraw(self) -> None:
        if not shiboken6.isValid(self.plot) or not shiboken6.isValid(self.plot.getViewBox()):
            return  # janela fechada antes de um carregamento em segundo plano terminar
        if self.history is None or self.history.frame.empty:
            if self.history is not None:
                self.footer.setText("Série vazia.")
            return
        self.plot.clear()
        self.plot.legend.clear()
        self.dd_plot.clear()
        df_full = self.visible_frame()
        refs_now = [self.refs[k].series.dropna() for k in self.comparing()]
        refs_now = [r for r in refs_now if not r.empty]
        if refs_now and not df_full.empty:
            # comparação só a partir da primeira data em que todas as séries existem
            common = max([df_full.index[0], *(r.index[0] for r in refs_now)])
            if (
                self.spec.currency == "BRL"
                or self.brl_box.isChecked()
                or any(k.startswith("REF_") for k in self.comparing())
            ):
                common = max(common, pd.Timestamp("1994-07-01"))  # evita moedas antigas
            df_full = df_full[df_full.index >= common]
        interval = self._auto_interval()
        df = ind.resample_ohlc(df_full, interval)
        if df.empty:
            return
        compare = self.comparing()
        mode = self.base.mode
        if compare and mode == plotkit.BASE_NONE:
            mode = plotkit.BASE_PERIOD  # comparar exige base comum
            self.base.blockSignals(True)
            self.base.set_mode(mode)
            self.base.blockSignals(False)
        normalize = mode != plotkit.BASE_NONE
        close = df["close"]
        start = df.index[0]
        full_first = self.converted_frame()["close"].dropna()
        base_date = start if mode == plotkit.BASE_PERIOD else full_first.index[0]
        base_value = close.iloc[0] if mode == plotkit.BASE_PERIOD else full_first.iloc[0]
        scale = 100.0 / base_value if normalize else 1.0
        self._base_desc = plotkit.base_description(mode, base_date)
        # eixo de pregões (como TradingView): uma posição por barra, sem fins de semana/feriados
        x = np.arange(len(df), dtype=float)
        for plot in (self.plot, self.dd_plot):
            axis = plot.getAxis("bottom")
            if isinstance(axis, plotkit.SessionAxis):
                axis.set_dates(df.index)
        log = self.log_box.isChecked() and bool((close > 0).all())
        self.plot.setLogMode(y=log)
        self._drawn: dict[str, tuple[pd.Series, str]] = {}
        self._df = df * scale if normalize else df

        if self.mode.currentText() == "Candles" and self.history.has_ohlc and not log:
            width = 1.0  # uma barra
            self.plot.addItem(
                CandlestickItem(
                    x,
                    df["open"].to_numpy() * scale,
                    df["high"].to_numpy() * scale,
                    df["low"].to_numpy() * scale,
                    close.to_numpy() * scale,
                    width,
                )
            )
        else:
            self.plot.plot(
                x,
                close.to_numpy() * scale,
                pen=pg.mkPen(theme.ACCENT, width=1.6),
                name=self.spec.label,
            )
        self._drawn[self.spec.label] = (close * scale, theme.ACCENT)

        ma_fn = ind.sma if self.ma_type.currentText() == "MMS" else ind.ema
        full_close = ind.resample_ohlc(
            self.base_frame() if not self.brl_box.isChecked() else df_full, interval
        )["close"]
        for color, n in zip(MA_COLORS, self._ma_periods(), strict=False):
            ma = ma_fn(full_close, n).reindex(df.index) * scale
            label = f"{self.ma_type.currentText()} {n}"
            self.plot.plot(x, ma.to_numpy(), pen=pg.mkPen(color, width=1.1), name=label)
            self._drawn[label] = (ma, color)

        if self.trend_box.isChecked():
            fit, growth = ind.log_trend(close * scale)
            if not fit.empty:
                label = f"Tendência ({fmt.num(growth, 1)}% a.a.)"
                self.plot.plot(
                    plotkit.positions(pd.DatetimeIndex(fit.index), df.index),
                    fit.to_numpy(),
                    pen=pg.mkPen("#8b949e", width=1, style=Qt.PenStyle.DashLine),
                    name=label,
                )
                self._drawn[label] = (fit, "#8b949e")

        for color, k in zip(CMP_COLORS, compare, strict=False):
            ref = self.refs[k]
            # ancora a referência no valor da série principal na primeira data exibida
            anchor = float(close.iloc[0] * scale)
            rb = ind.rebase(ref.series, start, base=anchor)
            # alinha aos pregões do ativo principal (repete o último valor quando falta o dia)
            rb = rb.reindex(rb.index.union(df.index)).ffill().reindex(df.index).dropna()
            label = (
                ref.label if k != "REF_IPCA_PLUS" else f"IPCA + {fmt.num(self.spread.value(), 1)}%"
            )
            self.plot.plot(
                plotkit.positions(pd.DatetimeIndex(rb.index), df.index),
                rb.to_numpy(),
                pen=pg.mkPen(color, width=1.3),
                name=label,
            )
            self._drawn[label] = (rb, color)

        if self.dd_box.isChecked():
            dd = ind.drawdown(close)
            self.dd_plot.plot(
                x,
                dd.to_numpy(),
                pen=pg.mkPen(theme.DOWN),
                fillLevel=0,
                brush=pg.mkBrush(229, 83, 75, 60),
            )
            self.dd_plot.show()
        else:
            self.dd_plot.hide()

        self.cross.set_series(self._drawn)
        self.cross.attach()
        self.plot.enableAutoRange()
        self._update_footer(df, interval, normalize)

    def _update_footer(self, df: pd.DataFrame, interval: str, normalized: bool) -> None:
        assert self.history is not None
        close = df["close"]
        total = (close.iloc[-1] / close.iloc[0] - 1) * 100
        growth = ind.cagr(close)
        cur = "BRL" if self.brl_box.isChecked() else self.spec.currency
        names = {"D": "diário", "W": "semanal", "M": "mensal"}
        parts = [
            f"{df.index[0]:%d/%m/%Y} a {df.index[-1]:%d/%m/%Y}",
            f"variação {fmt.signed_pct(total)}",
            f"{fmt.num(growth, 2)}% a.a." if not np.isnan(growth) else "",
            f"intervalo {names[interval]}",
            f"moeda {cur}",
            self._base_desc if normalized else "",
            f"Fonte: {self.history.source}",
            self.history.note,
        ]
        if (
            self.comparing()
            and cur == "USD"
            and any(k.startswith("REF_") for k in self.comparing())
        ):
            parts.append(
                "atenção: CDI/IPCA são em BRL; marque 'Em BRL' para comparar na mesma moeda"
            )
        self.footer.setText(" · ".join(p for p in parts if p))

    def _candle_text(self, when: pd.Timestamp) -> str:
        if self.mode.currentText() != "Candles" or not hasattr(self, "_df"):
            return ""
        k = self._df.index.searchsorted(when, side="right") - 1
        if k < 0:
            return ""
        row = self._df.iloc[k]
        if np.isnan(row["open"]):
            return ""
        n = plotkit.plain_number
        return (
            f"A {n(row['open'])} · Máx {n(row['high'])} · Mín {n(row['low'])} · F {n(row['close'])}"
        )
