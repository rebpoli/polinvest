# 02 — Especificação inicial (v0.1)

> Status: **rascunho para discussão**. Decisões em aberto estão na seção 9.
> Base técnica: `01-fundamentos.md`.

## 1. Visão

**Polinvest** é um software livre que ajuda uma pessoa a **planejar, construir e acompanhar** sua carteira
de investimentos com base em **números, histórico e gestão de risco** — sem vender produto, sem comissão
e sem conflito de interesses.

Ele não diz "compre o fundo X". Ele diz: *"dado seu perfil e suas metas, uma alocação de 40% pós-fixado,
25% IPCA+, 20% ações Brasil e 15% exterior tem tal histórico de perdas, tal probabilidade de atingir suas metas,
e é por isso que ela foi escolhida — aqui está o cálculo"*.

## 2. Princípios inegociáveis

| # | Princípio | Consequência prática |
|---|---|---|
| P1 | **Sem conflito de interesses** | Nenhuma receita de emissores/distribuidores; nada de links de afiliado; recomendação de **classes e ETFs/índices**, nunca de ações avulsas; inclusão de um ETF no universo só por critérios objetivos e públicos (custo, liquidez, tracking error, histórico). |
| P2 | **Transparência total** | Todo número mostra método, período, fonte de dado e premissas. Metodologia documentada publicamente. |
| P3 | **Reprodutibilidade** | Cada relatório registra versão do software, *hash* do snapshot de dados e parâmetros; deve ser possível recalculá-lo bit a bit. |
| P4 | **Robustez antes de sofisticação** | Métodos padrão não dependem de retornos esperados estimados; métodos sofisticados só com validação fora da amostra e comparação contra 1/N. |
| P5 | **Privacidade / local-first** | Dados do usuário ficam na máquina dele por padrão; nenhuma telemetria sem opt-in. |
| P6 | **Planejamento antes de produto** | Dívidas, reserva e proteção vêm antes de alocação de risco. |
| P7 | **Honestidade sobre incerteza** | Resultados apresentados como faixas/probabilidades, nunca como promessa; limitações dos dados explícitas. |
| P8 | **Educacional** | Cada recomendação explica o "porquê" e linka para a fundamentação. |
| P9 | **Simplicidade como objetivo** | O número máximo de ativos/fundos é uma entrada do usuário; em empate, vence a carteira mais simples. |

## 3. Público e personas

| Persona | Situação | Necessidade principal |
|---|---|---|
| **Iniciante endividado** | dívida cara, sem reserva | ordem de prioridades, não carteira |
| **Acumulador** | 25–50 anos, renda estável, aporta mensalmente | alocação por metas, rebalanceamento com aportes |
| **Renda volátil** | autônomo/empresário | reserva maior, menos ações, liquidez |
| **Pré-aposentado** | 50–65 anos | reduzir risco de sequência, transição |
| **Usufruto** | vive da carteira | taxa de retirada sustentável, buckets, longevidade |
| **Investidor técnico** | sabe programar/estatística | biblioteca, CLI, métodos avançados, auditoria |

Escopo: **investidor pessoa física residente no Brasil, com acesso a mercados internacionais** (EUA primeiro; Europa, emergentes e cripto como classes adicionais). Toda análise pode ser vista em **BRL ou USD**.

## 4. Fluxo principal do usuário

```
[1 Diagnóstico] → [2 Pré-requisitos] → [3 Perfil de risco] → [4 Metas] → [5 IPS]
       → [6 Alocação estratégica] → [7 Simulação] → [8 Implementação] → [9 Acompanhamento/Rebalanceamento]
                                                                              ↑__________________|
```

