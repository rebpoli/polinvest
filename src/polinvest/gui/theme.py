"""Paleta e folha de estilo. Tema escuro sóbrio; verde/vermelho só para variações."""

UP = "#3fb27f"
DOWN = "#e5534b"
MUTED = "#8b949e"
ACCENT = "#4c8dff"
# janelas e painéis (Sobre, Mercado hoje, gráfico destacado): ajuste aqui o contraste
WINDOW_TITLE_BG = "#3b434d"  # cabeçalho das janelas
WINDOW_TITLE_FG = "#f0f3f6"
WINDOW_BORDER = "#5a6571"  # borda das janelas e divisórias entre painéis

STYLESHEET = f"""
QMainWindow, QWidget {{ background: #16191d; color: #e6e6e6; font-size: 10pt; }}
QToolBar {{ background: #1d2126; border: none; border-bottom: 1px solid #2b3036; padding: 4px; spacing: 8px; }}
QStatusBar {{ background: #1d2126; color: {MUTED}; border-top: 1px solid #2b3036; }}
QListWidget#nav {{ background: #1d2126; border: none; border-right: 1px solid #2b3036; padding-top: 6px; }}
QListWidget#nav::item {{ padding: 9px 14px; border-radius: 4px; margin: 1px 6px; }}
QListWidget#nav::item:selected {{ background: #263244; color: white; }}
QListWidget#nav::item:hover:!selected {{ background: #20262e; }}
QFrame#panel {{ background: #1b1f24; border-left: 1px solid {WINDOW_BORDER}; }}
QLabel, QCheckBox, QRadioButton {{ background: transparent; }}
QFrame#panel QScrollArea, QWidget#panelBody, QFrame#quoteRow, QFrame#groupHeader {{ background: transparent; }}
QFrame#quoteRow {{ border-bottom: 1px solid #23282e; }}
QLabel#panelTitle {{ font-size: 12pt; font-weight: 600; }}
QLabel#pageTitle {{ font-size: 18pt; font-weight: 600; }}
QLabel#phase {{ color: {ACCENT}; font-weight: 600; }}
QLabel.muted, QLabel#muted {{ color: {MUTED}; font-size: 9pt; }}
QPushButton, QComboBox {{ background: #242a31; border: 1px solid #333a42; border-radius: 4px; padding: 4px 10px; }}
QPushButton:hover, QComboBox:hover {{ border-color: {ACCENT}; }}
QPushButton:checked {{ background: #263244; border-color: {ACCENT}; }}
QPushButton#periodButton {{ padding: 2px 8px; min-width: 30px; }}
QPushButton#toggleButton {{ padding: 3px 9px; }}
QToolButton#groupButton {{ border: none; background: transparent; color: {MUTED}; font-weight: 600; text-transform: uppercase; padding: 2px; }}
QToolButton#groupButton:checked {{ background: transparent; color: #c9d1d9; }}
QFrame#groupHeader {{ border-top: 1px solid #2a3038; }}
QPushButton#toggleButton:checked {{ background: #1f2f4a; border-color: {ACCENT}; color: white; }}
QToolTip {{ background: #1f242b; color: #e6edf3; border: 1px solid #3d444d; padding: 6px; }}
QToolButton {{ border: 1px solid transparent; border-radius: 4px; padding: 3px 8px; }}
QToolButton:checked {{ background: #263244; border-color: {ACCENT}; color: white; }}
QToolButton:hover:!checked {{ border-color: #333a42; }}
QCheckBox {{ color: {MUTED}; font-size: 9pt; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid #5a636e; border-radius: 3px; background: #242a31; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QScrollArea {{ border: none; }}
QDockWidget {{ color: {WINDOW_TITLE_FG}; font-weight: 600; border: 1px solid {WINDOW_BORDER}; }}
QDockWidget::title {{ background: {WINDOW_TITLE_BG}; padding: 5px 8px; border: 1px solid {WINDOW_BORDER}; }}
QDockWidget > QWidget {{ border: 1px solid {WINDOW_BORDER}; border-top: none; font-weight: normal; }}
QMainWindow::separator {{ background: {WINDOW_BORDER}; width: 3px; height: 3px; }}
QMainWindow::separator:hover {{ background: {ACCENT}; }}
QSplitter::handle {{ background: {WINDOW_BORDER}; }}
QSplitter::handle:hover {{ background: {ACCENT}; }}
"""
