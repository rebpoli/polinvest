"""Base de cálculo (moeda e nominal/real) das telas que medem retorno e risco: Perfil, Simulador e
Otimizador. É uma só para as três (mudar numa muda nas outras); o resto do app mostra cada ativo
na moeda dele."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QWidget

from polinvest.gui import icons

REAL_LABELS = ("Nominal", "Real (descontada a inflação)")


class BasisBar(QWidget):
    changed = Signal(str, bool)  # moeda, real

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        label = QLabel("Base de cálculo:")
        label.setObjectName("muted")
        lay.addWidget(label)
        self.currency = QComboBox()
        self.currency.addItems(["BRL", "USD"])
        self.currency.setToolTip(icons.tip(
            "Moeda", "Moeda em que retornos, oscilação e quedas são medidos (os ativos na outra "
            "moeda são convertidos pela PTAX de cada dia). Vale para Perfil, Simulador e "
            "Otimizador.",
        ))  # fmt: skip
        lay.addWidget(self.currency)
        self.real = QComboBox()
        self.real.addItems(list(REAL_LABELS))
        self.real.setToolTip(icons.tip(
            "Nominal ou real", "Real: retornos descontados da inflação (IPCA em reais, CPI em "
            "dólares). Vale para Perfil, Simulador e Otimizador.",
        ))  # fmt: skip
        lay.addWidget(self.real)
        lay.addStretch(1)
        self.currency.currentTextChanged.connect(lambda _t: self._emit())
        self.real.currentIndexChanged.connect(lambda _i: self._emit())

    def _emit(self) -> None:
        self.changed.emit(self.currency.currentText(), self.real.currentIndex() == 1)

    def set_basis(self, currency: str, real: bool) -> None:
        for w in (self.currency, self.real):
            w.blockSignals(True)
        self.currency.setCurrentText(currency)
        self.real.setCurrentIndex(1 if real else 0)
        for w in (self.currency, self.real):
            w.blockSignals(False)
