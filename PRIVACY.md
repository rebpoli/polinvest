# Privacidade

O Polinvest roda no seu computador e **não coleta, não envia e não vende nenhum dado seu**. Não
há conta, cadastro, login, telemetria, estatística de uso nem anúncios.

## O que fica no seu computador

Carteiras, perfil, preferências, presets de gráfico e a base de dados histórica ficam numa pasta
local (`%LOCALAPPDATA%\polinvest` no Windows, `~/.local/share/polinvest` no Linux; o comando
`polinvest paths` mostra onde). Nada disso sai do computador.

## Com quem o app se conecta

Só para **baixar** dados públicos de mercado. Os pedidos não levam nenhuma informação sua (nem
carteira, nem perfil); como em qualquer acesso à internet, o servidor vê o endereço IP de quem
pede.

| Servidor | Para quê |
|---|---|
| GitHub (`github.com`) | base de dados pronta na primeira execução |
| Banco Central (`api.bcb.gov.br`) | juros, inflação, câmbio |
| B3 (`bvmf.bmfbovespa.com.br`, `sistemaswebb3-listados.b3.com.br`, `cotacao.b3.com.br`) | cotações históricas, índices, proventos, cotações do dia |
| ANBIMA (arquivos públicos em `s3-data-prd-use1-precos.s3.us-east-1.amazonaws.com`) | índices IMA, IRF-M, IDKA, IHFA |
| Tesouro Transparente (`www.tesourotransparente.gov.br`) | preços e taxas do Tesouro Direto |
| CVM (`dados.cvm.gov.br`, `web.cvm.gov.br`) | fundos: cotas, cadastro, lâminas, carteiras, regulamentos |
| AwesomeAPI (`economia.awesomeapi.com.br`), Kraken (`api.kraken.com`), Bitstamp (`www.bitstamp.net`) | câmbio e cripto do dia |
| Yahoo Finance (`query1.finance.yahoo.com`) | índices, ETFs e commodities dos EUA; pode ser desligado no app (botão **Yahoo**, na tela Status) |

Cada servidor tem a sua própria política de privacidade. O código que faz esses pedidos é aberto
e pode ser conferido neste repositório (`src/polinvest/data/sources/` e `src/polinvest/quotes/`).

## Contato

Dúvidas: [Issues](https://github.com/rebpoli/polinvest/issues).
