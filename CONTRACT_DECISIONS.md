# Decisões do contrato — POST /budgets/calculate

1. Cálculo oficial e autoritativo no `budget-api`.
2. Angular realiza apenas pré-visualizações locais.
3. O backend recalcula e valida o resultado oficial.
4. `reference_base_date` fica em `CompositionItemInput`.
5. `monetary_base_date` fica no Budget.
6. Resultados calculados não são aceitos como entrada.
7. O endpoint calcula, mas não persiste e não finaliza.
8. `ValidationIssue` representa problemas de dados do orçamento.
9. `400` representa erro estrutural do contrato HTTP.
10. `calculation_id` identifica a execução do cálculo e é distinto de `budget_id`.
11. Overrides ainda precisam de fechamento detalhado antes da implementação.
12. O BDI é calculado no budget-engine (`bdi/services/bdi_calculation.py`), com a mesma fórmula que a tela de BDI usava. `GET /bdi/{id}` devolve o resultado em `result`; `POST /bdi/calculate` calcula sem gravar.
13. Cada composição do pedido informa o seu `budget_bdi_id`. O cálculo lê as parcelas atuais desse vínculo, que precisa ser do mesmo orçamento (`budget_id`). Vínculo inválido gera a issue CRITICAL `BDI_CALCULATION_ERROR`.
14. O preço com BDI é `total_cost × pv_over_cd`, arredondado em centavos por composição. O serviço e o orçamento somam esses preços (`total_price`); `total_bdi` é `total_price - total_cost`.
15. Composição sem BDI tem preço igual ao custo e gera a issue WARNING `COMPOSITION_WITHOUT_BDI`. Esta issue não impede o cálculo.
16. A curva ABC das composições (`GET /budgets/{id}/abc/compositions`) calcula o orçamento gravado com o mesmo caso de uso do cálculo. Ela agrupa pela composição, o que é possível porque uma composição tem uma só data-base de referência no orçamento. A ordem é pelo custo direto total; no empate, pelo código. A participação usa o custo direto, e o preço com BDI vem junto, como informação.
17. Classes da curva: o item que cruza um limite fica na classe desse limite (classe pelo acumulado antes do item: `< A` → A, `< B` → B, senão C). Os limites padrão são 80/95, mudáveis por `a_limit` e `b_limit`. Com issue CRITICAL não há curva (`curve: null`); as issues vêm na resposta.
18. O cronograma físico-financeiro (`/budgets/{id}/schedule`) grava só o prazo em meses, o mês de início e o percentual de cada serviço por mês. Os valores em reais não são gravados: saem do cálculo do orçamento, sobre o preço com BDI de cada serviço. Cada mês é arredondado em centavos e o último mês com percentual recebe a diferença, para que a soma bata com o preço do serviço.
19. Os percentuais de um serviço somam 100 % (folga de 0,01 %). Serviço sem distribuição gravada (por exemplo, incluído depois do cronograma, ou após mudar o prazo) usa a distribuição uniforme.
20. A curva ABC dos insumos (`/budgets/{id}/abc/inputs`) explode e valoriza cada composição distinta do orçamento no composition-engine (`valorizar-insumos-composicao`), uma vez por composição e data-base, em até 4 chamadas simultâneas. A quantidade de cada insumo no orçamento é a quantidade por unidade da composição × quantidade do serviço × fator. Equipamento soma horas produtivas e improdutivas, cada uma com o seu custo horário (CHP e CHI).
21. Há uma curva por grupo (MA, MO, EQ), sobre o custo direto, com a mesma regra de classes das composições. O FIC incide sobre o custo de execução de cada composição e não pertence a um insumo: vem em `fic_cost`, para conciliar `inputs_cost + fic_cost + rounding = compositions_cost`. Sem `group`, a resposta traz os três grupos, para que as três abas usem uma só explosão.
22. A valorização de cada composição (insumos por unidade) fica em cache na tabela `composition_inputs_cache`. A chave é a composição no seu contexto: UF, metodologia, sistema, data-base monetária, código e data-base de referência. A quantidade no orçamento não entra na chave, então a mesma linha serve a qualquer orçamento, e mudar quantidades ou fatores refaz só a soma. Só o que falta vai ao composition-engine; erros não são gravados.
23. O cache vale por `ABC_INPUTS_CACHE_TTL_DAYS` (padrão 30; 0 desliga). Os dados de uma data-base do pricebook não mudam: o prazo cobre recargas e mudanças de regra no composition-engine. `refresh=true` recalcula tudo e regrava; `manage.py limpar_cache_insumos` apaga o cache (filtros `--uf`, `--data-base`, `--composicao`, `--expirados`). A resposta informa `cache.hits`, `cache.misses` e `cache.refreshed`.
