# ADR 0001: Licença AGPL-3.0-or-later

- **Status:** aceita
- **Data:** 2026-12-21
- **Tipo:** arquitetura

## Contexto
O projeto existe para orientar carteiras sem conflito de interesses. O maior risco de captura é
alguém com interesse comercial (distribuidora, plataforma) pegar o código, alterá-lo em segredo para
favorecer produtos e oferecê-lo como serviço.

## Decisão
Licenciar sob **GNU AGPL-3.0-or-later**. Quem oferecer o software modificado como serviço em rede
precisa disponibilizar o código-fonte das modificações aos usuários.

## Alternativas consideradas
- **MIT / Apache-2.0:** mais adoção comercial, mas permitem forks fechados, justamente o risco a evitar.
- **GPL-3.0:** não cobre o uso como serviço em rede.

## Consequências
- Dependências precisam ser compatíveis: PySide6 (LGPL-3.0), httpx (BSD), platformdirs (MIT),
  skfolio/Riskfolio (BSD-3) e NumPy/pandas (BSD) são compatíveis.
- Empresas que não aceitam AGPL tendem a não reutilizar o código; isso é aceitável.

## Referências
- https://www.gnu.org/licenses/agpl-3.0.html

## Declaração de vínculos
Nenhum vínculo.
