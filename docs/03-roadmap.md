# 03 — Planejamento de desenvolvimento incremental

> Cada fase entrega algo **utilizável e testável sozinho**. Prioridades:
> (1) uma **base de dados histórica local confiável**; (2) uma interface centrada em **simulação com dados reais**.
> Plataforma: **Linux/WSL2** primeiro; Windows nativo no fim.
> Estimativas assumem 1 desenvolvedor em tempo parcial; servem para ordenar, não para prometer prazos.

## Visão geral

| Fase | Nome | Entrega para o usuário | Depende de |
|---|---|---|---|
| F0 | Fundação | repositório, CI, janela PySide6 vazia rodando no WSL | — |
| F1 | **Base de dados local** | `polinvest data update` baixa, valida e guarda o histórico BR + EUA | F0 |
| F2 | **Explorador + simulador histórico** | GUI multimoeda: séries, carteiras × estratégias de aporte, painel do dia | F1 |
| F2b | Sintéticos, futuros e expectativas | índices compostos, curvas DI/Treasury, futuros, Focus | F2 |
| F3 | **Perfil por métricas + faixa esperada** | rótulo + sliders + simplicidade; cone que reage em tempo real sobre o histórico | F2 |
| F4 | **Otimizador em grade + aderência** | carteiras candidatas (5%, ≤ k ativos) e % do tempo na faixa em janelas de 5/10/20/30 anos | F3 |
| F5 | Raio-X da carteira | importar a carteira real, analisar e comparar com as candidatas | F2, F4 |
| F6 | Planejamento e IPS | pré-requisitos, questionário, capacidade, metas, IPS em PDF | F3 |
| F7 | Metas e Monte Carlo | probabilidade de atingir metas (bootstrap histórico), usufruto | F4 |
| F8 | Tributação e rebalanceamento | plano de ordens com IR estimado | F4, F5 |
| F9 | Distribuição Windows | instalador nativo, polimento | — |
| F10 | Avançado | cestas de ações personalizadas, Black-Litterman, previdência, fatores | — |

**MVP (v0.1)** = F0 + F1 + F2 + F3 + F4: um app que roda no Linux/WSL, mantém sua própria base histórica
(Brasil + EUA, ETFs e índices), mostra o mercado do dia, deixa o usuário declarar perfil, faixas e simplicidade
vendo a faixa esperada sobre dados reais, e encontra as carteiras que historicamente entregaram isso,
com aderência medida por janelas de 5/10/20/30 anos, em BRL ou USD.
**v0.1.x** = + F2b. **v0.2** = + F5 + F6. **v0.3** = + F7 + F8.

---

## F0 — Fundação ✅ (concluída em 21/12/2026)
- [x] D-01 licença AGPL-3.0 (ADR 0001); D-02 Python e D-03 desktop PySide6 (ADR 0002).
- [x] Pacote `polinvest` (`pyproject.toml`, hatchling); ruff, mypy strict, pytest, pytest-qt; CI no GitHub Actions (Ubuntu).
- [x] Janela PySide6 (`polinvest-gui`): navegação lateral, barra de moeda e nominal/real, páginas das próximas fases, rodapé de procedência.
- [x] **Painel "Mercado hoje"** com dados reais (AwesomeAPI, Kraken, BCB; Yahoo opcional), mini-gráficos de 30 dias e atualização em segundo plano. Adiantado da F2 para que a F0 já tenha algo útil para testar.
- [x] CLI `polinvest quotes | paths`.
- [x] `CONTRIBUTING`, código de conduta, política de conflito de interesses, ADRs 0001–0003.
- [ ] Cadastro do pacote `uv` (adiado: `venv` + `pip` atendem; `uv` não está instalado no ambiente).

**Como testar:** `.venv/bin/polinvest-gui` (marque "Ativar provedor opcional Yahoo" para ver IBOV e S&P 500) e `.venv/bin/polinvest quotes`.

