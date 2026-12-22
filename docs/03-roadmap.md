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

### Andamento da F1 (etapas com entrega testável)
- [x] **F1.1** (21/12/2026): infraestrutura da base (DuckDB + arquivos originais com SHA-256, downloads com nova tentativa e detecção de bloqueio HTML), 6 séries do Banco Central (CDI, Selic, Selic meta, IPCA, IGP-M, PTAX), validação automática, CLI `polinvest data update|status|show|retorno`, tela **Dados** com gráfico. Conferido com valores oficiais: IPCA 2023/2024 = 4,62%/4,83%; CDI 2023/2024 = 13,04%/10,88%.
- [x] **F1.2 Visualizador gráfico** (21/12/2026; pedido do usuário, adiantado da F2), ver ADR 0004:
  - clique num indicador do painel abre a série completa em janela própria: linha ou candles, intervalo diário/semanal/mensal, médias móveis (MMS/MME), tendência log-linear, drawdown, escala log, cursor com valores e OHLC;
  - comparação com CDI, IPCA, IPCA + X% e outros indicadores; conversão USD→BRL pela PTAX;
  - tela Dados: várias séries (Ctrl/Shift+clique), períodos 1M…Máx, base 100 no período ou na série, gráfico destacável em segunda janela;
  - eixo com números comuns, sem expoente; ícones e dicas explicativas em todos os botões;
  - série derivada **IPCA + 6% a.a.** (`IPCA_6`) na base local; históricos OHLC em cache (Yahoo opcional, Bitstamp).
- [x] **F1.3 Brasil oficial** (21/12/2026):
  - **B3:** Ibovespa desde 1968 (ajustado pelas 11 divisões de escala), IFIX, IDIV, SMLL; cotação ao vivo (atraso ~15 min) de índices, ETFs (BOVA11, DIVO11, B5P211, LFTB11…) e da curva de DI futuro (DI1F27…DI1F41).
  - **ANBIMA:** IMA-B, IMA-B 5, IMA-B 5+, IMA-S, IMA-Geral (e ex-C), IRF-M, IRF-M 1, IRF-M 1+, IDKA IPCA 2A, IDKA Pré 1A, IHFA.
  - **Tesouro Direto:** taxas e PUs de todos os títulos desde 2004.
  - **Curva sintética:** BR1Y…BR10Y (título mais próximo do prazo, como o TVC:BR10Y) e versões de prazo constante (_CM); juro real BR5Y…BR30Y_REAL; inflação implícita BEI5Y/BEI10Y.
  - **Painel:** grupos recolhíveis (Brasil, Juros, ETFs B3, EUA, Juros EUA, ETFs EUA, commodities, moedas); janela da curva de juros; painel "Sobre" (acoplável/solto) e barra "Exibir".
- [x] **F1.3b Pré-carregamento diário** (21/12/2026): tudo o que é diário fica na base local; a web só completa o que falta.
  - **B3 COTAHIST**: OHLC, volume e negócios de todos os ativos à vista (ações, FIIs, ETFs, BDRs) desde 1994 (`--cotahist-desde 1986` para o histórico inteiro); anuais uma vez, depois só os arquivos diários. A base é liberada durante cada download, para o app continuar lendo.
  - **OHLC dos indicadores**: Bitstamp e, se ativado, Yahoo com fechamento ajustado por proventos.
  - **Atualização automática** em segundo plano ao abrir o app e de hora em hora: só o que estiver desatualizado (critério único em `data/freshness.py`; a 1ª carga é o caso "tudo desatualizado").
  - Candles oficiais da B3 no visualizador (ETFs e ações) sem Yahoo.
  - Tela Dados: séries agrupadas por tipo, em ordem de prazo, com cor fixa por tipo (degradê: prazo curto mais forte), a mesma cor usada no gráfico.
- [x] **F1.3c Proventos e eventos da B3** (21/12/2026):
  - Página pública de cada empresa e FII na B3: desdobramentos, grupamentos e bonificações (histórico completo) e dividendos, JCP e rendimentos (a B3 mostra só ~12 meses).
  - Base **acumulativa**, atualizada semanalmente: nenhum provento visto se perde.
  - Preços sempre ajustados por eventos de ações; botão **Proventos** no gráfico dá o retorno total.
  - **Abrir ativo**: gráfico de qualquer ação, FII, ETF ou BDR da B3, com descrição (nome, tipo, ISIN, liquidez, proventos recentes).
  - Eventos que a B3 não lista são **deduzidos do COTAHIST**: mudança do nº de distribuição do papel + salto de preço + proporção redonda (ex.: SBSP3 1:3 em 2013, PETR4 1:4 em 2005). Queda de mercado não muda o nº de distribuição e não vira evento.
  - Eventos grandes listados só valem se o preço confirmar (ITUB 2011: "grupamento 100:1" que não mudou a cotação).
  - `polinvest data check-b3`: saltos suspeitos que restam após o ajuste (top-150 líquidos: 16 desde 2010, casos reais).
  - Pendente: proventos anteriores à 1ª coleta (fonte com histórico longo; hoje só via Yahoo opcional).
