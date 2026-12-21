# 05 — Perfil por métricas, faixa esperada e otimizador em grade

> Este é o **coração do produto**: o usuário declara o que quer (perfil + faixas de métricas +
> simplicidade), vê na hora o que isso significa num gráfico, e o software procura no histórico
> real as carteiras que entregaram isso — e mede **com que frequência** entregaram.

## 1. Entradas do usuário

### 1.1 Simplicidade (parâmetro de primeira classe)
- **Número máximo de ativos/fundos** na carteira (`k`, ex.: 1 a 8). Padrão sugerido: 3–4.
- Opcional: peso mínimo por ativo (o grid já impõe ≥ 5%).
- Justificativa: carteiras simples são mais fáceis de manter e rebalancear, custam menos e aumentam a chance de o investidor manter a disciplina (princípio de Vanguard, `01-fundamentos.md` §1.3). Também é o parâmetro que torna a otimização exaustiva computacionalmente viável (§4.2).
- Em empate de qualidade, **o software prefere a carteira mais simples**.

### 1.2 Perfil tradicional ↔ faixas de métricas
Dois modos de entrada, **sincronizados**:

1. **Rótulo tradicional** (compatível com a linguagem da CVM 30): Ultraconservador, Conservador, Moderado, Arrojado, Agressivo. Escolher um rótulo posiciona os *sliders* em faixas padrão.
2. **Sliders de faixa** (cada um com mín–máx), anualizados, na moeda e base (nominal/real) escolhidas:

| Métrica | Significado | Slider |
|---|---|---|
| Volatilidade | oscilação típica | faixa, ex.: 5–10% a.a. |
| **Drawdown máximo** | pior queda do pico ao vale | limite, ex.: ≤ 15% |
| **Potencial de ganho** (retorno esperado) | retorno real anual mediano | faixa, ex.: 3–6% a.a. acima da inflação |
| Tempo máx. de recuperação | meses para voltar ao pico | limite (opcional) |
| Perda máxima em 12 meses | pior janela de 1 ano | limite (opcional) |
| Exposição cambial | % fora da moeda base | faixa (opcional) |

Mexer em um slider atualiza o rótulo exibido para o mais próximo (ex.: "entre Moderado e Arrojado").

**Faixas padrão por rótulo — ilustrativas, a calibrar com a base histórica (ADR na fase de implementação):**

| Perfil | Volatilidade | DD máximo | Potencial (real a.a.) |
|---|---|---|---|
| Ultraconservador | 0–3% | ≤ 3% | conforme histórico do CDI/T-bill real |
| Conservador | 2–6% | ≤ 8% | |
| Moderado | 5–10% | ≤ 15% | |
| Arrojado | 9–16% | ≤ 30% | |
| Agressivo | 14–25% | ≤ 50% | |

> A coluna de potencial fica em branco de propósito: no Brasil o CDI real pós-2000 foi alto, e nos EUA o T-bill real foi próximo de zero — o retorno associado a cada nível de risco **depende da moeda e do período** e deve ser calibrado a partir dos dados, não fixado à mão.

### 1.3 Outras entradas
- Universo de ativos (§2), moeda (BRL/USD), nominal/real, horizonte, estratégia de aporte (RF-6.6), política de rebalanceamento, custos.

## 2. Universo de ativos (primeira fase)

**ETFs e grupos de ações** — sem ações avulsas.

| Grupo | Exemplos (B3) | Exemplos (EUA) |
|---|---|---|
| Ações amplas | ETFs de Ibovespa, IBrX | total market, S&P 500 |
| Grupos de ações | small caps, dividendos, setoriais | Nasdaq-100, setoriais, valor/crescimento, mundo ex-EUA, emergentes |
| Renda fixa | ETFs de IMA-B, IMA-B 5, IRF-M, pós-fixados; **títulos do Tesouro Direto** | Treasuries curtos/longos, TIPS, aggregate |
| Imobiliário | ETF de IFIX | REITs |
| Alternativos | ouro, bitcoin | ouro, bitcoin |
| Caixa | CDI / Tesouro Selic | T-bill |

