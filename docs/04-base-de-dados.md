# 04 — Base de dados histórica local

> Objetivo: uma base **consistente, auditável e local**, baixada de fontes públicas e mantida em
> cópia na máquina do usuário. Todas as simulações do app rodam sobre ela, inclusive offline.
> As fontes abaixo foram **testadas em 21/12/2026** (status, formato e início do histórico).

## 1. Requisitos

| ID | Requisito |
|---|---|
| BD-1 | Todo dado vem de uma fonte pública identificada (URL, licença, data da coleta). |
| BD-2 | O arquivo **original** baixado é guardado sem alteração, com SHA-256, para auditoria e reprocessamento sem rede. |
| BD-3 | Atualização **incremental**: baixa só o que falta e rebaixa uma janela recente para pegar revisões. |
| BD-4 | Validação automática antes de publicar qualquer dado novo; problemas registrados, nunca escondidos. |
| BD-5 | **Snapshots imutáveis**: cada simulação aponta para um snapshot (id + hash), o que a torna reprodutível. |
| BD-6 | O app funciona 100% offline com o último snapshot válido. |
| BD-7 | Tudo em formato aberto (DuckDB + Parquet + CSV/ZIP originais), legível fora do app. |
| BD-8 | Possibilidade de distribuir um **snapshot inicial pronto** (*seed*), para o primeiro uso não depender de horas de download; vale só para fontes cuja licença permite redistribuir. |

## 2. Fontes verificadas

| Fonte | Endpoint | Conteúdo útil | Início | Formato / tamanho | Licença / uso |
|---|---|---|---|---|---|
| **BCB SGS** | `api.bcb.gov.br/dados/serie/bcdata.sgs.{cod}/dados?formato=json&dataInicial=…&dataFinal=…` | **12** CDI diário (% a.d.), **11** Selic diária, **4389** CDI anualizado, **433** IPCA mensal, **189** IGP-M, **1** PTAX venda (USD) | CDI desde 1986 | JSON; janela máx. 10 anos por consulta | ODbL |
| **Tesouro Transparente** | `…/download/PrecoTaxaTesouroDireto.csv` | taxa e PU diários de todos os títulos do Tesouro Direto (Selic, Prefixado, IPCA+, IGP-M+, Renda+, Educa+) | 2004/2005 | CSV `;` com vírgula decimal, ~15 MB, ~180 mil linhas | dados abertos gov.br |
| **B3: estatísticas de índices** | `sistemaswebb3-listados.b3.com.br/indexStatisticsProxy/IndexCall/GetPortfolioDay/{base64({"index","language","year"})}` | fechamento diário de **IBOV**, **IFIX** e demais índices B3, um ano por chamada | IBOV ≥ 1995 (testado), IFIX 2011 | JSON | ⚠ termos B3: uso pessoal; verificar redistribuição |
| **B3: COTAHIST** | `bvmf.bmfbovespa.com.br/InstDados/SerHist/COTAHIST_A{ano}.ZIP` | cotações de todos os papéis, incluindo ETFs (BOVA11, IVVB11, XFIX11…) e BDRs | 1986 | TXT de largura fixa, ~90 MB/ano zipado | ⚠ termos B3 |
| **CVM: informe diário** | `dados.cvm.gov.br/dados/FI/DOC/INF_DIARIO/DADOS/inf_diario_fi_{AAAAMM}.zip` (antes de 2021: `/HIST/inf_diario_fi_{AAAA}.zip`) | cota diária e patrimônio de todos os fundos | 2000s | CSV zipado, ~10 MB/mês, ~90 MB/ano no histórico | dados abertos CVM |
| **ANBIMA: IMA** | `anbima.com.br/informacoes/ima/arqs/ima_completo.xml` | IRF-M, IMA-B, IMA-S etc.: número-índice, duration, yield | **só o dia corrente** | XML ISO-8859-1 | ⚠ termos ANBIMA |
| **IBGE SIDRA** | `apisidra.ibge.gov.br/values/t/1737/…` | IPCA (conferência cruzada com o BCB) | 1979 | JSON | dados abertos |
| **Ken French Data Library** | `mba.tuck.dartmouth.edu/…/F-F_Research_Data_Factors_CSV.zip` | retorno total do mercado de ações dos EUA, mensal, em USD | 1926 | CSV zipado | uso acadêmico livre, com citação |