1. **Diagnóstico** — renda, gastos, patrimônio, dívidas, carteira atual (importada).
2. **Pré-requisitos** — checklist: dívidas caras, reserva de emergência (meses calculados pela estabilidade da renda), seguros. Bloqueia/alerta antes de seguir.
3. **Perfil de risco** — rótulo tradicional + sliders de faixas (volatilidade, drawdown, potencial) + simplicidade; o gráfico de faixa esperada reage em tempo real. Questionário e capacidade calculada sugerem o ponto de partida.
4. **Metas** — cada meta com valor, prazo, prioridade, flexibilidade. Metas de curto prazo (< 2–3 anos) vão para renda fixa casada com o prazo.
5. **IPS** — documento gerado (Markdown/PDF) com objetivos, risco, restrições, alocação-alvo, bandas e política de rebalanceamento.
6. **Alocação estratégica** — otimizador em grade de 5% sobre o histórico → carteiras candidatas com aderência por janelas de 5/10/20/30 anos; o usuário escolhe uma.
7. **Simulação** — backtest histórico + Monte Carlo; probabilidade de atingir cada meta; pior cenário histórico em R$.
8. **Implementação** — tradução de classes em instrumentos elegíveis por critérios objetivos; plano de aportes.
9. **Acompanhamento** — desvio vs. alvo, sugestões de rebalanceamento (preferencialmente via aportes), revisão anual do IPS.

## 5. Requisitos funcionais

### RF-1 Dados de mercado (detalhado em `04-base-de-dados.md`)
- RF-1.1 Adaptadores para: BCB SGS (CDI, Selic, IPCA, PTAX), Tesouro Direto, B3 (estatísticas de índices, COTAHIST), CVM (informe diário), ANBIMA (IMA do dia, para validação), IBGE SIDRA, Ken French.
- RF-1.0 **Base local em camadas** (RAW → normalizada → derivada → snapshot), com arquivos originais guardados e uso 100% offline.
- RF-1.2 Cache local versionado (snapshot imutável com *hash*), atualização incremental.
- RF-1.3 Validação: lacunas, outliers, dias úteis (calendário ANBIMA/B3), consistência com valores publicados.
- RF-1.4 Séries derivadas: retornos diários/mensais, nominais e **reais**, em BRL (conversão cambial de ativos externos).
- RF-1.5 Registro de procedência (fonte, data de coleta, licença) por série.

### RF-2 Análise de carteira (raio-X)
- RF-2.1 Importar carteira (CSV padrão; depois extratos de corretoras/B3).
- RF-2.2 Mapear cada posição para uma classe de ativo e um *proxy* de índice.
- RF-2.3 Métricas: retorno (nominal, real, vs. CDI), volatilidade, drawdown máx. e duração, VaR/CVaR, Sortino, Sharpe vs. CDI, correlações, contribuição ao risco.
- RF-2.4 Custos: taxa de administração/performance, impacto estimado no longo prazo.
- RF-2.5 Concentração: por emissor, por instituição (limite FGC), por classe, por moeda.

### RF-3 Perfil do investidor (detalhado em `05-perfil-e-otimizacao.md`)
- RF-3.0 **Duas formas sincronizadas de declarar o perfil**: rótulo tradicional (Ultraconservador → Agressivo) **e** *sliders* com faixas de métricas-objetivo (volatilidade, drawdown máximo, potencial de ganho, tempo de recuperação, pior 12 meses, exposição cambial).
- RF-3.0a **Simplicidade**: número máximo de ativos/fundos na carteira.
- RF-3.0b **Gráfico de faixa esperada** que reage aos sliders em tempo real: cone de rentabilidade ao longo do tempo (sombra proporcional à volatilidade), linha de drawdown máximo, sobreposto a trajetórias históricas reais.
- RF-3.0c Aviso de incoerência quando a combinação de faixas nunca foi atingida no histórico do universo escolhido.
- RF-3.1 Questionário de tolerância baseado em instrumento validado (licença a verificar) ou próprio, com psicometria documentada.
- RF-3.2 Cálculo de capacidade de risco a partir de dados objetivos (horizonte, renda e estabilidade, reserva, patrimônio/gastos, dependentes, capital humano).
- RF-3.3 Questionário e capacidade sugerem um rótulo e faixas iniciais para os sliders; alerta quando a escolha nos sliders excede a capacidade calculada.
- RF-3.4 Avaliação de conhecimento/experiência (alinhada à CVM 30).