- [x] **Interface em sessões** (21/12/2026):
  - Barra superior: Overview, Gráfico, Dados, Simulador…; engrenagem do modo avançado (séries _CM).
  - **Gráfico**: abas Índices, Brasil, Mundo e Séries com +/−, busca de qualquer ativo da B3, presets nomeados (+/−), Limpar, base 100, log, candles, proventos, taxas no eixo da direita. Cores por gráfico: `c`/`Shift+C` e duplo clique (cor, espessura, linha).
  - Eixo de pregões (como TradingView): sem fins de semana e feriados vazios.
  - **Overview**: quadros dos índices, retornos por horizonte (dia a 5 anos) como mapa de calor e mapa das 40 ações mais negociadas.
  - Pregão de hoje ao vivo (B3) nos gráficos e na Overview, provisório e sem gravar na base.
- [x] **F1.4 Fundos de investimento (CVM)** ✅: sessão **Fundos** (busca por nome/gestor/CNPJ, filtros de classe ANBIMA, público e PL, tabela ordenável com PL, cotistas, taxa, risco, retornos 12m/3a/5a, volatilidade, pior queda e prazo de resgate; + ou duplo clique leva ao gráfico) e "Sobre" com lâmina e cadastro. Base: cotas diárias desde 2015 (`--fundos-desde`), sem exclusivos (exceto previdência, abertos via PGBL/VGBL). Busca por palavras em qualquer ordem, sem acentos. Escopo original: cadastro (classificação ANBIMA, gestor, situação, PL), lâminas (taxas, risco 1–5, público-alvo, objetivo, liquidez, rentabilidades), informe diário (cota, PL, cotistas) para desempenho histórico. Ver `04-base-de-dados.md` §2.4.
- [x] **F1.4a Classificação efetiva e estrelas** ✅: cada fundo ganha **tipo** (RF-DI, RF-CP, RF-IPCA, RF-PRE, RF-LP, RF-EXT, MM, MM-EXT, BAL, RV, RV-EXT, CAMB), **risco** 1–5 (volatilidade 12m e pior queda 3a; crédito privado com piso 2) e **liquidez** (prazo do pedido ao dinheiro, do extrato anual da CVM ou da lâmina; "não informada" quando não há dado oficial), sempre com o motivo; ajuste manual por clique direito (tabela `fund_override`). Estrelas 1–5 por percentis entre os pares do mesmo tipo (retorno 3a e 12m, retorno por risco, volatilidade, pior queda, custo), distribuição 10/22,5/35/22,5/10%. Extrato anual (2023–2026) cobre ~63% dos fundos com prazo de resgate e taxa de administração.
  **Dados suspeitos** (~7% dos fundos): pico na cota que se desfaz no dia seguinte, salto isolado ≥5% num dia em que o mercado não mexeu (dias com >3% dos fundos oscilando mais de 2%, e o dia seguinte, são "dias de mercado" e não contam), mais de 30 dias sem cota em 12 meses, ou RF-DI a mais de 4 p.p. do CDI. Ficam sem nota e fora dos pares; o risco usa a volatilidade robusta (MAD) e ignora a queda do pico. Clique direito → Dados da cota → Conferidos devolve a nota. A cota de referência de 12/36/60 meses precisa estar a até 10 dias da data exata.
