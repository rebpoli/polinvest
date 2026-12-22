# ADR 0003: Provedores do painel "Mercado hoje"

- **Status:** aceita
- **Data:** 2026-12-21
- **Tipo:** dados

## Contexto
O painel lateral (RF-13) mostra indicadores do dia. Não existe uma fonte oficial e gratuita que cubra
tudo (IBOV, S&P 500, futuros, câmbio, cripto, juros). Testes em 21/12/2026 estão em
`docs/04-base-de-dados.md` §2.1.

## Decisão
| Indicadores | Provedor | Observação |
|---|---|---|
| USD/BRL, EUR/BRL, BTC/BRL | AwesomeAPI | último valor + histórico diário de 30 dias |
| BTC/USD | Kraken (API pública) | variação desde 00:00 UTC; Binance bloqueia algumas regiões |
| CDI, Selic meta, IPCA 12 m | Banco Central (SGS) | consulta por intervalo até hoje, porque a série 432 vem preenchida com datas futuras |
| IBOV, S&P 500, Nasdaq, DXY, ouro, ES, Treasury 10a | Yahoo, **opcional, ligado por padrão desde 12/2026** | o usuário desliga no painel; termos de uso restritivos, API não oficial |

- Variação diária no Yahoo vem de `range=1d` (`chartPreviousClose`), não da série de 1 mês: a série
  contínua de futuros mistura contratos na rolagem (observado no ES em dez/2026: +2,46% falso contra
  +0,28% real).
- Taxas mostram variação em **pontos percentuais**; preços, em %.
- Cotações acima de 30 min marcadas como "atrasado".
- Nada do painel entra na base histórica (cache efêmero).

## Consequências
- Sem o Yahoo, IBOV e S&P 500 aparecem como "provedor opcional desativado". Na F1/F2 avaliar fontes
  abertas para fechamentos diários (B3 para IBOV, Shiller/Treasury para EUA).

## Declaração de vínculos
Nenhum vínculo.
