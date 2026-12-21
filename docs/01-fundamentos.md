# 01 — Fundamentos técnicos (síntese da pesquisa)

> Documento de referência. Consolida **o que a literatura e os órgãos reguladores dizem** sobre
> planejamento de carteiras, para embasar as decisões da especificação (`02-especificacao.md`).
> Cada afirmação relevante aponta para a fonte. Itens marcados com **⚠ verificar** foram vistos só
> em fontes secundárias ou dependem de legislação em mudança.

---

## 1. O processo de planejamento (estrutura do problema)

### 1.1 Investment Policy Statement (IPS) — CFA Institute
O padrão de mercado para formalizar uma carteira é o **IPS**: um documento que registra
**objetivos de retorno**, **tolerância a risco** e **horizonte**, junto com as **restrições**:
liquidez, tributação, exigências legais/regulatórias e circunstâncias particulares.
O CFA Institute também lista investimento responsável (ESG) como item a considerar.

- Risco é decomposto em **capacidade** (ability) e **disposição** (willingness / risk attitude).
- Objetivos de risco podem ser **absolutos** (ex.: perda máxima de 15%) ou **relativos** (ex.: tracking error vs. benchmark).

**Implicação para o software:** o artefato central produzido para o usuário deve ser um IPS
gerado e versionado — a carteira é consequência dele, não o contrário.