### RF-4 Metas e IPS
- RF-4.1 Cadastro de metas (valor real em R$ de hoje, prazo, prioridade, flexibilidade).
- RF-4.2 Geração do IPS versionado (histórico de revisões).

### RF-5 Construção de carteira (detalhado em `05-perfil-e-otimizacao.md`)
- RF-5.0 **Otimizador em grade com dados históricos**: todas as carteiras com pesos em múltiplos de 5%, de 1 a `k` ativos (simplicidade); filtro pelas faixas do perfil; ranking; fronteira de Pareto (potencial × drawdown × simplicidade).
- RF-5.0a **Aderência por janelas de 5, 10, 20 e 30 anos**: % do tempo em que cada carteira ficou dentro da faixa esperada, % de janelas que respeitaram o drawdown máximo, nº de janelas independentes; "dados insuficientes" quando for o caso.
- RF-5.0b Proteções contra sobreajuste: robustez de vizinhança, validação fora da amostra, número de tentativas exibido, comparação com 1/N.
- RF-5.1 Universo de **ETFs, índices e grupos de ações** (Brasil e EUA) + títulos do Tesouro e caixa; sem ações avulsas. Histórico curto de ETF estendido pelo índice de referência menos a taxa.
- RF-5.2 Carteiras-modelo de referência por nível de risco (pesos documentados e justificados).
- RF-5.3 Métodos: 1/N, inverso da volatilidade, ERC/risk budgeting, HRP, mínima variância com *shrinkage* (Ledoit-Wolf); avançados: média-variância/CVaR com restrições, Black-Litterman.
- RF-5.4 Restrições: mín./máx. por classe, liquidez, limite de exterior, limite de crédito privado, FGC.
- RF-5.5 Validação *walk-forward* e comparação obrigatória com 1/N e com a carteira-modelo.

### RF-6 Simulação (**eixo central da interface**)
- RF-6.0 Toda simulação roda sobre **dados históricos reais** da base local e mostra período, fontes e snapshot.
- RF-6.1 Backtest com aportes/resgates, custos e impostos, rebalanceamento configurável.
- RF-6.1a **Janelas móveis**: a mesma estratégia iniciada em cada mês do histórico → distribuição de resultados, pior caso, tempo de recuperação.
- RF-6.1b Comparação lado a lado de 2 a 4 carteiras no mesmo período/snapshot.
- RF-6.2 Monte Carlo por **block bootstrap** (preserva autocorrelação e regimes) e, opcionalmente, modelos paramétricos com caudas pesadas.
- RF-6.3 Probabilidade de sucesso por meta; distribuição de patrimônio final (percentis).
- RF-6.4 Fase de usufruto: regras de retirada (fixa real, percentual, *guardrails*), risco de sequência, longevidade.
- RF-6.5 Testes de estresse com cenários históricos brasileiros e internacionais (2002, 2008, 2015–16, 2020, 2022, dot-com 2000–02, etc.).
- RF-6.6 **Estratégias de aporte** (simuladas sobre o mesmo histórico para comparar carteiras e formas de investir):
  | Estratégia | Descrição |
  |---|---|
  | Pontual (*lump sum*) | valor único numa data |
  | Recorrente | valor fixo com periodicidade configurável (semanal, mensal, trimestral, anual) e dia do mês |
  | Recorrente corrigido | aporte reajustado por IPCA/CPI ou por crescimento salarial |
  | Pontual + recorrente | aporte inicial e depois recorrente |
  | Parcelado (DCA de entrada) | valor único dividido em N parcelas, para comparar com a aplicação pontual |
  | *Value averaging* | aporte variável para manter uma trajetória-alvo de patrimônio |
  | Rebalanceamento via aporte | o aporte vai para as classes abaixo do alvo |
  | Fluxo personalizado | lista de datas e valores (aportes e resgates), importável por CSV |
  | Retiradas | valor fixo real, percentual do saldo, *guardrails* (fase de usufruto) |
  Para cada combinação carteira × estratégia: patrimônio final, total aportado, **TIR (retorno ponderado pelo dinheiro)** e **TWR (retorno ponderado pelo tempo)**, drawdown em R$/US$ e tempo de recuperação.

