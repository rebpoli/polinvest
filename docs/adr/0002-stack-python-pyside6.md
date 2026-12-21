# ADR 0002: Python + PySide6, Linux/WSL primeiro

- **Status:** aceita
- **Data:** 2026-12-21
- **Tipo:** arquitetura

## Contexto
O app é desktop, com gráficos interativos e cálculos numéricos pesados (otimizador em grade,
janelas móveis). O desenvolvimento acontece em WSL2; o Windows nativo vem depois.

## Decisão
- **Python ≥ 3.12**, pacote em `src/polinvest`, com `pyproject.toml` (hatchling).
- **PySide6** (Qt 6, LGPL) para a GUI. A GUI é uma camada fina sobre o núcleo.
- **httpx** para rede e **platformdirs** para os diretórios de dados e configuração.
- Qualidade: ruff (lint e formatação), mypy `strict`, pytest e pytest-qt (GUI sem tela no CI).
- Plataforma: Linux/WSL2. No WSL, o Qt usa o X11 do WSLg (exige `libxcb-cursor0`) e cai
  automaticamente para Wayland; o app localiza o socket em `/mnt/wslg/runtime-dir` quando
  `XDG_RUNTIME_DIR` não aponta para ele.
- Rede **fora da thread da GUI** (`QThreadPool`); falhas de um provedor não afetam os demais.

## Alternativas consideradas
- PyQt6: GPL ou licença comercial, sem vantagem técnica relevante.
- Tkinter: visual datado e componentes limitados.
- App web (FastAPI + front): descartado pelo usuário em favor de um app desktop.

## Consequências
- O empacotamento Windows (PyInstaller + Inno Setup) fica para a F9 e roda em runner Windows.
- Código portátil: nada de chamadas de shell ou caminhos fixos.

## Declaração de vínculos
Nenhum vínculo.
