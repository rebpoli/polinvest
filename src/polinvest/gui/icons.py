"""Ícones vetoriais próprios (traço 24×24, estilo linha) e dicas ricas para botões.

Desenhados aqui para não depender de pacotes de ícones; cor aplicada conforme o tema e o
estado do botão (ativo = cor de destaque).
"""

from __future__ import annotations

from functools import cache

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QAbstractButton, QPushButton, QWidget

from polinvest.gui import theme

NORMAL = "#c9d1d9"
DISABLED = "#545d68"

# Só o conteúdo interno do <svg>; traço em "C" (substituído pela cor).
PATHS: dict[str, str] = {
    "plus": '<path d="M12 5v14M5 12h14"/>',
    "copy": '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h3"/>',
    "folder": '<path d="M3 6a1 1 0 0 1 1-1h5l2 2h9a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1z"/>',
    "doc": '<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4M9 12h6M9 16h6"/>',
    "gear": '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9l2.1 2.1'
    'M17 17l2.1 2.1M4.9 19.1 7 17M17 7l2.1-2.1"/>',
    "minus": '<path d="M5 12h14"/>',
    "clear": '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>',
    "save": '<path d="M5 3h11l3 3v15H5z"/><path d="M8 3v6h8M8 21v-7h8v7"/>',
    "grid": '<rect x="3" y="3" width="8" height="8"/><rect x="13" y="3" width="8" height="8"/>'
    '<rect x="3" y="13" width="8" height="8"/><rect x="13" y="13" width="8" height="8"/>',
    "refresh": '<path d="M20 11a8 8 0 0 0-14.6-4.5L3 9"/><path d="M3 4v5h5"/>'
    '<path d="M4 13a8 8 0 0 0 14.6 4.5L21 15"/><path d="M21 20v-5h-5"/>',
    "detach": '<rect x="3" y="7" width="14" height="14" rx="2"/><path d="M10 14 21 3"/>'
    '<path d="M14 3h7v7"/>',
    "attach": '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M15 9l-6 6"/>'
    '<path d="M9 10v5h5"/>',
    "line": '<path d="M3 3v18h18"/><path d="M6 15l4-5 4 3 6-7"/>',
    "candles": '<path d="M7 3v4M7 15v4M17 5v3M17 16v3"/><rect x="5" y="7" width="4" height="8" rx="1"/>'
    '<rect x="15" y="8" width="4" height="8" rx="1"/><path d="M12 6v12"/>',
    "log": '<path d="M3 3v18h18"/><path d="M6 18c3-7 6-10 14-12"/><path d="M6 12h2M6 7h2"/>',
    "accum": '<path d="M3 3v18h18"/><path d="M6 17h3v-3h3v-3h3V8h4"/><path d="M19 8V5"/>',
    "flag": '<path d="M5 21V4"/><path d="M5 4h11l-2 4 2 4H5"/>',
    "trend": '<path d="M3 3v18h18"/><path d="M6 17 20 6" stroke-dasharray="3 2.5"/>'
    '<path d="M6 14l3-3 3 2 3-5 3 1"/>',
    "drawdown": '<path d="M3 5h18"/><path d="M5 5l4 9 4-4 3 7 3-12"/>',
    "compare": '<path d="M3 3v18h18"/><path d="M6 16l4-6 4 3 6-8"/><path d="M6 18l5-3 4 1 5-4" stroke-dasharray="2.5 2"/>',
    "average": '<path d="M3 3v18h18"/><path d="M5 15c2-6 4 2 6-3s3-4 4-1 3 0 5-4" stroke-width="1.2"/>'
    '<path d="M5 14c4-1 8-3 15-6" stroke-width="2.4"/>',
    "brl": '<circle cx="12" cy="12" r="9"/><text x="12" y="16" text-anchor="middle" '
    'font-family="sans-serif" font-size="9" font-weight="700" fill="C" stroke="none">R$</text>',
    "original": '<path d="M4 20V10M10 20V4M16 20v-8M22 20H2"/>',
    "base_period": '<path d="M7 4H4v16h3M17 4h3v16h-3"/><path d="M8 15l3-4 2 2 3-4"/>',
    "base_series": '<path d="M4 21V4"/><path d="M4 4h6l-1 3 1 3H4"/><path d="M8 17l4-3 3 1 5-6"/>',
    "calendar": '<rect x="3" y="5" width="18" height="16" rx="2"/><path d="M3 10h18M8 3v4M16 3v4"/>',
    "chart": '<path d="M3 3v18h18"/><path d="M7 16l4-6 3 3 5-7"/>',
}


@cache
def _pixmap(name: str, color: str, size: int) -> QPixmap:
    body = PATHS[name].replace('"C"', f'"{color}"')
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        f'stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
        f"{body}</svg>"
    )
    renderer = QSvgRenderer(QByteArray(svg.encode()))
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    renderer.render(p, QRectF(0, 0, size, size))
    p.end()
    return pm


def icon(name: str) -> QIcon:
    """Ícone com cores por estado: normal, ativo (marcado) e desabilitado."""
    ic = QIcon()
    for size in (16, 20, 32):
        ic.addPixmap(_pixmap(name, NORMAL, size), QIcon.Mode.Normal, QIcon.State.Off)
        ic.addPixmap(_pixmap(name, theme.ACCENT, size), QIcon.Mode.Normal, QIcon.State.On)
        ic.addPixmap(_pixmap(name, DISABLED, size), QIcon.Mode.Disabled, QIcon.State.Off)
        ic.addPixmap(_pixmap(name, DISABLED, size), QIcon.Mode.Disabled, QIcon.State.On)
    return ic


def tip(title: str, body: str, hint: str = "") -> str:
    """Dica rica: título em negrito, explicação e (opcional) observação discreta."""
    html = f"<b>{title}</b><br>{body}"
    if hint:
        html += f"<br><span style='color:{theme.MUTED}'>{hint}</span>"
    return f"<div style='max-width:340px'>{html}</div>"


def decorate(button: QAbstractButton, name: str, title: str, body: str, hint: str = "") -> None:
    button.setIcon(icon(name))
    button.setIconSize(QSize(16, 16))
    button.setToolTip(tip(title, body, hint))


def toggle(
    text: str,
    name: str,
    title: str,
    body: str,
    hint: str = "",
    *,
    checked: bool = False,
    parent: QWidget | None = None,
) -> QPushButton:
    """Botão de liga/desliga com ícone (substitui caixas de marcar nas barras de gráfico)."""
    b = QPushButton(text, parent)
    b.setCheckable(True)
    b.setChecked(checked)
    b.setObjectName("toggleButton")
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    decorate(b, name, title, body, hint)
    return b


def button(
    text: str, name: str, title: str, body: str, hint: str = "", parent: QWidget | None = None
) -> QPushButton:
    b = QPushButton(text, parent)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    decorate(b, name, title, body, hint)
    return b
