# Canteiro de obras — modelo lógico

## Ownership

`Canteiro` belongs to the budget domain. `CanteiroInstallation` stores quantities adopted by a budget and snapshots of reference values used for physical calculations. Installation and container records are owned by pricebook-engine; the numeric catalog ID is a remote reference, not a cross-database foreign key.

```mermaid
erDiagram
  Budget ||--|| Canteiro : enquadra
  Canteiro ||--o{ CanteiroInstallation : dimensiona
  CanteiroInstallation }o..|| PricebookInstallationReference : "remote id"
```

## Canteiro

| Field / property | Meaning |
|---|---|
| `budget` | One-to-one link to the budget |
| `nature` | Nature of the work; first supported value is road maintenance |
| `manual_segment_length_km` | Fallback input only when SNV domains do not provide extension |
| `covered_land_ratio` | Fixed 0.50 for road maintenance, shown for audit |
| `feat` | Fixed 0.03 for road maintenance |
| `k2` | Fixed 1.11 for road maintenance |
| `segment_length_km` | Property: sum of final_km - initial_km from complete budget domains; otherwise manual fallback |
| `manual_cp` | Cp informed by the user; null = segment_length_km / 100 |
| `cp` | Property: manual_cp or segment_length_km / 100; values can be below or above 1 |
| `duration_months` | Property reading budget schedule duration; not copied into Canteiro |
| `covered_area_m2` | Property summing installation quantity × unit area |
| `land_area_m2` | Property covered_area_m2 / covered_land_ratio |

The stored schedule may be absent. In that case duration_months is null and the UI should direct the user to configure the budget schedule. Work-plan aggregated schedules should be supported through the same aggregate schedule contract.

## CanteiroInstallation

Each reference row is unique in a canteiro. The editable property is quantity. Catalog ID, installation label, container code, description, unit area, and position are fixed reference snapshots. total_area_m2 is derived.

## Composição do canteiro (Equação 16)

Manual de Custos de Infraestrutura de Transportes, Vol. 06, 3.6.4 (canteiro de obras do padrão móvel, conservação rodoviária exclusivamente em contêiner):

    CCR = [P/n × (k2 × Σ QCi × CCi) + AT × FEAT × CMCC] × Cp

- P: prazo da obra (meses), do cronograma do orçamento ou dos planos;
- n: vida útil do contêiner, `container_life_months` (120 = 10 anos);
- k2 = 1,11; FEAT = 3%; AT = AC / 0,5;
- Cp: o informado na tela (`manual_cp`) ou, sem ele, extensão / 100 km (`cp_source` = `MANUAL` ou `EXTENSION`);
- QCi e CCi: quantidade e preço SICRO de cada contêiner (o preço vem do cálculo do orçamento, com as substituições de insumo);
- CMCC: Custo Médio da Construção Civil por m² da UF, digitado na tela (`cmcc`, com `cmcc_source`).

`POST /budgets/{budget_id}/canteiro/composition` (`app/canteiro_composition.py`, modelo `CanteiroComposition`) cria ou atualiza a composição própria "Canteiro de obras de conservação rodoviária (contêiner)": unidade un, produção 1, então o custo unitário é o CCR. Itens:

- um material SICRO por tipo de contêiner, quantidade P/n × k2 × Cp × Σ QCi;
- o item próprio "Custo Médio da Construção Civil - CMCC (UF) - terreno do canteiro" (material, m²), quantidade AT × FEAT × Cp, com o preço do CMCC no projeto (data = data-base do orçamento, sem reajuste).

Na primeira vez a composição entra num serviço novo `CAN` (quantidade 1, un) com fator 1, o BDI do orçamento quando há um só e, havendo planos de trabalho, medição direta de 1 no primeiro plano independente. Criar de novo refaz os itens e o preço do CMCC; fator, BDI e quantidades ficam como o usuário deixou. Sem prazo, sem Cp, sem instalação com quantidade ou sem CMCC: 400 com o que falta (o GET traz a lista em `composition.missing`). Orçamento finalizado: 409.

Conferência: a planilha do DNIT da BR-060/GO (abr/26; P = 24, Cp informado = 2,265, CMCC = 2.016,41) dá CCC = 493.899,74; `app/tests/test_canteiro_composition.py` reproduz esse valor.

## API

- GET /budgets/{budget_id}/canteiro
- PUT /budgets/{budget_id}/canteiro

Writes are rejected for finalized budgets. Endpoints require existing budget read/update scopes. The PUT body carries, per installation, `catalog_installation_id` and `quantity`; any other field sent is ignored. On every PUT the budget-engine reads the active catalog from pricebook-engine (`listar-instalacoes-canteiro` through the manifold, with the service token) and takes code, name, container, unit area and position from it. Rules:

- an ID in the active catalog is saved with the catalog data;
- an ID no longer in the catalog but already saved in this canteiro keeps its saved snapshot (only the quantity changes); with quantity 0 it is dropped;
- any other ID is rejected with 400;
- a repeated ID is rejected with 400;
- pricebook-engine unreachable or out of contract: 502, nothing saved.

The segment length comes from the budget domains (absolute value of final − initial km) when they have both km; otherwise from `manual_segment_length_km`. `segment_length_source` says which (`SNV`, `MANUAL` or null).