## F1 — Base de dados local (≈ 5–7 semanas) — *fase mais importante*
Especificação completa: `04-base-de-dados.md`.
- [ ] Camada RAW: downloader com hash, registro de procedência, *retry/backoff*, limite de taxa.
- [ ] Esquema DuckDB (sources, raw_files, series, observations, corrections, quality_issues, snapshots).
- [ ] Adaptadores, nesta ordem:
  1. BCB SGS: CDI (12), Selic (11), IPCA (433), IGP-M (189), PTAX (1), com paginação de 10 anos
  2. Tesouro Direto: CSV de preços e taxas
  3. B3: índices IBOV e IFIX (endpoint de estatísticas) + tabela de divisões do Ibovespa (C-1)
  4. ANBIMA: coleta diária do `ima_completo.xml` (validação dos proxies)
  5. Internacional: Ken French (mercado EUA), Shiller, US Treasury (curva/T-bill), BLS CPI-U, Kraken (BTC)
  6. IBGE SIDRA: IPCA (validação cruzada)
  7. Provedor opcional Yahoo (desligado por padrão; D-10)
  8. ETFs: B3 via COTAHIST (só os tickers do universo) e EUA (fonte a definir, ver doc 04 §2.1b); cadastro de ETFs com índice de referência, taxa e política de proventos
- [ ] Modelo de moeda: toda série com moeda nativa + calendário; `fx/` converte BRL⇄USD com PTAX sem *look-ahead*; deflatores IPCA/CPI.
- [ ] Calendário de dias úteis BR.
- [ ] Motor de validação (regras da seção 6 do doc 04) + relatório de qualidade.
- [ ] Séries derivadas das classes de ativos (nominal, real, diária, mensal), incluindo os **proxies IRF-M / IMA-B 5 / IMA-B 5+** a partir do Tesouro Direto.
- [ ] Snapshots imutáveis + manifesto.
- [ ] CLI: `polinvest data update | status | validate | snapshot list | export`.
- [ ] Testes golden (CDI acumulado de um ano, IPCA anual oficial, variação anual do Ibovespa) e testes de parser com arquivos reais pequenos guardados em `tests/fixtures`.

**Critério de pronto:** base com ≥ 8 classes BR desde 2000 (IFIX desde 2011) e ≥ 5 classes internacionais (ações EUA, S&P 500, Treasuries curto/longo, BTC), sem erro de validação; atualização incremental em < 1 min; tudo funciona offline.

## F2 — Explorador de dados + simulador histórico (≈ 5–6 semanas)
- [ ] `analytics/`: retornos, volatilidade, drawdown e duração, VaR/CVaR histórico, Sharpe/Sortino vs. CDI, correlações móveis.
- [ ] `simulation/backtest`: carteira de classes multimercado, rebalanceamento (calendário e bandas), custos; resultado em BRL ou USD, nominal ou real.
- [ ] `simulation/strategies`: pontual, recorrente (periodicidade/dia configuráveis), recorrente corrigido, pontual + recorrente, DCA de entrada, *value averaging*, rebalanceamento via aporte, fluxo personalizado (CSV), retiradas; métricas TIR e TWR.
- [ ] Matriz **carteiras × estratégias**: o mesmo histórico, várias combinações, ranking por métrica escolhida.
- [ ] Decomposição ativo × câmbio para posições externas.
- [ ] `simulation/rolling`: todas as janelas de N anos iniciadas em cada mês.
- [ ] Biblioteca de cenários de crise (datas versionadas).
- [ ] **GUI:**
  - tela **Dados**: fontes, cobertura, última atualização, qualidade; botão atualizar com progresso (worker thread)
  - tela **Explorador**: séries em escala log/linear, nominal/real, drawdown, matriz de correlação
  - tela **Simulador**: editor de pesos, aporte, rebalanceamento, período → patrimônio, drawdown, tabela de métricas
  - tela **Janelas móveis**: distribuição de resultados, pior/mediano/melhor caso, tempo de recuperação
  - tela **Comparar**: 2 a 4 carteiras sobrepostas
  - **barra superior global**: moeda (BRL/USD) e nominal/real
  - **painel direito "Mercado hoje"** (RF-13): IBOV, USDBRL, BTCUSD, SPX, Nasdaq, DXY, ouro, DI1, T10Y, ES futuro, com *sparklines*; cache efêmero; atualização em *thread*
  - rodapé de todo gráfico: período · fontes · snapshot
- [ ] Testes: backtest contra casos calculados à mão; propriedades (100% CDI = CDI acumulado; sem aporte e sem custo = produto dos retornos).