- Cada ativo do universo é um **instrumento investível** (conta para a simplicidade) com **série histórica de retorno total** na moeda nativa.
- **Histórico curto dos ETFs** (muitos têm < 15 anos): a série é estendida por **encadeamento com o índice de referência menos a taxa de administração** (RF-11.5); a emenda é marcada no gráfico e o usuário pode desligar o encadeamento.
- "Grupos de ações" = índices/ETFs setoriais e de fator. **Cestas personalizadas de ações** (ex.: "bancos, pesos iguais") ficam para depois: exigem ajuste de proventos ação a ação.
- O universo padrão traz ~10–15 ativos curados (um por classe principal); o usuário pode ampliar.

## 3. Faixa esperada — o gráfico que reage aos sliders

### 3.1 Construção
A partir dos sliders, com **μ** = potencial de ganho (centro da faixa) e **σ** = volatilidade (centro da faixa), em log-retornos:

- Trajetória central: `V(t) = V0 · exp(μ_log · t)`
- Faixa interna (≈ 80%): `V0 · exp(μ_log · t ± 1,28 · σ · √t)`
- Faixa externa (≈ 95%): `V0 · exp(μ_log · t ± 1,96 · σ · √t)`
- **Linha de drawdown máximo**: piso móvel = pico acumulado × (1 − DDmáx).

Mais volatilidade → **sombra mais larga**, abrindo com √t; mais potencial → cone mais inclinado.
Com aportes recorrentes, a faixa é obtida por simulação (mesmos μ, σ) em vez da fórmula fechada.

### 3.2 Interação
- O cone é redesenhado **em tempo real** (< 50 ms) ao arrastar os sliders (cálculo fechado, sem otimização).
- Sobre o cone, sobrepostos (alternáveis):
  - trajetórias **históricas reais** de carteiras de referência do rótulo escolhido, normalizadas em 100 no início, em todas as janelas (*spaghetti* translúcido);
  - a trajetória da carteira selecionada;
  - marcação dos trechos fora da faixa.
- Indicador de **coerência**: se a combinação de sliders for historicamente impossível (ex.: potencial alto com volatilidade muito baixa), o app avisa e mostra a fronteira — "nenhuma carteira do universo entregou isso; a mais próxima entregou X".

## 4. Otimizador em grade com dados históricos

### 4.1 Espaço de busca
- Pesos em **múltiplos de 5%**, soma 100%, de 1 até `k` ativos (simplicidade), cada ativo escolhido com ≥ 5%.
- Restrições adicionais opcionais: mín./máx. por classe, exposição cambial, liquidez.
- Quantidade de carteiras: `Σ_{j=1..k} C(N, j) · C(19, j−1)` para N ativos no universo:

| N \ k | 3 | 4 | 5 | 6 |
|---|---|---|---|---|
| 10 | 21 mil | 225 mil | 1,2 mi | 3,6 mi |
| 15 | 80 mil | 1,4 mi | 13 mi | 71 mi |
| 20 | 199 mil | 4,9 mi | 65 mi | 516 mi |
| 30 | 703 mil | 27 mi | 580 mi | 7,5 bi |

### 4.2 Estratégia de cálculo
1. **Pré-cálculo** (uma vez por universo/snapshot/moeda): matriz de retornos mensais alinhada (T meses × N ativos), médias e covariância.
2. **Estágio 1 — filtro barato (todas as carteiras)**: retorno médio `w·μ` e volatilidade `√(wᵀΣw)`; descarta quem está fora das faixas com margem de tolerância. Vetorizado (NumPy/Numba), em blocos.
3. **Estágio 2 — métricas de trajetória (sobreviventes)**: série de patrimônio com rebalanceamento e estratégia de aporte, drawdown máx., tempo de recuperação, pior 12 meses.
4. **Estágio 3 — aderência por janelas (finalistas)**: §5.
5. **Ranking** pelo critério escolhido (máx. potencial dentro do risco; mín. drawdown dentro do potencial; máx. aderência; robustez) + fronteira de Pareto em (potencial, DD, simplicidade).

