"""Pizza da distribuição de uma carteira, como imagem embutida (data URI) para o painel Sobre."""

from __future__ import annotations

import html

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen

from polinvest import fmt
from polinvest.gui.workspace import PALETTE

OTHERS = "#6e7681"


def _slices(weights: list[tuple[str, float]], max_slices: int) -> list[tuple[str, float, str]]:
    items = sorted(((k, w) for k, w in weights if w > 1e-9), key=lambda kv: -kv[1])
    if len(items) > max_slices:
        rest = sum(w for _k, w in items[max_slices - 1 :])
        items = [*items[: max_slices - 1], ("Outros", rest)]
    out = []
    for i, (k, w) in enumerate(items):
        color = OTHERS if k == "Outros" else PALETTE[i % len(PALETTE)]
        out.append((k, w, color))
    return out


def pie_image(slices: list[tuple[str, float, str]], size: int = 200) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    total = sum(w for _k, w, _c in slices) or 1.0
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(QColor("#0d1117"), 1.5))
    rect = QRectF(4, 4, size - 8, size - 8)
    start = 90 * 16  # começa no topo, sentido horário
    for _k, w, color in slices:
        span = -round(w / total * 360 * 16)
        p.setBrush(QColor(color))
        p.drawPie(rect, start, span)
        start += span
    p.end()
    return img


def _data_uri(img: QImage) -> str:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")  # type: ignore[call-overload]  # o stub pede bytes; em tempo de execução é str
    return "data:image/png;base64," + bytes(ba.toBase64().data()).decode()


def pie_html(weights: list[tuple[str, float]], *, size: int = 200, max_slices: int = 10) -> str:
    """Pizza + legenda (cor, peso, nome). ``weights``: (nome, peso) com pesos somando 1."""
    slices = _slices(weights, max_slices)
    if not slices:
        return ""
    rows = "".join(
        f"<tr><td style='color:{c}; font-size:13pt'>■</td>"
        f"<td align='right'><b>{fmt.num(w * 100, 0)}%</b></td><td>{html.escape(name)}</td></tr>"
        for name, w, c in slices
    )
    return (
        f"<p align='center'><img src='{_data_uri(pie_image(slices, size))}' "
        f"width='{size}' height='{size}'></p>"
        f"<table cellspacing='3'>{rows}</table>"
    )