- [x] **F1.4c Carteira dos fundos (CVM CDA) e eixo "Crédito"** ✅ — o que o fundo realmente tem, sem LLM.
  - Fonte: CVM, *Composição e Diversificação das Aplicações* (`cda_fi_AAAAMM.zip`, ~15–30 MB por mês, 8 blocos por tipo de ativo). A atualização baixa os 3 meses mais recentes publicados; os 2 mais novos são revistos semanalmente, porque posições confidenciais vão sendo liberadas. Cada fundo fica com o mês mais recente que tem.
  - Cada posição vai para um grupo pelas regras do bloco e do `TP_APLIC`: títulos públicos e compromissadas lastreadas neles, bancos (CDB/LF/DPGE), crédito privado (debêntures, CRI/CRA, FIDC pelo nome), ações, exterior, caixa, confidencial. Derivativos, valores a pagar/receber e swaps ficam de fora.
  - Fundos que só investem em outros fundos herdam a carteira do fundo investido, proporcionalmente, até 4 níveis. Só as 25 maiores posições de cada grupo são repassadas; os % por grupo continuam exatos.
  - Eixo **Crédito** (dentro da renda fixa): Crédito privado (≥50%), Misto (10–50%), Bancário (bancos ≥20%), Soberano. Fica "Não informado" quando mais de 40% está em fundos sem carteira ou é confidencial, ou quando a renda fixa é menos de 30% da carteira; sem carteira, usa a classificação ANBIMA. Ajuste manual pelo clique direito.
  - As estrelas da renda fixa comparam dentro de **tipo · crédito** quando o grupo tem pelo menos 8 pares (ex.: Trend Pós II: RF-DI · Soberano, 633 pares; antes eram 1.205 RF-DI misturando crédito).
  - Um mês: ~25 mil fundos e 600 mil posições, lidos em ~15 s; abertura e resumo em ~5 s.
  - Na tela: coluna e filtro Crédito; no "Sobre", Carteira (barras por grupo, maiores posições, mês e níveis abertos).
- [ ] **Princípio para informação de fundos: código primeiro, LLM só no resíduo** (vale para F1.4b/d e seguintes).
  1. *Determinístico (zero tokens)*: download, leitura e regras viram tabelas. Tudo o que vem em CSV da CVM (informe diário, cadastro, lâmina, extrato, CDA) fica nesta camada.
  2. *Dossiê compacto*: o que as regras não resolvem (ex.: o nome diz crédito e a carteira diz soberano, ou o declarado é X e o comportamento é Y) entra numa fila `fund_review`. Cada fundo vira um bloco de ~40 linhas (~600 tokens: números, % da carteira, 10 maiores posições, alertas, trecho do documento) com um hash do conteúdo. Só entra fundo novo ou cujo dossiê mudou.
  3. *Interpretação em lote*: Claude Haiku 5.5 com resposta em JSON de formato fixo, Batch API (50% mais barato) e cache das instruções. Os casos que o Haiku marcar como incertos sobem para o Claude Sonnet 5.5. O resultado é gravado com modelo, data e hash, e só é refeito se o dossiê mudar. Aparece como sugestão marcada "IA", que o usuário aceita ou ajusta.
  4. *Documentos (PDF)*: extração de texto e regex primeiro (taxas, carregamento, prazos); só a página com o achado vai para o modelo, se a regex falhar.
  5. O app funciona inteiro sem LLM; a interpretação é opcional e usa a credencial do usuário.
  - Ordem de grandeza: 15 mil fundos × 600 tokens ≈ 9 M tokens ≈ US$ 0,45 no Haiku em lote, uma vez; depois, só os que mudam (centenas por mês, centavos).
- [x] **F1.4d Índice de comparação e análise de estilo** ✅ (só código, sem LLM).
  - Análise de estilo (Sharpe, 1992): os retornos semanais de até 3 anos (mínimo 1 ano) viram uma mistura não negativa de CDI, IRF-M 1+, IMA-B 5, IMA-B 5+, Ibovespa, SMLL, IFIX e dólar. O cálculo é um gradiente projetado no simplex, vetorizado em numpy: ~8 s para 18 mil fundos.
  - **Índice de comparação**: o declarado no cadastro ou na lâmina, quando o estilo dá ≥25% à família dele (pós, pré, IPCA, ações, FII, dólar). Senão, o índice dominante no estilo, com o aviso "declara X, se comporta como Y" (⚠ na coluna; ~1 mil fundos).
  - Métricas contra o índice: diferença em 12 meses, tracking error, razão de informação, captura de alta e de baixa (fora do CDI). A razão de informação entra nas estrelas ("Contra o índice", 15%).
  - **Nota de 0 a 10** com uma casa (média ponderada dos percentis entre os pares) ao lado das estrelas; a coluna ordena pela nota.
  - Clique direito → "Gráfico com o índice" põe o fundo e o índice juntos no gráfico.
  - Ainda faltam na base: IDA-DI e IDA-IPCA (crédito) e S&P 500 em reais.