Fontes: [CFA — IPS para indivíduos (PDF)](https://rpc.cfainstitute.org/-/media/documents/article/position-paper/investment-policy-statement-individual-investors.pdf) ·
[CFA — Basics of Portfolio Planning and Construction](https://www.cfainstitute.org/insights/professional-learning/refresher-readings/2026/basics-of-portfolio-planning-and-construction) ·
[CFA — Four considerations for strong IPS](https://rpc.cfainstitute.org/blogs/enterprising-investor/2021/four-considerations-for-strong-investment-policy-statements)

### 1.2 Planejamento financeiro pessoal (pré-requisitos antes de investir)
O processo CFP (Planejar) tem seis etapas; materiais da CVM/Planejar e do mercado convergem
para uma ordem de prioridades:

1. Diagnóstico (fluxo de caixa, patrimônio, dívidas).
2. **Quitar dívidas caras** (nenhum investimento rende o rotativo do cartão).
3. **Reserva de emergência** — o guia CVM/Planejar sugere, por prudência, **12 meses de custo de vida**;
   outras fontes falam em 3–6 meses. Deve depender da estabilidade da renda.
4. **Proteção** (seguros de vida, invalidez, residencial) — gestão de riscos do indivíduo.
5. Só então: investimentos de risco e prazo mais longos, organizados por **metas**.

Fontes: [Guia de Planejamento Financeiro — CVM (PDF)](https://www.gov.br/investidor/pt-br/educacional/publicacoes-educacionais/guias/guia-de-planejamento-financeiro/guia-planejamento-financeiro.pdf/@@download/file) ·
[Livro TOP Planejamento Financeiro Pessoal — CVM (PDF)](https://www.gov.br/investidor/pt-br/educacional/publicacoes-educacionais/livros-cvm/livro_top_planejamento_financeiro_pessoal.pdf) ·
[Planejar — Orientações de Estudo CFP (PDF)](https://planejar.org.br/wp-content/uploads/2021/03/Orientacoes-Estudo.pdf)

### 1.3 Princípios de longo prazo (Vanguard)
Quatro princípios: **Objetivos, Equilíbrio (alocação + rebalanceamento), Custos, Disciplina**.
O foco é no que o investidor controla. Rebalancear exige uma política explícita: frequência de
monitoramento, desvio tolerado (bandas) e custos (impostos, corretagem, spread).

Fontes: [Vanguard — Principles for investing success](https://corporate.vanguard.com/content/corporatesite/us/en/corp/about-our-funds/how-we-invest/principles-for-investing-success.html) ·
[Vanguard — Rational rebalancing (PDF)](https://corporate.vanguard.com/content/dam/corp/research/pdf/rational_rebalancing_analytical_approach_to_multiasset_portfolio_rebalancing.pdf)

---

## 2. Tipos de indivíduo — como caracterizar o investidor

### 2.1 Regulação brasileira: suitability (Resolução CVM 30/2021)
- Exige verificar a adequação de produtos ao perfil do cliente: **objetivos, situação financeira e conhecimento/experiência**.
- Classifica investidores em **varejo**, **qualificado** (ex.: > R$ 1 milhão em aplicações + declaração) e **profissional**.
- Estudo da CVM (jan/2025) sobre a eficácia da norma apontou interferência de intermediários no perfil
  e sugeriu proibi-la explicitamente — reforça a tese de um avaliador **independente**.

Fontes: [Res. CVM 30 (texto, EN)](https://www.gov.br/cvm/en/foreign-investors/regulation-files/RESOLUTIONCVM30_.pdf) ·
[ANBIMA — classificação de investidores e suitability](https://www.anbima.com.br/pt_br/informar/regulacao/informe-de-legislacao/classificacao-dos-investidores-e-suitability-no-mercado-de-valores-mobiliarios.htm) ·
[Capital Aberto — estudo sobre a CVM 30](https://capitalaberto.com.br/regulacao/2025/01/estudo-sobre-cvm-30-aponta-melhorias-para-a-norma)

### 2.2 Tolerância (psicológica) ≠ capacidade (financeira)
- **Tolerância** = disposição a aceitar perdas; medida por questionário psicométrico.
  A escala **Grable & Lytton** (13 itens, α de Cronbach ≈ 0,75–0,77, n > 160 mil) é uma das poucas
  validadas e se correlaciona com comportamento real (posse de ações).
- **Capacidade** = avaliação **objetiva** de quanto a pessoa aguenta perder sem comprometer metas
  (renda, estabilidade, patrimônio, horizonte, dependentes).
- A revisão do CFA Institute alerta: poucos questionários seguem teoria psicométrica, e perguntar
  diretamente "qual seu perfil?" mede mal o risco.

**Regra de projeto:** risco recomendado = **mínimo(capacidade, tolerância)**, e divergências grandes entre os dois
são mostradas ao usuário como alerta educativo, não escondidas.

Fontes: [Grable & Lytton risk-tolerance scale (FSR)](https://openjournals.libs.uga.edu/fsr/article/view/3240) ·
[CFA Research Foundation — Financial Risk Tolerance (2017)](https://rpc.cfainstitute.org/research/foundation/2017/financial-risk-tolerance)

### 2.3 Capital humano e ciclo de vida
Ibbotson, Milevsky, Chen & Zhu (CFA RF, 2007): o patrimônio "econômico" = **capital financeiro + capital humano**
(valor presente da renda futura do trabalho).
- Renda estável ("tipo título", ex.: servidor público) → pode carregar mais ações no capital financeiro.
- Renda volátil e correlacionada com a bolsa ("tipo ação", ex.: empresário, bônus de banco) → menos ações.
- Jovem: risco de **mortalidade/invalidez** (seguro). Aposentado: risco de **longevidade** (renda vitalícia).
- O *glide path* (redução de risco com a idade) emerge desse balanço, não de regras fixas como "100 − idade".

Fontes: [Lifetime Financial Advice (CFA RF 2007)](https://rpc.cfainstitute.org/research/foundation/2007/lifetime-financial-advice-human-capital-asset-allocation-and-insurance) ·
[Human Capital, Asset Allocation, and Life Insurance (FAJ 2006)](https://rpc.cfainstitute.org/research/financial-analysts-journal/2006/human-capital-asset-allocation-and-life-insurance)

### 2.4 Variáveis do perfil (síntese)
| Grupo | Variáveis |
|---|---|
| Demografia | idade, dependentes, estado civil, saúde/expectativa de vida |
| Renda | valor, **estabilidade**, correlação com o mercado (setor), previdência pública |
| Balanço | patrimônio financeiro, imóveis, dívidas (custo), reserva atual |
| Fluxo | gastos fixos/variáveis, capacidade de aporte |
| Metas | valor, prazo, prioridade (essencial / desejável / aspiracional), flexibilidade |
| Risco | tolerância (questionário), capacidade (calculada), perda máxima aceitável **em R$** |
| Conhecimento | experiência com produtos (exigência CVM 30) |
| Restrições | liquidez, tributação, ESG/exclusões, restrições legais |
| Fase | acumulação / pré-aposentadoria / usufruto (decumulação) |

---

## 3. Alocação de ativos — o que importa

### 3.1 Alocação explica a variabilidade, não tudo
- Brinson, Hood & Beebower (1986): ~90%+ da **variação ao longo do tempo** dos retornos de um fundo vem da política de alocação.
- Ibbotson & Kaplan (2000): entre fundos, só ~40% das **diferenças** vêm da alocação; e em **nível** de retorno,
  ~100% (o investidor médio é o mercado). O número "90%" é frequentemente citado errado.

**Implicação:** o produto deve focar em **alocação entre classes + custos + disciplina**, e não em seleção de ativos individuais.

Fontes: [CFA — Setting the record straight on asset allocation](https://rpc.cfainstitute.org/blogs/enterprising-investor/2012/setting-the-record-straight-on-asset-allocation) ·
[Nuttall — The importance of asset allocation](https://publish.uwo.ca/~jnuttall/asset.html)

### 3.2 Métodos de construção e erro de estimação
- **Markowitz (média-variância)** é extremamente sensível a erro na estimativa de retornos esperados.
  DeMiguel, Garlappi & Uppal (2009): com 25 ativos seriam necessários **> 3.000 meses** de dados para
  a otimização amostral bater o **1/N** consistentemente; nenhuma das 14 variantes testadas bateu 1/N de forma consistente.
- Contrapontos: com muitos ativos ou havendo "mispricing", média-variância pode vencer.
- **Mínima variância** (só covariâncias) é a variante MV mais robusta.
- **Paridade de risco / ERC / inverso da volatilidade** = "1/N em risco"; não usa retornos esperados.
- **HRP (Hierarchical Risk Parity)** — clustering + alocação recursiva; evita inverter a matriz de covariância.
- **Black-Litterman** parte do equilíbrio de mercado e incorpora visões com grau de confiança; menos evidência comparativa direta.

**Regra de projeto:** métodos **robustos e simples por padrão** (pesos de referência, 1/N, inverso-vol, ERC, HRP,
mín.-variância com *shrinkage*); métodos dependentes de retorno esperado só como opção avançada, sempre com
**validação fora da amostra** e comparação contra 1/N.

Fontes: [DeMiguel, Garlappi & Uppal — Optimal vs naive diversification (NBER)](https://conference.nber.org/confer/2006/si2006/ap/uppal.pdf) ·
[Durham — crítica ao 1/N](https://durham-repository.worktribe.com/OutputFile/1388824) ·
[Rotman — volatility-based rules](https://cd-www.rotman.utoronto.ca/-/media/Files/Faculty-Bios/Redouane--Elkamhi/6WHYRI1PDF.PDF)

### 3.3 Bibliotecas open source de referência (Python)
| Biblioteca | Licença | Destaques |
|---|---|---|
| [skfolio](https://pypi.org/project/skfolio/) | BSD-3 | API scikit-learn, validação cruzada de carteiras, risk budgeting, HRP/HERC, CVaR robusto |
| [Riskfolio-Lib](https://riskfolio-lib.readthedocs.io/) | BSD-3 | 30+ medidas de risco, HRP/HERC, CVaR/EVaR |
| [PyPortfolioOpt](https://github.com/PyPortfolio/PyPortfolioOpt) | MIT | MV clássico, Black-Litterman, shrinkage, HRP; mais simples |

---

## 4. Risco — métricas e conceitos

| Métrica | Uso |
|---|---|
| Volatilidade (desvio-padrão anualizado) | risco "médio"; base de inverso-vol/ERC |
| **Drawdown máximo** e **tempo de recuperação** | a métrica que o investidor sente; traduzir em R$ |
| VaR / **CVaR (Expected Shortfall)** histórico | risco de cauda |
| Sortino, Ulcer Index | risco assimétrico / dor do drawdown |
| Sharpe **contra o CDI** | no Brasil o ativo "livre de risco" de referência é o CDI/Selic |
| Retorno **real** (deflacionado pelo IPCA) | o que importa para metas de longo prazo |
| Contribuição marginal ao risco | quem realmente gera o risco da carteira |
| Correlações (e sua instabilidade em crises) | diversificação efetiva |
| Tracking error | risco relativo a um benchmark/IPS |

### 4.1 Risco de sequência e fase de usufruto
- Bengen (dados desde 1926): regra dos 4% com 50/50; atualizações recentes falam em ~4,7%; outros (Kitces, Morningstar)
  argumentam por taxas menores (~3,3%) em cenários de juros reais baixos. **Esses números são dos EUA** —
  não se transferem para o Brasil, onde juros reais historicamente altos mudam o problema.
- O que determina a taxa segura é a **sequência** dos retornos (correlação ~0,44 com os 10 primeiros anos), não a média de 30 anos.
- Mitigação: renda fixa/colchão, *buckets* (Evensky), regras de retirada flexíveis.

Fontes: [Kitces — sequence of return risk](https://www.kitces.com/blog/understanding-sequence-of-return-risk-safe-withdrawal-rates-bear-market-crashes-and-bad-decades/) ·
[Kitces — 4% rule / Morningstar](https://www.kitces.com/blog/4-percent-rule-bengen-morningstar-report-the-state-of-retirement-income-safe-withdrawal-rates/) ·
[Clare et al. — The measurement of sequence risk](https://eprints.whiterose.ac.uk/161455/1/The_Meaurement_of_Sequence_Risk.pdf) ·
[Morningstar — the biggest risk for new retirees](https://www.morningstar.com/retirement/biggest-risk-new-retirees)

---

## 5. Contexto brasileiro

### 5.1 Classes de ativos e índices de referência
| Classe | Índice de referência | Fonte |
|---|---|---|
| Pós-fixado / caixa | **CDI**, Selic | BCB (SGS) |
| Prefixado | **IRF-M** (1, 1+) | ANBIMA |
| Inflação (IPCA+) | **IMA-B**, IMA-B 5, IMA-B 5+, **IDkA** (duration constante) | ANBIMA |
| Crédito privado | **IDA** (IDA-DI, IDA-IPCA) | ANBIMA |
| Ações Brasil | **Ibovespa**, IBrX-100, SMLL, IDIV | B3 |
| Fundos imobiliários | **IFIX** | B3 |
| Multimercado | **IHFA** | ANBIMA |
| Ações globais | MSCI ACWI / S&P 500 **convertidos em BRL** | ⚠ licenciamento |
| Moeda / proteção | Dólar (PTAX), ouro | BCB |
| Inflação | **IPCA** (meta de retorno real) | IBGE/BCB |

A família IMA é calculada com títulos públicos: prefixados (LTN/NTN-F → IRF-M), IPCA (NTN-B → IMA-B), Selic (LFT → IMA-S).
Fontes: [ANBIMA — IMA](https://www.anbima.com.br/pt_br/informar/precos-e-indices/indices/ima.htm) ·
[Metodologia IMA mar/2026 (PDF)](https://www.anbima.com.br/data/files/87/A0/F0/E7/E3FBC91067D089C9BA2BA2A8/Metodologia_IMA_mar26.pdf) ·
[B3 — índices](https://www.b3.com.br/pt_br/indices/)

### 5.2 Fontes de dados abertas
| Fonte | Conteúdo | Observações |
|---|---|---|
| **BCB SGS** — `api.bcb.gov.br/dados/serie/bcdata.sgs.{cod}/dados?formato=json` | Selic (11), meta Selic (432), IPCA (433), CDI (12, confirmado), PTAX (1) | Licença ODbL; janela máx. 10 anos por consulta; filtros obrigatórios desde 03/2025 |
| **Tesouro Transparente / Tesouro Direto** | preços e taxas históricos dos títulos públicos | atenção: taxa de compra vs. venda |
| **CVM Dados Abertos** — Informe Diário (`INF_DIARIO`), cadastro, carteiras (CDA) | cota diária de todos os fundos | ZIP/CSV; histórico pré-2021 em `/HIST`; cadastro mudou de link em 2026 |
| **B3 — COTAHIST** | cotações de todos os papéis desde 1986 | layout de largura fixa; pacote R `rb3` como referência |
| ANBIMA / B3 (índices) | séries dos índices | ⚠ verificar termos de uso/redistribuição |
| Ken French Data Library | fatores e carteiras dos EUA desde 1926 | útil para séries longas internacionais |

Fontes: [BCB dados abertos — Selic](https://dadosabertos.bcb.gov.br/pt_BR/dataset/11-taxa-de-juros---selic) ·
[python-bcb](https://wilsonfreitas.github.io/python-bcb/sgs.html) ·
[CVM — Informe Diário](https://dados.cvm.gov.br/dataset/activity/fi-doc-inf_diario) ·
[Tesouro Direto — histórico de preços e taxas](https://www.tesourodireto.com.br/en/produtos/dados-sobre-titulos/historico-de-precos-e-taxas) ·
[B3 — cotações históricas](https://www.b3.com.br/pt_br/market-data-e-indices/servicos-de-dados/market-data/historico/mercado-a-vista/cotacoes-historicas/) ·
[B3 — layout COTAHIST (PDF)](https://www.b3.com.br:443/data/files/33/67/B9/50/D84057102C784E47AC094EA8/SeriesHistoricas_Layout.pdf) ·
[rb3](https://docs.ropensci.org/rb3/articles/Fetching-historical-equity-data.html)

**Cuidado metodológico:** séries brasileiras longas atravessam hiperinflação e mudanças de regime (Plano Real, 1994).
Estatísticas devem usar, por padrão, **pós-1999/2000** (câmbio flutuante + metas de inflação) e explicitar o período.

### 5.3 Tributação (legislação muda — o motor fiscal precisa ser versionado por vigência)
| Item | Regra atual (resumo) |
|---|---|
| Renda fixa tributável e fundos | tabela regressiva: 22,5% (≤180d), 20% (≤360d), 17,5% (≤720d), 15% (>720d) |
| Fundos abertos | **come-cotas** semestral (maio/novembro) |
| ETFs de renda fixa | alíquota por prazo médio da carteira: 25% / 20% / 15% |
| Ações (swing trade) | 15% sobre ganho; isenção para vendas ≤ R$ 20 mil/mês; day trade 20% |
| FII | rendimentos isentos para PF (com condições); ganho de capital 20% |
| LCI/LCA/CRI/CRA | isentas; **⚠ PL 6.155/2026** prevê 5% para emissões a partir de 2027 (status de sanção a confirmar) |
| Dividendos | **Lei 15.270/2025**: retenção de 10% acima de R$ 50 mil/mês por empresa; IR mínimo para renda anual > R$ 600 mil (a partir de 2026) |
| FGC | garantia até R$ 250 mil por CPF por instituição, teto global ⚠ verificar |

Fontes: [Lei 15.270/2025](https://normas.leg.br/?urn=urn%3Alex%3Abr%3Afederal%3Alei%3A2025-11-26%3B15270) ·
[PwC — tributação de dividendos](https://www.pwc.com.br/pt/thinking-about-taxes/tax-intelligence/2025/tax-intelligence-ed-48-tributacao-de-dividendos.pdf) ·
[Seu Dinheiro — fim da isenção de LCI/LCA](https://www.seudinheiro.com/2026/financas-pessoais/fim-da-isencao-de-lci-e-lca-passa-na-camara-o-que-ja-esta-definido-e-o-que-depende-do-senado-e-da-receita/) ·
[ANBIMA — séries P2 / ETFs de renda fixa](https://www.anbima.com.br/data/files/E9/C7/A4/3F/16FBC91067D089C9BA2BA2A8/Metodologia_IMA_Series_P2_mar26.pdf)

### 5.4 Questão regulatória do próprio software ⚠
No Brasil, **recomendação personalizada de investimentos** é atividade de **consultoria de valores mobiliários**,
regulada pela CVM (Resolução CVM 19/2021) e exige autorização. Um software open source, educacional e
**autoexecutado pelo usuário** tende a estar em situação diferente, mas isso precisa de **parecer jurídico**
antes de qualquer oferta pública como serviço. Ver decisão D-04 na especificação.
