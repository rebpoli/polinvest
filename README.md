# Polinvest

Aplicativo desktop (Linux/WSL primeiro, Windows depois) e software livre para **planejar carteiras de investimento sem conflito de interesses**, com base em números,
dados históricos e gestão de risco.

> ⚠ Projeto em desenvolvimento (fase F0 concluída). Ferramenta educacional: não é recomendação de investimento.

## Rodando (Linux / WSL2)
```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
sudo apt install -y libxcb-cursor0     # recomendado para a GUI no WSL

.venv/bin/polinvest-gui                # app desktop
.venv/bin/polinvest quotes             # indicadores do dia no terminal
.venv/bin/polinvest quotes --yahoo     # inclui IBOV, S&P 500, futuros (provedor opcional)
.venv/bin/polinvest paths              # onde ficam dados e configuração
```

## Documentação
1. [Fundamentos técnicos](docs/01-fundamentos.md): síntese da pesquisa (CFA, CVM, ANBIMA, literatura acadêmica) com fontes.
2. [Especificação inicial](docs/02-especificacao.md): princípios, personas, requisitos, arquitetura e decisões em aberto.
3. [Roadmap incremental](docs/03-roadmap.md): fases F0–F10, MVP e riscos.
4. [Base de dados histórica local](docs/04-base-de-dados.md): fontes verificadas, camadas, validação e uso nas simulações.
5. [Perfil por métricas e otimizador](docs/05-perfil-e-otimizacao.md): sliders de faixas, simplicidade, faixa esperada, grid de 5% e aderência por janelas.

## Projeto
- [Como contribuir](CONTRIBUTING.md) · [Código de conduta](CODE_OF_CONDUCT.md) · [Política de conflito de interesses](docs/politica-conflito-de-interesses.md) · [Decisões (ADRs)](docs/adr/)
- Licença: [AGPL-3.0-or-later](LICENSE)

## Princípios
- Nenhuma receita de quem vende produto financeiro.
- Todo número com método, fonte e premissas visíveis, e reproduzível.
- Métodos robustos antes de métodos sofisticados.
- Simulações sobre dados históricos reais (Brasil e exterior), em BRL ou USD, guardados numa base local auditável.
- Seus dados ficam na sua máquina.
