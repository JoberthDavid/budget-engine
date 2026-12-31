# Administração local — conservação rodoviária

Manual de Custos de Infraestrutura de Transportes, Volume 07 - Administração Local (DNIT, nov/2025), roteiro da Tabela A2. App `local_administration`; tabelas em `domain/reference.py`, contas em `domain/calculation.py`.

| Etapa | Regra |
|---|---|
| Parcela fixa | Tabela 6, por mês |
| Equipe de produção | Tabela 16 × coeficiente da Equação 1 (km de faixa ÷ 200), fracionado, mínimo 1 |
| Segurança do trabalho | Tabela 22, grau de risco 3, pelo total no pico (Equação 18). Acima de 500 funcionários o manual não define: a linha precisa ser ajustada |
| Controle tecnológico | serviço do orçamento associado a uma família das Tabelas 32 a 35 e 43 (Equação 14) ou 38 a 41 (Equação 15); equipe da Tabela 30 |
| Manejo florestal | Equação 16, com a produção horária informada |
| Manutenção do canteiro | Tabela 48, sem coeficiente |
| Custos diversos | 5% sobre a soma das demais parcelas (3.7) |

**km de faixa:** extensão × 2 + pista dupla × 2 + terceiras faixas, ou o total digitado. A extensão e o prazo são os do canteiro (domínios do SNV ou extensão manual; cronograma do orçamento ou dos planos).

**Mão de obra ordinária:** estimada pelas horas de mão de obra das composições (÷ 182,49 h ÷ prazo) ou digitada (média mensal, com o fator 1,33, ou já no pico). A estimativa fica abaixo do real: os operadores estão no custo horário dos equipamentos. Ela é refeita a cada criação da composição e não conta a própria administração local. O total é arredondado para cima antes de comparar com as faixas da Tabela 22.

**Alterações:** a quantidade mensal de qualquer linha muda com justificativa, e funções do manual fora da Tabela 6 (ex.: vigia) podem ser incluídas. A referência fica sempre visível.

**Códigos ausentes:** o manual indica códigos que tabelas antigas não têm (DF 01/2017: P9803, P9958, E9239 e E9131). A tela avisa e oferece equivalentes; no veículo que já inclui motorista, a linha do motorista sai do custo, mas a pessoa continua no total de funcionários. Também vale informar o valor em Valores de insumo.

## Composição

Unidade un, produção 1, para todo o prazo: mão de obra em meses, veículos em horas (182,49 h por mês, utilização 44 ÷ 182,49) e equipamentos do canteiro em horas produtivas. Os 5% vão no campo FIC da composição: como ela só tem mão de obra e equipamentos, o FIC incide sobre a soma das parcelas. Entra num serviço novo `ADM`, quantidade 1 e fator 1, como o canteiro. `composition.outdated` diz quando o dimensionamento mudou depois da última criação.

## API

- GET e PUT `/budgets/{id}/local-administration`
- POST `/budgets/{id}/local-administration/workforce`
- POST `/budgets/{id}/local-administration/composition`

Orçamento finalizado: 409. PUT, POST: escopo `budgets:budgets:update`.