**Critério de pronto:** responder com dados reais, em poucos cliques:
- *"se eu tivesse aplicado R$ 1.000/mês desde 2005 em 60% CDI / 20% IMA-B / 20% Ibovespa, quanto teria hoje em R$ reais, qual foi a pior queda e quanto tempo levou para recuperar?"*
- *"e a mesma carteira com 30% em S&P 500, vista em dólar? E se em vez de mensal eu tivesse aplicado tudo de uma vez em 2005?"*

## F2b — Sintéticos, futuros e expectativas (≈ 4–5 semanas)
- [ ] `synthetic/`: receitas YAML (taxa + spread, conversão de moeda com/sem hedge, cestas, alavancagem/custo, encadeamento de proxies); cache por (receita, snapshot).
- [ ] **GUI:** editor de índices sintéticos com prévia do gráfico; biblioteca de sintéticos prontos (IPCA+6%, CDI+2%, S&P 500 em BRL, 60/40 global, Ibovespa em USD).
- [ ] Futuros B3: DI1, DOL, IND (resolver a fonte de dados: arquivos de pregão da B3 / referência `rb3`); séries contínuas com regra de rolagem documentada.
- [ ] Curvas: DI1/ETTJ (BRL) e Treasuries (USD); tela de curva hoje × datas passadas.
- [ ] Focus/BCB (IPCA, Selic, câmbio, PIB) como séries; uso como premissa opcional nas simulações.
- [ ] Futuros EUA (ES, NQ) via provedor opcional.

## F3 — Perfil por métricas + faixa esperada (≈ 3–4 semanas)
Especificação: `05-perfil-e-otimizacao.md` §1–3.
- [ ] Modelo de perfil: rótulo ↔ faixas (volatilidade, DD máx., potencial, recuperação, pior 12 m, exposição cambial) + simplicidade `k`.
- [ ] Calibração das faixas padrão por rótulo e moeda a partir da base (ADR, D-12).
- [ ] Cálculo fechado do cone (80%/95%) e da linha de DD; versão simulada para aportes recorrentes.
- [ ] Carteiras de referência por rótulo para o *spaghetti* histórico.
- [ ] **GUI:** tela **Perfil**: seletor de rótulo, sliders de faixa (duplos), spinbox de simplicidade; gráfico do cone redesenhado ao arrastar (< 50 ms), trajetórias históricas reais sobrepostas, aviso de incoerência.
- [ ] Testes: cone contra fórmula; sincronia rótulo ↔ sliders; desempenho do redesenho.

**Critério de pronto:** ao mover o slider de volatilidade de 5% para 15%, a sombra abre visivelmente e as trajetórias históricas mostram, na hora, quantas saíram da faixa.

## F4 — Otimizador em grade + aderência por janelas (≈ 5–6 semanas)
Especificação: `05-perfil-e-otimizacao.md` §4–6.
- [ ] Universo curado de ETFs/índices BR e EUA (~10–15 ativos) com séries de retorno total, encadeamento índice − taxa para histórico curto.
- [ ] Gerador de carteiras do grid de 5% com cardinalidade ≤ k (iterador em blocos, sem materializar tudo).
- [ ] Estágio 1 vetorizado (μ, σ); estágio 2 de trajetória com Numba (DD, recuperação, pior 12 m, estratégia de aporte); estágio 3 de aderência por janelas 5/10/20/30.
- [ ] Ranking por critério, fronteira de Pareto, robustez de vizinhança, comparação com 1/N, validação fora da amostra.
- [ ] Execução em *worker* com progresso, resultados parciais e cancelamento.
- [ ] **GUI:** tela **Otimizador**: dispersão vol × potencial com caixa-alvo e Pareto; tabela de candidatas (pesos, nº de ativos, métricas, robustez); mapa de calor carteira × janela; *spaghetti* da selecionada sobre o cone; botão "levar ao simulador".
- [ ] Testes: contagem de carteiras = fórmula combinatória; resultados idênticos com o mesmo snapshot; casos sintéticos com resposta conhecida; benchmark de desempenho (N = 15, k = 4 < 30 s).

**Critério de pronto (= MVP):** com perfil "Moderado", k = 3 e universo padrão em BRL real, o app lista as carteiras candidatas e mostra, para cada uma, a % do tempo dentro da faixa em janelas de 5, 10 e 20 anos, e marca 30 anos como "dados insuficientes" quando for o caso.

