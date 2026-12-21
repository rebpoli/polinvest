"""Páginas da área principal. Na F0 são descritivas: mostram o que cada fase vai entregar."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QScrollArea, QVBoxLayout, QWidget

from polinvest import __version__


@dataclass(frozen=True)
class PageSpec:
    key: str
    nav: str
    title: str
    phase: str
    summary: str
    bullets: tuple[str, ...]


PAGES: tuple[PageSpec, ...] = (
    PageSpec(
        "home",
        "Início",
        "Polinvest",
        f"versão {__version__} · F0 Fundação",
        "Planejamento de carteiras sem conflito de interesses, com base em dados históricos reais "
        "e gestão de risco. Ferramenta educacional: não é recomendação de investimento.",
        (
            '✓ F0: esta janela, o painel "Mercado hoje" à direita e o comando `polinvest quotes`',
            "F1: base de dados histórica local (Brasil + EUA), baixada da web e validada",
            "F2: explorador de séries e simulador histórico com estratégias de aporte",
            "F3: perfil por métricas com faixa esperada que reage aos sliders",
            "F4: otimizador em grade de 5% e aderência por janelas de 5/10/20/30 anos",
        ),
    ),
    PageSpec(
        "data",
        "Dados",
        "Base de dados local",
        "Fase F1",
        "Cópia local, auditável e offline das séries históricas usadas em todas as simulações.",
        (
            "Fontes: Banco Central, Tesouro Direto, B3, CVM, ANBIMA, Ken French, Shiller, US Treasury, BLS",
            "Arquivos originais guardados com hash; atualização incremental",
            "Validação automática e relatório de qualidade",
            "Snapshots imutáveis: toda simulação indica a versão dos dados usada",
        ),
    ),
    PageSpec(
        "explorer",
        "Explorador",
        "Explorador de séries",
        "Fase F2",
        "Qualquer série da base, em BRL ou USD, nominal ou real.",
        ("Escala log/linear", "Drawdowns", "Correlações em janela móvel"),
    ),
    PageSpec(
        "simulator",
        "Simulador",
        "Simulador histórico",
        "Fase F2",
        "O que teria acontecido, com dados reais.",
        (
            "Carteiras de classes/ETFs Brasil + EUA",
            "Estratégias de aporte: pontual, recorrente, DCA, value averaging, fluxo personalizado",
            "Janelas móveis: a mesma estratégia começando em cada mês do histórico",
            "Replays de crises e comparação lado a lado",
        ),
    ),
    PageSpec(
        "synthetic",
        "Sintéticos e futuros",
        "Índices sintéticos, futuros e expectativas",
        "Fase F2b",
        "Composição de novas séries e acompanhamento de curvas.",
        ("CDI + x%, IPCA + x%, S&P 500 em BRL, cestas", "Curvas DI1 e Treasuries", "Boletim Focus"),
    ),
    PageSpec(
        "profile",
        "Perfil",
        "Perfil por métricas",
        "Fase F3",
        "Rótulo tradicional e sliders de faixas, sincronizados.",
        (
            "Volatilidade, drawdown máximo, potencial de ganho, recuperação",
            "Simplicidade: número máximo de ativos",
            "Cone de rentabilidade esperada redesenhado em tempo real sobre o histórico",
        ),
    ),
    PageSpec(
        "optimizer",
        "Otimizador",
        "Otimizador em grade",
        "Fase F4",
        "Todas as carteiras com pesos múltiplos de 5% e até k ativos, avaliadas no histórico.",
        (
            "Filtro pelas faixas do perfil, fronteira de Pareto",
            "% do tempo dentro da faixa em janelas de 5, 10, 20 e 30 anos",
            "Proteções contra sobreajuste: robustez de vizinhança, fora da amostra, 1/N",
        ),
    ),
    PageSpec(
        "portfolio",
        "Minha carteira",
        "Raio-X da carteira",
        "Fase F5",
        "Importar a carteira real (BRL e USD) e compará-la com as candidatas.",
        ("Risco, concentração, custos", "Posição sobre o cone do perfil"),
    ),
)


class InfoPage(QScrollArea):
    def __init__(self, spec: PageSpec, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.spec = spec
        self.setWidgetResizable(True)
        body = QWidget()
        lay = QVBoxLayout(body)
        lay.setContentsMargins(36, 28, 36, 28)
        lay.setSpacing(10)

        title = QLabel(spec.title)
        title.setObjectName("pageTitle")
        phase = QLabel(spec.phase)
        phase.setObjectName("phase")
        summary = QLabel(spec.summary)
        summary.setWordWrap(True)
        lay.addWidget(title)
        lay.addWidget(phase)
        lay.addSpacing(6)
        lay.addWidget(summary)
        lay.addSpacing(8)
        items = "".join(f"<li style='margin-bottom:6px'>{b}</li>" for b in spec.bullets)
        bullets = QLabel(f"<ul style='margin-left:-20px'>{items}</ul>")
        bullets.setTextFormat(Qt.TextFormat.RichText)
        bullets.setWordWrap(True)
        lay.addWidget(bullets)
        lay.addStretch(1)
        self.setWidget(body)
