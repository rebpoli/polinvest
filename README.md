# Polinvest

Aplicativo desktop (Linux/WSL primeiro, Windows depois) e software livre para **planejar carteiras de investimento sem conflito de interesses**, com base em números,
dados históricos e gestão de risco.

> [!WARNING]
> **Não é recomendação de investimento.** O Polinvest é uma ferramenta educacional e de
> transparência, fornecida **sem garantia de qualquer tipo**. **O autor não se responsabiliza por
> nada** que decorra do seu uso: perdas, decisões tomadas com base nos números, dados errados ou
> atrasados, falhas do programa. As decisões são suas. Leia o [aviso legal completo](DISCLAIMER.md).
>
> Projeto em desenvolvimento (fase F1: dados, gráficos e fundos).

## Transparência acima de tudo
A ideia do projeto é **dar transparência a todos os processos**: nada de caixa-preta.
- **Código aberto** (AGPL-3.0): qualquer pessoa pode ler, auditar, reproduzir e corrigir.
- **Cada número mostra de onde veio**: fonte, data e método. As regras de nota, classificação,
  taxa total e simulação estão na [documentação](docs/) e no código.
- **Dados originais guardados** na sua máquina: dá para conferir cada arquivo baixado.
- **Sem conflito de interesses**: nenhum dinheiro de quem vende produto financeiro
  ([política](docs/politica-conflito-de-interesses.md)).
- **Erros são esperados e corrigíveis**: transparência não garante acerto; serve para que os erros
  apareçam. Achou um? [Abra uma issue](CONTRIBUTING.md).

## Baixar e usar (Windows e Linux)

Na página [Releases](https://github.com/rebpoli/polinvest/releases):

- **Windows:** o instalador `Polinvest-…-windows-setup.exe` (não pede administrador) ou o zip
  portátil (descompacte e abra `Polinvest.exe`). Ainda sem assinatura digital: se o Windows
  mostrar "o Windows protegeu o computador", clique em *Mais informações* → *Executar assim mesmo*.
- **Linux:** descompacte o `.tar.gz` e rode `Polinvest/Polinvest`.

Nada mais precisa ser instalado. Na primeira execução o app baixa uma **base pronta** (~300 MB,
montada toda semana pelo GitHub Actions a partir das fontes públicas) e depois atualiza só o que
mudou; leva poucos minutos. Sem a base pronta, baixa direto das fontes (mais demorado; se fechar o
app, continua de onde parou). A base fica em
`%LOCALAPPDATA%\polinvest` (Windows) ou `~/.local/share/polinvest` (Linux).

**Gerar um release:** empurre uma tag `vX.Y.Z` (ex.: `git tag v0.1.0 && git push origin v0.1.0`).
O GitHub Actions (`.github/workflows/release.yml`) testa, empacota com PyInstaller
(`packaging/polinvest.spec`), monta o instalador (Inno Setup, `packaging/polinvest.iss`) e publica
tudo no Release. Tags com sufixo (`v0.1.0-rc1`) saem como pré-release.

**Base pronta:** `.github/workflows/base.yml` roda todo sábado (ou em Actions → *Base de dados
pronta* → *Run workflow*): parte da base da semana anterior, baixa o que mudou, monta
`polinvest-base-AAAAMMDD.duckdb.gz` + `manifest.json` (com SHA-256) e publica no release
`base-dados`. Localmente: `polinvest data base-construir --saida PASTA` e
`polinvest data base-instalar`.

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
- Licença: [AGPL-3.0-or-later](LICENSE) · [Aviso legal e de responsabilidade](DISCLAIMER.md)

## Princípios
- Nenhuma receita de quem vende produto financeiro.
- Todo número com método, fonte e premissas visíveis, e reproduzível.
- Métodos robustos antes de métodos sofisticados.
- Simulações sobre dados históricos reais (Brasil e exterior), em BRL ou USD, guardados numa base local auditável.
- Seus dados ficam na sua máquina.

## Privacidade e assinatura de código

- **Privacidade:** o app não coleta nem envia dados seus; só baixa dados públicos de mercado.
  Detalhes e lista de servidores em [PRIVACY.md](PRIVACY.md).
- **Assinatura:** assinatura de código gratuita fornecida por [SignPath.io](https://about.signpath.io/),
  com certificado emitido pela [SignPath Foundation](https://signpath.org/). Política, papéis e
  como conferir em [CODE_SIGNING_POLICY.md](CODE_SIGNING_POLICY.md).

## Licença e aviso legal
Copyright © 2026 Renato Poli e colaboradores.

Este programa é software livre: você pode redistribuí-lo e/ou modificá-lo sob os termos da
[GNU Affero General Public License](LICENSE), versão 3 ou (a seu critério) qualquer versão
posterior, publicada pela Free Software Foundation. Quem oferecer uma versão modificada como
serviço em rede deve disponibilizar o código-fonte dela aos usuários ([ADR 0001](docs/adr/0001-licenca-agpl.md)).

Este programa é distribuído na esperança de ser útil, mas **SEM NENHUMA GARANTIA**, nem mesmo a
garantia implícita de COMERCIABILIDADE ou de ADEQUAÇÃO A UM PROPÓSITO ESPECÍFICO. **O autor e os
colaboradores não se responsabilizam por quaisquer perdas ou danos** decorrentes do uso. Veja o
[DISCLAIMER.md](DISCLAIMER.md) para os detalhes: não é recomendação de investimento, dados de
terceiros podem conter erros e os termos de uso de cada fonte são de sua responsabilidade.
