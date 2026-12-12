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