Fontes **não** adotadas como base:
- **Yahoo Finance**: responde, mas os termos de uso proíbem esse tipo de uso e não há garantia de estabilidade.
- **Histórico ANBIMA completo**: exige cadastro ou licença. Fica como importação manual opcional, se o usuário tiver o arquivo.

### 2.1 Fontes internacionais e de mercado (testadas em 21/12/2026)

| Fonte | Conteúdo | Status no teste | Uso |
|---|---|---|---|
| **Ken French Data Library** | mercado EUA, fatores, carteiras; mensal desde 1926, diário desde 1926 | ✅ | histórico longo de ações EUA (retorno total) |
| **Shiller (Yale)** | S&P 500 com dividendos, CPI, juros de 10 anos; mensal desde 1871 | ✅ (XLS) | histórico muito longo; validação |
| **BLS API** (`api.bls.gov`) | CPI-U (CUUR0000SA0) | ✅ sem chave (v1, limite diário baixo) | deflator USD |
| **US Treasury** (`home.treasury.gov`, CSV) | curva de Treasuries diária (1 mês a 30 anos) | ✅ | T-bill (livre de risco USD), curva EUA, proxies de renda fixa EUA |
| **FRED** (St. Louis Fed) | S&P 500, juros, câmbio, inflação | ⚠ sem conexão a partir do ambiente de teste; usar API com chave gratuita do usuário | complementar |
| **Kraken API** | BTC/USD OHLC diário | ✅ (histórico desde 2013) | série histórica de bitcoin |
| **Coinbase API** | BTC spot | ✅ | painel do dia |
| Binance API | cripto | ❌ bloqueada por região no teste | não usar como padrão |
| **AwesomeAPI** (`economia.awesomeapi.com.br`) | USD/BRL, EUR/BRL, BTC/BRL em tempo real | ✅ | painel do dia |
| **BCB Olinda: Focus** | expectativas de IPCA, Selic, câmbio, PIB | ✅ OData JSON | RF-12.3 |
| **B3: contratos futuros** (ajustes do pregão, DI1/DOL/IND) | preços de ajuste diários | ⚠ a página é montada por JavaScript; investigar os arquivos "Pesquisa por pregão" da B3 e o que o pacote `rb3` usa | RF-12 |
| **ANBIMA: ETTJ** | curvas de juros prefixada e real | ⚠ a verificar | RF-12.2 |
| **Yahoo Finance** (`query1.finance.yahoo.com/v8/finance/chart`) | ^BVSP, ^GSPC (desde 1927), ES=F, NQ=F, ETFs, praticamente tudo | ✅ técnico, ⚠ **termos de uso restritivos e API não oficial** | **provedor opcional** (D-10): o usuário ativa para uso pessoal; nunca é a fonte de uma série da base sem marcação |

### 2.1b ETFs (universo do otimizador)

| Mercado | Fonte primária | Retorno total? | Observações |
|---|---|---|---|
| ETFs B3 | **COTAHIST** (preço diário) | ⚠ verificar ETF a ETF: muitos reinvestem proventos (preço ≈ retorno total), outros distribuem (ex.: ETFs de dividendos e de FII) | proventos distribuídos exigem tabela de eventos para ajuste |
| ETFs EUA | ⚠ a definir: provedor com chave gratuita (dados ajustados por dividendos) ou Yahoo opcional (D-10) | ajustado por dividendos | testar termos e cobertura na F1 |
| Extensão do histórico | índice de referência (Ken French, Shiller, IMA/proxies, Ibovespa, IFIX) **menos a taxa de administração** | sim | emenda marcada; o usuário pode desligar |

Cada ETF do universo guarda: ticker, mercado, moeda, índice de referência, taxa de administração, data de início, política de proventos e regra de encadeamento.

### 2.4 Fundos de investimento (CVM, verificado em 21/12/2026)

A fonte oficial e aberta é a **CVM**. A ANBIMA mantém classificação e bases próprias (ANBIMA Data/Feed), mas com acesso mediante cadastro ou licença. A classificação ANBIMA de cada fundo, porém, **vem no cadastro da CVM**.