- Limite operacional: busca exaustiva até ~10⁸ carteiras; acima disso, o app sugere reduzir `k` ou o universo, ou usa **busca heurística no mesmo grid** (amostragem + busca local em passos de 5%), avisando que não é exaustiva.
- Meta de desempenho: N = 15, k = 4 (1,4 mi carteiras) completo em < 30 s; resultados parciais aparecem progressivamente na GUI.
- Mesma semente/snapshot/parâmetros → mesmo resultado (P3).

### 4.3 Proteção contra sobreajuste (*data snooping*)
Escolher a melhor entre milhões de carteiras no mesmo histórico garante que ela pareça ótima **no passado**. Mitigações obrigatórias:
- **Robustez de vizinhança**: nota de cada carteira = média das métricas dela e das vizinhas (±5% em um par de ativos). Preferir "platôs" a "picos".
- **Validação fora da amostra**: opção de escolher no período A e medir a aderência no período B (*walk-forward*), exibida lado a lado.
- **Transparência do número de tentativas**: o relatório informa quantas carteiras foram testadas; métricas como Sharpe podem ser apresentadas na versão deflacionada (Bailey & López de Prado, *The Deflated Sharpe Ratio*, 2014).
- **Comparação obrigatória** com 1/N dos mesmos ativos e com a carteira-modelo do rótulo.
- **Preferência por simplicidade** em empates.

## 5. Aderência histórica por janelas (5, 10, 20, 30 anos)

Para cada carteira finalista e cada tamanho de janela W ∈ {5, 10, 20, 30} anos:
1. Simular a carteira começando em **cada mês** possível do histórico (janelas sobrepostas).
2. Em cada janela, comparar a trajetória (normalizada em 100) com a **faixa esperada** dos sliders.

| Indicador | Definição |
|---|---|
| **% do tempo na faixa** | fração de (janela × mês) com o patrimônio dentro da faixa de 80% |
| % das janelas que terminam na faixa | valor final dentro da faixa |
| % das janelas que respeitam o DD máx. | nenhuma queda além do limite |
| % abaixo / % acima | onde a carteira esteve quando saiu da faixa |
| Pior / mediana / melhor janela | retorno anualizado |
| Nº de janelas e nº de janelas **independentes** | ≈ meses ÷ (12·W): mostra quanta evidência há de fato |

- Sob o próprio modelo, ~80% do tempo na faixa interna seria o esperado; o desvio disso mede se o cone **promete demais ou de menos** para aquela carteira.
- **Limite de dados, mostrado sem disfarce**: com dados brasileiros desde 2000 (~26 anos), janelas de 30 anos **não existem**, e de 20 anos há ~73 sobrepostas (uma por mês de início) mas só ~1 independente. Para 20–30 anos, só há evidência real com séries longas (EUA desde 1926, ou proxies encadeados). O app exibe "dados insuficientes" em vez de extrapolar.

### Visualização
- Mapa de calor **carteira × janela** (5/10/20/30) com o % do tempo na faixa.
- Para a carteira selecionada: as trajetórias de todas as janelas sobre o cone (*spaghetti*), coloridas por dentro/fora da faixa.
- Gráfico de dispersão volatilidade × potencial de todas as carteiras avaliadas, com a **caixa-alvo** dos sliders e a fronteira de Pareto destacada.

## 6. Saída
- Lista de carteiras candidatas (tipicamente 5–20), cada uma com: pesos (múltiplos de 5%), nº de ativos, métricas históricas, aderência por janela, nota de robustez e comparação com 1/N.
- O usuário escolhe uma, que vai para o IPS e para o simulador (RF-6) com estratégias de aporte.

## 7. Pontos em aberto
- Calibração das faixas padrão por rótulo e moeda (ADR, a partir da base histórica).
- Frequência base da otimização: mensal (padrão, mais robusta e rápida) vs. diária.
- Tratamento de custos de transação e IR no rebalanceamento dentro do grid (fase de tributação).
- Fonte de dados ajustados para ETFs americanos (provedor oficial gratuito vs. chave gratuita de provedor comercial vs. Yahoo opcional); ETFs brasileiros via COTAHIST (verificar ETF a ETF se reinvestem proventos).