### RF-10 Multimercado e multimoeda
- RF-10.1 Universo de classes inclui Brasil e exterior: ações EUA (S&P 500, Nasdaq-100, total market), ações globais/desenvolvidos/emergentes, Treasuries (curto/longo/TIPS), ouro, bitcoin, além das classes brasileiras.
- RF-10.2 **Moeda de exibição** (BRL ou USD), alternável em qualquer tela: carteira, gráficos, métricas e simulações.
- RF-10.3 Conversão com câmbio diário oficial (PTAX) no histórico; cotação de mercado no painel do dia.
- RF-10.4 **Retorno real na moeda escolhida**: BRL deflacionado pelo IPCA e USD pelo CPI-U (BLS).
- RF-10.5 Taxa livre de risco conforme a moeda: CDI (BRL) e T-bill de 3 meses (USD).
- RF-10.6 Decomposição do retorno de ativos externos em **retorno do ativo + efeito cambial**.
- RF-10.7 Escolha de exposição cambial: ativo externo com ou sem hedge (hedge modelado pelo diferencial de juros CDI − T-bill).

### RF-11 Índices sintéticos
O usuário compõe novas séries a partir das existentes; elas se comportam como qualquer outra série (gráfico, simulação, benchmark):
- RF-11.1 **Taxa + spread**: CDI + x%, IPCA + x%, CPI + x% (benchmarks de metas reais).
- RF-11.2 **Conversão de moeda**: S&P 500 em BRL, Ibovespa em USD, com ou sem hedge.
- RF-11.3 **Cestas** com pesos fixos e regra de rebalanceamento (ex.: 60/40 global, "IMA-B + IFIX 50/50").
- RF-11.4 **Alavancagem/inversão e custo**: retorno × k e taxa de administração descontada (simular um ETF real).
- RF-11.5 **Encadeamento de proxies** para estender histórico (ex.: proxy do IMA-B antes de 2005 → IMA-B oficial depois), com a emenda marcada no gráfico.
- RF-11.6 Definição salva como **receita declarativa** (YAML) versionada e compartilhável; o cálculo é reprodutível a partir da receita + snapshot.

### RF-12 Mercado futuro e expectativas
- RF-12.1 **Contratos futuros** como séries consultáveis: Ibovespa futuro (IND/WIN), dólar futuro (DOL/WDO), **curva de DI futuro** (DI1); EUA: E-mini S&P 500, Nasdaq e Treasuries.
- RF-12.2 **Curvas de juros**: prefixada e real (DI1/ETTJ ANBIMA) e Treasuries; gráfico da curva hoje vs. datas passadas.
- RF-12.3 **Expectativas de mercado** (boletim Focus do BCB: IPCA, Selic, câmbio, PIB) como séries, para premissas de simulação.
- RF-12.4 Séries contínuas de futuros (rolagem por vencimento, ajuste documentado), usadas para hedge e retorno de excesso.

### RF-13 Painel de mercado do dia (lateral direita)
- RF-13.1 Painel fixo à direita, recolhível, com os principais indicadores: **IBOV, USDBRL, BTCUSD, SPX**, Nasdaq, DXY, EURBRL, ouro, CDI/Selic, DI1 janeiro do próximo ano, Treasury 10 anos, ES futuro.
- RF-13.2 Para cada um: último valor, variação do dia (% e absoluta), mini-gráfico (*sparkline*) de 30 dias e horário da cotação, com indicação **"atrasado/encerrado"**.
- RF-13.3 Lista configurável (adicionar/remover/reordenar); clicar abre a série no explorador.
- RF-13.4 Atualização periódica configurável (padrão 60 s), em *thread* separada; offline mostra o último valor com o horário.
- RF-13.5 Cotações do dia ficam num **cache efêmero**, separado da base histórica. Os fechamentos diários oficiais entram na base pelo fluxo normal de atualização.