| Conjunto | Endpoint | Conteúdo útil |
|---|---|---|
| Cadastro (pós-Res. CVM 175) | `dados.cvm.gov.br/dados/FI/CAD/DADOS/registro_fundo_classe.zip` (`registro_fundo.csv`, `registro_classe.csv`, `registro_subclasse.csv`) | CNPJ, nome, situação, data de início, **Classificação ANBIMA** (ex.: "Multimercados Livre"), classificação CVM, indicador de desempenho (benchmark), público-alvo, tributação de longo prazo, ESG, exclusivo, PL, administrador, gestor, custodiante. ~34 mil classes em funcionamento |
| Lâmina de informações essenciais (mensal) | `…/FI/DOC/LAMINA/DADOS/lamina_fi_AAAAMM.zip` (4 CSVs) | **Taxa de administração** (e mín./máx.), **taxa de performance**, taxas de entrada/saída, **classe de risco 1–5** (declarada pelo administrador), público-alvo, objetivo, política de investimento, % no exterior, % crédito privado, alavancagem, aplicação mínima, **prazos de cotização e resgate**, carência, índice de referência; **rentabilidades mensais e anuais** vs. índice; composição da carteira por tipo de ativo. ~1.040 fundos por mês (só os que publicam lâmina, tipicamente os de varejo) |
| Informe diário | `…/FI/DOC/INF_DIARIO/DADOS/inf_diario_fi_AAAAMM.zip` (histórico em `/HIST/`) | **Cota diária**, PL, captação, resgate, nº de cotistas. É daqui que sai o **desempenho histórico** |
| Extrato | `…/FI/DOC/EXTRATO/DADOS/extrato_fi_AAAA.csv` | **Usado (F1.4a)**: condomínio aberto/fechado, `QT_DIA_PAGTO_RESGATE` (prazo do pedido ao pagamento; `TP_DIA_PAGTO_RESGATE` úteis/corridos), carência, taxa de administração (% a.a.; valores > 10 são R$ de fundos fechados e são descartados), performance, aplicação mínima, limites de crédito privado/exterior. Cada fundo entrega 1 vez por ano: 2023–2026 juntos cobrem ~63% dos fundos ativos |

Achados:
- O campo de endereço eletrônico da lâmina vem **sem pontuação** (ex.: `wwwbradescocombr`): não serve como link. O link para o documento da lâmina deve apontar para a consulta pública da CVM pelo CNPJ (URL exata a confirmar na F1.4).
- O CSV da lâmina tem textos com quebra de linha dentro de aspas: leitura serial (`parallel=false` no DuckDB).
- "Perfil de investimento" individual (suitability) é feito por cada distribuidor e não é público. O dado público mais próximo é a **classe de risco 1–5 da lâmina** e o **público-alvo**.
- Volume: o informe diário completo (todas as classes, ~20 anos) chega a ~100 milhões de linhas. **Implementado (F1.4):** guarda cota, PL, cotistas, captação e resgate; descarta fundos **exclusivos** (no máximo 1 cotista no mês), que são metade das linhas, **exceto os de previdência** (o cotista único é a seguradora; o público investe via PGBL/VGBL; ex.: TREND PÓS II XP SEGUROS PREVIDENCIÁRIO). Quando o critério muda, os meses são reprocessados das cópias locais em `raw/cvm/`, sem novo download; padrão desde **2015** (`polinvest data update FUNDOS --fundos-desde 2000` para tudo). São ~3,5 milhões de linhas por ano; 2025–2026 baixam e entram em ~1 minuto.
- Dois formatos no informe diário: até 2024 `CNPJ_FUNDO`; depois da Res. 175 `CNPJ_FUNDO_CLASSE` + `ID_SUBCLASSE`. O id local é o CNPJ só com dígitos (`FI:<cnpj>` no gráfico), com `-<subclasse>` quando houver.
- A taxa de administração vem da lâmina (só fundos de varejo, ~1.100) ou, para fundos antigos, do `cad_fi.csv`. Fundos *master* e de previdência em geral não têm lâmina.
- Tabelas: `fund_daily`, `fund_registry` (substituída semanalmente), `fund_lamina` (a mais recente de cada fundo, varrendo 24 meses), `fund_stats` (recalculada a cada atualização: retorno 12m, 3 e 5 anos a.a., volatilidade 12m, pior queda 3 anos, % do CDI).

### 2.2 Política de provedores
- Cada série declara um **provedor primário** e, opcionalmente, **provedores alternativos**. O conflito entre eles é registrado como `quality_issue` quando passa da tolerância.
- Ordem de preferência: **oficial/aberta → acadêmica → comercial gratuita com termos claros → opcional ativada pelo usuário**.
- O painel do dia (RF-13) usa **um cache efêmero** (`quotes/`): nada dali entra na base histórica nem em snapshots.