- [x] **F1.4b-1 Taxas de outras bases abertas (código, sem LLM)** ✅. A ordem de prioridade é lâmina → extrato anual → cadastro antigo (`cad_fi.csv`) → **histórico do cadastro** (`cad_fi_hist.zip`, semanal, ~19 MB). O histórico guarda a última taxa de fundos que saíram do `cad_fi` ao se adaptar à RCVM 175 (o cadastro novo não traz taxa). A taxa vem do campo numérico ou, quando ele está vazio, do texto livre ("0,40% a.a." → 0,40; valores só em R$ são descartados). Na base de teste, os fundos sem taxa caíram de 5.032 para 2.141. As taxas do histórico aparecem **em cinza**, com "desde mm/aaaa" na dica, porque podem ter mudado na adaptação.
- [x] **F1.4b-3 Robô de regulamentos na CVM + taxa total com fundos investidos (código, sem LLM)** ✅.
  - **Busca:** o robô consulta a API pública do FundosWeb da CVM, sem login. Primeiro procura o anexo da classe; depois, o regulamento do fundo. Baixa só o documento vigente (PDF ou DOCX) e só quando o nome do arquivo mudou; caso contrário, apenas confere de novo a cada 120 dias.
  - **Leitura:** o texto sai do `pdftotext`. O robô lê taxa de administração, gestão, distribuição máxima, global e global máxima, estruturação (previdência), custódia máxima e performance, nos três formatos encontrados: quadro, colunas e frase. Também detecta a cláusula "a taxa máxima já inclui a dos fundos investidos" (RCVM 175). Guarda só os números e o trecho do texto; o PDF não fica salvo.
  - **Ritmo:** pausa de 1 s entre pedidos e no máximo 10 min por atualização; o restante fica para a próxima. A prioridade vai para fundos sem taxa, depois fundos de cotas, depois os de maior PL. Um fundo isolado pode ser consultado pelo menu de contexto ("Buscar regulamento na CVM agora").
  - **Taxa total:** soma a taxa própria às taxas dos fundos investidos, ponderadas pela carteira CDA mais recente e em cascata até 6 níveis. Quando o regulamento diz que a taxa já inclui as dos investidos, vale a maior das duas. O aviso informa a % investida em fundos, a taxa média deles, a soma e a parte do patrimônio sem taxa conhecida. A coluna Taxa mostra a total (laranja quando soma investidos) e a nota passa a usar a total.
  - **Amostra:** em 27 fundos da base de teste, 18 tiveram taxas lidas, 6 só o teto e 3 falharam.
  - **Pendente:** os que falham ficam para o passo opcional com LLM.
- [ ] **F1.4b-2 Fontes com credencial do usuário (opcional)**: ANBIMA Feed (API de fundos RCVM 175; exige client_id/secret próprios, uso pessoal) e Mais Retorno (API paga). Nada é ligado por padrão.
- [ ] **F1.4b Robô de complemento de fundos (web)**: buscar na internet o que a CVM não traz em dados estruturados, a começar pela **taxa de administração** (hoje só ~1.100 fundos com lâmina a têm; masters, previdência e fundos sem lâmina ficam com "—"), e também taxa de performance, taxa máxima/global, aplicação mínima, prazos de resgate, distribuidores e link da lâmina/regulamento.
  - Fontes candidatas, da mais confiável para a menos: (1) documentos oficiais na CVM/Fundos.NET: **regulamento** e **lâmina** em PDF, extraindo o texto da taxa; (2) **ANBIMA Data** (página pública de cada fundo); (3) agregadores como **Mais Retorno**; (4) páginas do gestor ou dos distribuidores. Avaliar cada uma (termos de uso, robots.txt, estabilidade, cobertura) antes de usar.
  - Regras: roda em segundo plano e sob demanda (fundo aberto em "Sobre", favoritos, maiores PLs), com limite de requisições e cache local; guarda **valor + fonte + data + trecho de onde saiu**; o dado oficial (CVM) sempre tem prioridade e divergências são mostradas, nunca sobrescritas. Na interface, o valor complementar aparece marcado ("fonte: …, em dd/mm").
  - Fundos de previdência: buscar também a **taxa de carregamento** e a taxa do plano (PGBL/VGBL), que não estão na cota.
- [ ] **F1.5** Fontes internacionais (Ken French, Shiller, Treasury, BLS, BTC).
- [ ] **F1.6** Séries derivadas por classe de ativo + snapshots.

