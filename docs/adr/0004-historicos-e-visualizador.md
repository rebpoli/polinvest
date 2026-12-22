# ADR 0004: históricos completos dos indicadores e visualizador gráfico

- **Status:** aceita (21/12/2026)

## Contexto
O usuário quer clicar num indicador do painel "Mercado hoje" e ver a série completa, com interação (zoom, cursor com valores, períodos), candles, médias móveis e comparação com referências (CDI, IPCA + X%). Na tela Dados, quer comparar várias séries selecionadas, com base 100 no período exibido ou no início da série.

## Decisão
- **Fontes do histórico**, guardadas em cache na tabela `ohlc` da base local, com download incremental (só o que falta, com 7 dias de sobreposição):
  - Yahoo (opcional, ligado por padrão desde 12/2026, D-10): índices, futuros e câmbio com OHLC desde o início (S&P 500 desde 1928; Ibovespa desde 1993).
  - Bitstamp: BTC/USD diário desde 2011, API pública.
  - Banco Central (base local): PTAX, CDI acumulado, Selic meta, IPCA 12 meses (só fechamento).
- **Gráficos com pyqtgraph** (MIT), num componente compartilhado (`gui/plotkit.py`):
  - eixo em números comuns, também na escala log (marcas 1-2-5);
  - cursor com o valor de cada série;
  - barra de períodos 1M…Máx;
  - seletor de base: original, 100 no período, 100 na série;
  - ícones SVG próprios (`gui/icons.py`) e dicas explicativas em todos os botões.
- **Comparações** começam na primeira data em comum. Quando há referência brasileira (CDI, IPCA), começam em 07/1994, para não misturar moedas antigas e hiperinflação.
- **Séries derivadas** (ex.: `IPCA_6` = IPCA + 6% a.a.) ficam na mesma tabela de observações, com fonte `derivado`, e são recalculadas a cada atualização a partir das séries de origem.

## Consequências
- O visualizador funciona sem Yahoo para os indicadores do BCB e para o BTC. Os índices de bolsa exigem ativar o provedor opcional até a F1.3 (B3 oficial) e a F1.5 (fontes internacionais abertas).
- Séries contínuas de futuros (ES=F, GC=F) misturam contratos nas rolagens: há um aviso no rodapé.
- Médias móveis e tendência são descritivas: os textos de ajuda dizem que não são previsão.