### 2.3 Classes internacionais e seus proxies

| Classe | Série primária | Início | Alternativa |
|---|---|---|---|
| Ações EUA (total market) | Ken French Mkt (Mkt-RF + RF) | 1926 | Shiller (S&P 500 TR) |
| S&P 500 | Shiller (mensal TR) / Yahoo ^GSPC (diário, preço, opcional) | 1871 / 1927 | — |
| Treasuries curtos / T-bill | US Treasury (curva) → retorno reconstruído por duration | 1990 | Ken French RF |
| Treasuries longos | US Treasury 10/20/30 anos → proxy de retorno total | 1990 | Shiller GS10 |
| Bitcoin | Kraken XBTUSD | 2013 | Coinbase |
| Ouro | ⚠ fonte aberta a definir | — | Yahoo GC=F (opcional) |
| Câmbio | BCB PTAX (série 1) | 1984 | AwesomeAPI (só no dia) |
| Inflação EUA | BLS CPI-U | 1913 | Shiller CPI |

## 3. Problemas de consistência já identificados

| # | Problema | Tratamento |
|---|---|---|
| C-1 | **O Ibovespa antigo vem em pontos da época.** A B3 devolve ~32.700 pontos em jan/1995, porque o índice ainda não tinha sido dividido por 10 (divisão de 1997). | Tabela versionada de divisões/redenominações, aplicada na camada normalizada, com teste. Golden: retorno de 1995–1997 contra fonte independente. |
| C-2 | **Sem histórico gratuito do IMA-B e do IRF-M.** | Reconstruir **proxies** a partir dos PUs do Tesouro Direto: carteiras de NTN-B/LTN com duration-alvo, rebalanceadas mensalmente. Validar diariamente contra o `ima_completo.xml` (que passa a ser coletado e guardado todo dia). |
| C-3 | **Tesouro Direto tem taxa de compra e taxa de venda.** | Retornos calculados pelo **PU de venda/base** (marcação a mercado). Para simular o investidor de varejo, considerar o spread na compra. |
| C-4 | **A meta Selic (série 432) vem preenchida até datas futuras.** | Cortar sempre na data de coleta; preferir a série 11/12 (taxa efetiva). |
| C-5 | **A API do BCB limita a janela a 10 anos.** | Paginar por blocos de 10 anos. |
| C-6 | **O informe da CVM é reenviado/corrigido.** | Rebaixar os últimos 3 meses a cada atualização; a versão nova substitui a anterior, e a diferença fica registrada. |
| C-7 | **Calendários diferentes** (B3, ANBIMA, BCB, EUA). | Calendário mestre de dias úteis brasileiros; séries de frequências diferentes só se juntam após reamostragem explícita (diária → mensal). |
| C-8 | **Retorno total vs. preço.** Ibovespa e IFIX já são índices de retorno total; ETFs e ações no COTAHIST não incluem proventos. | Marcar o tipo `total_return` / `price_only` em cada série; o simulador só aceita retorno total, ou exige ajuste de proventos. |
| C-9 | **Quebras de regime** (antes do Real e antes de 1999). | Período padrão desde 2000; séries anteriores ficam disponíveis com aviso. |
| C-13 | **PTAX em moedas pré-Real**: os valores de 1984 a 06/1994 estão em cruzeiro, cruzado, cruzado novo e cruzeiro real (a validação detecta as 4 trocas: 1986, 1989, 1993, 1994). | Conversões de moeda só a partir de 01/07/1994; aviso `moeda_antiga`. |
| C-14 | **BCB devolve HTML de "Requisição inválida!" com status 200** em parte das consultas. | O downloader valida o conteúdo (JSON) e tenta de novo com espera crescente. |
| C-15 | **Ibovespa sem ajuste de escala na B3**: a série histórica oficial tem 11 divisões (÷100 em 1983; ÷10 em 1985, 1988, 1989, 1990, 1991, 1992, 1993 duas vezes, 1994 e 1997). | Ajuste pela tabela de divisões; a série guardada é contínua em pontos atuais (teste automático). |
| C-16 | **Curva prefixada do Tesouro não tem 10 anos todos os dias** (o título mais longo oscila entre 10,0 e 10,9 anos). | BR10Y segue o título mais próximo (como o TVC:BR10Y); BR10Y_CM interpola só quando possível. BR20Y/BR30Y nominais não existem no Brasil: só juro real. |
| C-17 | **Base DuckDB com um único processo escritor**: outro processo (ex.: atualização pela linha de comando) bloqueia a abertura. | Espera de até 8 s e, na interface, aviso com nova tentativa automática (sem fechar o app). |
| C-18 | **COTAHIST sem ajuste de proventos**: preços reais de cada pregão; desdobramentos e dividendos aparecem como quedas. Arquivos recentes têm bytes fora do latin-1. | Retorno total exige ajuste (F1.3c). ETFs que reinvestem (DIVO11, BOVA11…) já refletem o retorno total na cota. Leitura filtra o mercado à vista e converte para UTF-8. |
| C-19 | **Proventos da B3 só cobrem ~12 meses** na fonte pública; eventos de ações (desdobramentos etc.) têm histórico completo. | Tabela `b3_events` acumulativa e atualização semanal; retorno total anterior à 1ª coleta fica incompleto e é informado na nota do gráfico. |
| C-20 | **ETFs de renda fixa (B5P211, LFTB11, IMAB11…) não constam do COTAHIST.** | Histórico mostrado pelo índice que replicam (aviso na nota); o preço ao vivo do ETF não é emendado nessa série. Pendente: fonte própria ou gravação diária do fechamento. |
| C-21 | **Cotas de fundos são líquidas de taxas, mas não de impostos**; fundos com "come-cotas" têm a cota reduzida em maio e novembro só para quem é tributado (a cota publicada não sofre o come-cotas). | Retornos comparáveis entre fundos e com o CDI bruto; a nota da tela avisa que não há IR. |
| C-10 | **Mudanças de URL** (a CVM mudou o link do cadastro em 2026). | URLs ficam no registro de fontes (dados, não código); se o download falhar, o app mantém o último snapshot válido e avisa. |
| C-11 | **Fusos e calendários BR × EUA × 24/7** (cripto). | Séries diárias de mercados diferentes são alinhadas por "último preço conhecido no fechamento de referência"; a frequência mensal é o padrão para comparar carteiras multimercado. |
| C-12 | **Moeda** | Toda série guarda a moeda nativa; a conversão é feita na análise usando a PTAX do mesmo dia (sem olhar para frente: *look-ahead*). |