## F5 — Raio-X da carteira real (≈ 3 semanas)
- [ ] Formato CSV de carteira (posições em BRL e USD) + mapeamento posição → ativo do universo/proxy.
- [ ] Contribuição ao risco, concentração (inclusive FGC por instituição), impacto de custos.
- [ ] **GUI:** importar e editar a carteira; raio-X; posição da carteira atual no gráfico do otimizador e sobre o cone do perfil.
- [ ] Relatório HTML com metodologia e hash do snapshot.

## F6 — Planejamento, pré-requisitos e IPS (≈ 3–4 semanas)
- [ ] Decidir D-05 (questionário).
- [ ] Checklist (dívidas, reserva pela estabilidade da renda, seguros); questionário de tolerância; capacidade → sugere rótulo e faixas iniciais (F3).
- [ ] Metas; gerador de IPS (PDF) com perfil, faixas, simplicidade, carteira escolhida e aderência histórica; **GUI:** assistente `QWizard`.

## F7 — Metas e Monte Carlo (≈ 4 semanas)
- [ ] Block bootstrap de retornos históricos reais (blocos de 12 a 24 meses, preservando a correlação entre classes).
- [ ] Probabilidade de sucesso por meta; leque de percentis comparado ao cone do perfil.
- [ ] Usufruto: regras de retirada, risco de sequência.

## F8 — Tributação, custos e rebalanceamento (≈ 4 semanas)
- [ ] Motor fiscal por vigência; simulações e otimizador passam a ser **líquidos de IR**.
- [ ] Rebalanceamento priorizando aportes; painel de acompanhamento.

## F9 — Distribuição Windows (≈ 3–4 semanas)
- [ ] PyInstaller + Inno Setup no runner `windows-latest`; snapshot *seed* incluído onde a licença permitir; assinatura de código.

## F10 — Avançado (contínuo)
- Cestas personalizadas de ações (ajuste de proventos via COTAHIST + eventos corporativos), fundos (CVM).
- Busca heurística para universos grandes; métodos contínuos (ERC, HRP, mín.-variância, Black-Litterman) como comparação.
- Outros mercados; previdência PGBL/VGBL; tributação no exterior (Lei 14.754/2023); capital humano; fatores.

## Práticas transversais
- **ADR para cada decisão metodológica**, com referência bibliográfica.
- **Testes golden** contra números oficiais publicados.
- **Nenhum número sem período, fonte e snapshot.**
- Avisos legais e caráter educacional em toda saída.
- Changelog de metodologia e changelog de dados separados do de código.

## Riscos do projeto
| Risco | Mitigação |
|---|---|
| Dependência de fonte não oficial (Yahoo) para painel/futuros | provedor opcional, desligado por padrão; fontes oficiais primeiro; mais de um provedor por série |
| Erros de alinhamento entre mercados (fusos, feriados, *look-ahead* cambial) | regras explícitas C-11/C-12; testes específicos; mensal como padrão multimercado |
| Fonte muda URL/formato ou sai do ar | URLs como dados; arquivos RAW guardados; último snapshot válido continua ativo; testes de parser com fixtures |
| Termos de uso de B3/ANBIMA restringem redistribuição | download feito pelo próprio usuário para uso local; *seed* só com fontes abertas; proxies próprios |
| Proxies de IMA-B/IRF-M divergirem do índice oficial | validação diária contra o IMA do dia; tolerância documentada; aviso na GUI |
| Sobreajuste do otimizador (escolher o "melhor do passado") | robustez de vizinhança, validação fora da amostra, nº de tentativas exibido, comparação com 1/N, preferência por simplicidade |
| Explosão combinatória do grid | simplicidade `k` limita; estágio 1 barato; aviso e busca heurística acima de ~10⁸ |
| Séries curtas e quebras de regime no Brasil | período padrão pós-2000, janelas móveis, bootstrap em blocos, incerteza explícita |
| Enquadramento como consultoria (Res. CVM 19) | ferramenta educacional autoexecutada; parecer jurídico antes de oferecer como serviço |
| Falsa precisão | faixas, distribuições históricas, avisos e explicações |
| Captura por interesses comerciais | AGPL + política de conflito de interesses + governança aberta |