### RF-7 Tributação, custos e rebalanceamento
- RF-7.1 Motor fiscal **versionado por data de vigência** (regras como dados, não código espalhado).
- RF-7.2 Rebalanceamento por bandas (absolutas/relativas) e calendário; prioridade para rebalancear com aportes; estimativa de IR de cada venda.
- RF-7.3 Plano de ordens sugerido (classe → valor), sem indicar distribuidor.

### RF-8 Implementação (seleção de instrumento)
- RF-8.1 Para cada classe, listar instrumentos elegíveis (Tesouro, ETFs, fundos) ordenados por critérios objetivos públicos: custo total, tracking error vs. índice, liquidez, patrimônio, garantias.
- RF-8.2 Nenhum ranking pago, patrocinado ou "parceiro".

### RF-9 Relatórios
- RF-9.1 Relatório HTML/PDF com metodologia, premissas, fontes e *hash* de reprodução.
- RF-9.2 Glossário e explicações educativas embutidas.

## 6. Modelo técnico

### 6.1 Arquitetura (proposta)
```
polinvest/
├── core/            # tipos de domínio, sem I/O (perfil, metas, carteira, IPS)
├── data/            # adaptadores de fontes + cache/snapshots (parquet/duckdb)
├── analytics/       # métricas de risco e retorno
├── construction/    # métodos de alocação (wrappers sobre skfolio/cvxpy)
├── simulation/      # backtest, estratégias de aporte, Monte Carlo, usufruto
├── synthetic/       # motor de índices sintéticos (receitas YAML → séries)
├── fx/              # moedas, conversão, hedge, deflatores por moeda
├── quotes/          # cotações do dia para o painel (cache efêmero)
├── tax/             # motor fiscal com regras versionadas (YAML/TOML)
├── profile/         # questionários, capacidade, combinação
├── report/          # IPS e relatórios (Jinja → HTML/PDF)
├── cli/             # linha de comando (automação, testes, usuários técnicos)
└── gui/             # app desktop PySide6 (Qt): camada fina sobre o núcleo
```
- **Núcleo puro e determinístico** (funções sem efeito colateral, semente explícita em toda aleatoriedade).
- Fronteira de I/O isolada em `data/`, `cli/` e `gui/`.
- A GUI **não contém lógica financeira**: só chama o núcleo. Tudo o que a GUI faz também é testável sem ela.
- Cálculos longos (download de dados, Monte Carlo) rodam em *threads* de trabalho (`QThreadPool`) para não travar a interface.
- Metodologia e regras (carteiras-modelo, regras fiscais, questionário) como **dados versionados**, revisáveis em PR.

### 6.2 Stack sugerida
- **Python 3.12+** (ecossistema quantitativo: numpy, pandas/polars, scipy, cvxpy, skfolio); **Numba** para os laços do otimizador em grade e das janelas móveis.
- Armazenamento local: Parquet + DuckDB.
- Qualidade: pytest + hypothesis (testes de propriedade), mypy/pyright, ruff; CI no GitHub Actions.
- Docs: MkDocs Material com a metodologia publicada.
- **Interface gráfica: PySide6 (Qt 6, licença LGPL)**: multiplataforma, madura, com componentes de tabela/formulário/assistente.
- Gráficos: **pyqtgraph** (interativo e rápido para séries longas) e matplotlib embutido para gráficos de relatório.
- **Plataforma de desenvolvimento e uso inicial: Linux / WSL2** (a GUI aparece no Windows via WSLg). Instalação com `uv`/`pip` num ambiente virtual.
- Empacotamento Windows nativo (**PyInstaller** + **Inno Setup**, build no runner `windows-latest`) fica para uma fase posterior. Como o código é o mesmo, a regra é não usar nada específico de Linux: caminhos via `platformdirs`, sem chamadas de shell.