## 4. Arquitetura em camadas

```
 fontes web ──► [1 RAW] ──► [2 NORMALIZADA] ──► [3 DERIVADA] ──► [4 SNAPSHOT] ──► simulações / GUI
               arquivos       observações          séries das        manifesto
               originais      padronizadas         classes de        imutável
               + sha256       (DuckDB)             ativos            (id + hash)
```

1. **RAW**: cada arquivo exatamente como veio, em `raw/{fonte}/{AAAA}/…`, com registro de URL, data/hora, tamanho e SHA-256.
2. **NORMALIZADA**: parser por fonte → tabela única `observations(series_id, date, value)` + metadados. Aplica as correções C-1 a C-8 de forma explícita e versionada.
3. **DERIVADA**: séries prontas para simular, em retorno total, diárias e mensais, nominais e reais (IPCA), em BRL:
   - **Caixa / pós-fixado**: CDI acumulado (SGS 12)
   - **Prefixado**: proxy IRF-M (Tesouro Prefixado)
   - **Inflação curta / longa**: proxies IMA-B 5 / IMA-B 5+ (Tesouro IPCA+)
   - **Ações Brasil**: Ibovespa (B3)
   - **Imobiliário**: IFIX (B3, desde 2011)
   - **Internacional** (moeda nativa USD): ações EUA, S&P 500, Treasuries curtos/longos, bitcoin, CPI-U, T-bill (ver §2.3)
   - **Futuros e curvas**: DI1, DOL, IND (séries contínuas com rolagem), curva de Treasuries, Focus
   - **Sintéticos**: definidos por receitas YAML (spec RF-11), calculados sob demanda e guardados em cache por (receita, snapshot)
   - **Dólar**: PTAX; a conversão BRL⇄USD é feita na análise, nunca gravada
   - **Inflação**: IPCA (índice encadeado)
