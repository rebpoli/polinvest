# Política de conflito de interesses

O Polinvest existe para orientar carteiras **sem conflito de interesses**. Esta política vale para
mantenedores, contribuidores de código e, principalmente, para quem contribui com **metodologia,
dados, carteiras-modelo ou universo de ativos**.

## 1. O projeto não aceita
- Receita, patrocínio, doação condicionada ou qualquer benefício de emissores, gestoras, distribuidoras,
  corretoras, bancos ou plataformas de investimento que possa influenciar o que o software mostra.
- Links de afiliado, códigos de indicação, rankings pagos, "parceiros" ou destaque comercial de produtos.
- Telemetria ou coleta de dados do usuário para fins comerciais.

## 2. Declaração de vínculos
Quem propõe mudança que afete **o que é recomendado ao usuário** (metodologia, faixas de perfil,
carteiras-modelo, universo de ETFs, critérios de seleção, fontes de dados) deve declarar no PR:
- vínculo empregatício ou societário com instituição do mercado financeiro;
- remuneração ligada a produtos que a mudança possa favorecer;
- ou "nenhum vínculo".

Vínculo não impede contribuição: impede que a mesma pessoa aprove sozinha a mudança. Ela precisa da
revisão de um mantenedor sem vínculo.

## 3. Critérios objetivos
Toda inclusão ou exclusão de ativo do universo, e toda escolha metodológica, deve:
- seguir critérios públicos e mensuráveis (custo, liquidez, tracking error, histórico, robustez);
- ter registro em ADR (`docs/adr/`) com referências;
- ser reprodutível a partir dos dados e do código.

## 4. Violações
Mudanças aprovadas em desacordo com esta política são revertidas. Reincidência leva à remoção de
permissões no repositório.