### 6.3 Métodos de alocação — política padrão
0. **Otimizador em grade** (5%, cardinalidade ≤ k) filtrado pelas faixas do perfil, com aderência por janelas e robustez de vizinhança: é o método principal exibido ao usuário.
1. Carteira-modelo de referência do nível de risco (âncora transparente).
2. Ajuste por capital humano / horizonte / metas.
3. Comparação com ERC e HRP sobre as mesmas classes.
4. Métodos que usam retorno esperado: só em modo avançado, com intervalos de incerteza e validação.

### 6.4 Convenções de cálculo
- Ano = 252 dias úteis (padrão ANBIMA) para séries BR; calendários B3, NYSE e 24×7 (cripto) separados; junção de séries de mercados diferentes só após alinhamento explícito (ex.: último preço disponível até o fechamento BR, ou frequência mensal).
- Retornos logarítmicos internamente; apresentados como simples.
- Taxa livre de risco = CDI (BRL) / T-bill 3m (USD). Meta real = IPCA + x% ou CPI + x%.
- Período padrão de estatísticas: desde 2000 (pós-câmbio flutuante/metas de inflação), sempre exibido.
- Câmbio histórico: PTAX venda do BCB (série 1). Retornos em outra moeda: `(1 + r_ativo) × (1 + r_câmbio) − 1`.
- Toda série tem uma moeda nativa; a conversão é feita na hora da análise, sem gravar séries convertidas na base.

### 6.5 Layout da interface

```
┌──────────────────────────────────────────────────────────────────────────────────┐
│ Polinvest   [Moeda: BRL ▾ | USD]  [Nominal | Real]  [Snapshot 2026-12-21 ✓]       │
├────────────┬─────────────────────────────────────────────────┬───────────────────┤
│ Navegação  │  Área principal                                 │ Mercado hoje   ⟳  │
│            │                                                 │ IBOV  166.686 +1,0%│
│ Dados      │  (ex.: Simulador)                               │ USDBRL 5,681 +0,1% │
│ Explorador │  ┌ Carteiras ──────┐ ┌ Estratégia de aporte ┐   │ BTCUSD 45.109 -3,0%│
│ Sintéticos │  │ A: 60/20/20 BR  │ │ R$ 1.000/mês, dia 5  │   │ SPX   ...          │
│ Simulador  │  │ B: 40 BR/60 EUA │ │ + R$ 50 mil inicial  │   │ ES fut ...         │
│ Comparar   │  └─────────────────┘ └──────────────────────┘   │ DI1F28 ...         │
│ Janelas    │  [gráfico de patrimônio A × B, escala log]      │ T10Y  ...          │
│ Futuros    │  [drawdown]                                     │ ...  (sparklines)  │
│ Carteira   │  [tabela: TIR, TWR, vol, DD máx, recuperação]   │                   │
│ Perfil/IPS │                                                 │ 13:27 · atrasado  │
├────────────┴─────────────────────────────────────────────────┴───────────────────┤
│ Período 2005-01 → 2026-11 · Fontes: BCB, Tesouro, B3, Ken French · snapshot a1b2c3 │
└──────────────────────────────────────────────────────────────────────────────────┘
```
- A **barra superior** tem os seletores globais de moeda e nominal/real, que valem para todas as telas.
- O **painel direito** (RF-13) pode ser recolhido e destacado como janela própria.
- O **rodapé** mostra sempre a procedência do que está na tela.