4. **SNAPSHOT**: um manifesto (JSON) que lista a versão de cada série derivada e o hash dela. Simulações e relatórios guardam o `snapshot_id`.

### Esquema (DuckDB)
```sql
sources(source_id, name, base_url, license, terms_url, notes)
raw_files(file_id, source_id, url, fetched_at, sha256, bytes, path, status)
series(series_id, source_id, name, kind,           -- rate | index | price | return
       return_type,                                -- total_return | price_only | n/a
       unit, frequency, currency, first_date, last_date, method_version)
observations(series_id, date, value, file_id)      -- PK (series_id, date)
corrections(series_id, rule_id, description, applied_from, applied_to, factor)
quality_issues(issue_id, series_id, date, rule, severity, detail, detected_at)
snapshots(snapshot_id, created_at, manifest_json, sha256, parent_snapshot_id)
```
Local padrão (XDG): `~/.local/share/polinvest/` (`polinvest.duckdb`, `raw/`, `snapshots/`). Configurável.

## 5. Atualização

`polinvest data update [--source X] [--since AAAA-MM-DD]`, e o botão "Atualizar dados" na GUI, com progresso por fonte:

1. Ler a "marca d'água" (última data válida) de cada série.
2. Baixar só o que falta, mais a janela de revisão (C-6). Limitar a taxa de requisições e repetir com *backoff* em caso de falha; identificar o cliente com um User-Agent genérico do projeto.
3. Gravar o RAW e verificar o hash: se o arquivo for idêntico ao anterior, não reprocessar.
4. Normalizar → validar → derivar.
5. Se a validação passar, gerar um novo snapshot. Se falhar, manter o snapshot anterior como ativo e mostrar o relatório de qualidade.

Carga inicial estimada: COTAHIST (~30 anos × ~90 MB) e CVM (~20 anos) são os volumes grandes, ambos **opcionais** (necessários só para ETFs/fundos individuais). O núcleo das classes de ativos (BCB + Tesouro + índices B3 + Ken French) tem **< 50 MB** e baixa em minutos.

## 6. Validação (regras automáticas)

| Regra | Exemplo |
|---|---|
| Schema / tipos | data válida, valor numérico, decimal com vírgula convertido corretamente |
| Unicidade | uma observação por (série, data) |
| Calendário | sem dados em fins de semana nas séries diárias BR; lacunas > N dias úteis sinalizadas |
| Limites | variação diária do Ibovespa fora de ±25% → erro; CDI diário fora de [0, 0,1]% → erro |
| Continuidade | salto no nível sem divisão registrada (C-1) → erro |
| Cruzada | IPCA do BCB = IPCA do IBGE; CDI anualizado (4389) coerente com o CDI diário (12); proxy IMA-B vs. IMA-B oficial do dia (C-2), dentro de tolerância |
| Golden | valores publicados conhecidos (CDI acumulado de um ano, IPCA anual oficial, variação anual do Ibovespa) |

## 7. Como a GUI usa a base (simulação histórica como eixo)

A interface é construída em torno de **"o que teria acontecido, com dados reais"**:

- **Explorador de séries**: gráfico de qualquer série (nominal/real, escala log), drawdowns e correlações em janela móvel.
- **Simulador histórico**: o usuário monta uma carteira por classes e define aporte mensal, rebalanceamento e custos. Escolhe uma data de início e vê a trajetória real, em R$ e em R$ de hoje.
- **Todas as janelas históricas** (*rolling*): a mesma estratégia simulada começando em **cada mês** desde 2000. Mostra a distribuição dos resultados, o pior e o melhor caso e o tempo de recuperação. É o jeito mais honesto de mostrar risco sem modelo.
- **Replays de crises**: 2002 (eleição/câmbio), 2008, 2015–16, 2020, com a perda em R$ para o patrimônio do usuário.
- **Comparação lado a lado** de 2 a 4 carteiras sobre o mesmo período e o mesmo snapshot.
- **Monte Carlo ancorado em dados reais**: *block bootstrap* de retornos históricos (blocos de 12 a 24 meses), sem distribuições inventadas.
- **Moeda e nominal/real** alternáveis em todas as telas (BRL/IPCA ou USD/CPI).
- **Estratégias de aporte** (pontual, recorrente, DCA, value averaging, fluxo personalizado) aplicadas a qualquer carteira, com TIR e TWR.
- Todo gráfico exibe **período, fontes e snapshot** usados.