## 7. Requisitos não funcionais
- RNF-1 Reprodutibilidade (P3) — teste automatizado que recalcula relatórios de referência.
- RNF-2 Corretude numérica — testes "golden" contra valores publicados (ex.: retorno do IMA-B divulgado pela ANBIMA, CDI acumulado do BCB).
- RNF-3 Desempenho — Monte Carlo de 10 mil trajetórias × 40 anos mensais em < 10 s numa máquina comum.
- RNF-4 Privacidade — nenhum dado pessoal sai da máquina por padrão.
- RNF-5 Acessibilidade e linguagem simples na UI; i18n preparado (pt-BR primeiro, via Qt Linguist).
- RNF-6 Governança — toda mudança de metodologia passa por ADR (Architecture/Methodology Decision Record) com referência bibliográfica.
- RNF-7 Plataforma inicial **Linux/WSL2**; código portátil para Windows nativo e macOS. Funciona offline com o último snapshot de dados.
- RNF-8 Dados em diretório padrão do sistema via `platformdirs` (Linux: `~/.local/share/polinvest`; Windows: `%APPDATA%\Polinvest`); backup/exportação em arquivo único.
- RNF-9 (fase Windows) Instalador sem exigir Python; assinatura de código para evitar o alerta do SmartScreen.
- RNF-10 Simulador histórico responsivo: backtest de 25 anos diários < 1 s; janelas móveis de todos os meses < 5 s.
- RNF-11 Cone de faixa esperada redesenhado em < 50 ms ao mover um slider; otimizador com N = 15, k = 4 (1,4 mi carteiras) em < 30 s, com resultados parciais progressivos e cancelável.

## 8. Fora do escopo (por ora)
- Recomendação de ações individuais, *stock picking*, *market timing*, análise técnica gráfica.
- Execução de ordens ou integração transacional com corretoras.
- Planejamento sucessório/tributário complexo.

## 9. Decisões em aberto

| ID | Decisão | Opções | Recomendação inicial |
|---|---|---|---|
| D-01 | Licença | MIT/Apache-2.0 vs. **AGPL-3.0** | AGPL-3.0: impede que um distribuidor feche o código e o use como serviço com conflito de interesse |
| D-02 | Linguagem do núcleo | Python vs. outra | Python |
| D-03 | Forma de entrega | app web vs. app desktop | **Decidido:** app desktop PySide6 + CLI, desenvolvido e usado primeiro em Linux/WSL; instalador Windows depois |
| D-09 | Toolkit gráfico | PySide6 vs. PyQt6 (GPL) vs. Flet vs. Tkinter vs. pywebview | PySide6: LGPL, oficial da Qt, compatível com AGPL |
| D-04 | Enquadramento regulatório | ferramenta educacional autoexecutada vs. serviço de consultoria | educacional/autoexecutada; **parecer jurídico** antes de oferecer como serviço (Res. CVM 19) |
| D-05 | Questionário de tolerância | licenciar instrumento validado vs. criar e validar o próprio | verificar licença do Grable-Lytton; senão, criar o próprio com protocolo de validação aberto |
| D-06 | Dados de índices ANBIMA/B3/MSCI | uso direto vs. reconstrução a partir de dados abertos (Tesouro, COTAHIST) | proxies de IMA-B/IRF-M reconstruídos a partir do Tesouro Direto e validados contra o IMA do dia; índices B3 para uso local; ver `04-base-de-dados.md` |
| D-07 | Granularidade da recomendação | só classes vs. classes + instrumentos | **Decidido:** ETFs, índices e grupos de ações (BR e EUA) + Tesouro; sem ações avulsas |
| D-12 | Faixas padrão por rótulo de perfil | fixas vs. calibradas | calibradas a partir da base histórica, por moeda; ADR |
| D-13 | Frequência da otimização | mensal vs. diária | mensal (robusta e rápida); diária só para métricas finais |
| D-08 | Público e mercados | só Brasil vs. multi-país | **Decidido:** investidor brasileiro com mercados BR + internacional (EUA primeiro); moeda de exibição BRL/USD |
| D-10 | Fonte de cotações do dia e de futuros | fontes oficiais/abertas vs. Yahoo Finance | abertas onde houver (BCB, AwesomeAPI, Coinbase/Kraken); **Yahoo como provedor opcional, ligado por padrão (revisto em 12/2026) e desligável pelo usuário**, para uso pessoal, por causa dos termos de uso; ver `04-base-de-dados.md` §2.2 |
| D-11 | Significado de "índices futuros" | contratos futuros vs. projeções | especificado como **ambos** (RF-12): contratos futuros/curvas + expectativas Focus; confirmar prioridade |
