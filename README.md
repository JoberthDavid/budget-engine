# Budget API

API Django REST Framework para cálculo oficial de orçamentos de engenharia.

## Contrato

- `POST /budgets/calculate` recalcula o orçamento e retorna `budget`, `issues` e `calculation_id`.
- `GET /health` retorna o estado do serviço.
- O endpoint de cálculo não persiste nem finaliza o orçamento.
- O `composition-engine` calcula as composições; esta API consolida o resultado.
- `400` representa erro estrutural da requisição. Problemas do cálculo são retornados em `issues`.

O contrato OpenAPI publicado está em [`openapi.yaml`](openapi.yaml) e deve acompanhar as alterações no payload implementado.

## Configuração

Instale as dependências com `python3 -m pip install -r requirements.txt`. Configure:

- `MANIFOLD_API_BASE_URL`: origem do manifold-api, por exemplo `http://127.0.0.1:8000`. O cálculo das composições passa pela operação `calcular-composicao` do gateway, porque o composition-engine só aceita o JWT interno do manifold.
- `MANIFOLD_API_TOKEN`: token de serviço do budget-engine, gerado pelo `scripts/configurar_ambiente_local.py` do manifold-api.
- `MANIFOLD_JWKS_URL` (e, se diferentes do padrão, `MANIFOLD_JWT_ISSUER` e `MANIFOLD_JWT_AUDIENCE`) para validar o JWT recebido.
- opcionalmente `DJANGO_SECRET_KEY`, `DJANGO_DEBUG` e `DJANGO_ALLOWED_HOSTS`
- opcionalmente `ABC_INPUTS_CACHE_TTL_DAYS`: por quantos dias vale o cache dos insumos valorizados por composição, usado na curva ABC de insumos (padrão 30; 0 desliga). Depois de recarregar uma data-base no pricebook, apague o cache com `python3 manage.py limpar_cache_insumos` (aceita `--uf`, `--data-base`, `--composicao` e `--expirados`).

## Usuários do admin

O admin usa o mesmo usuário do manifold-api: login por e-mail (app `accounts`, tela Accounts › Users). Crie o primeiro com `python3 manage.py createsuperuser`, que pede o e-mail. A API continua acessada com o JWT do manifold-api.

## Execução

Inicie localmente com `python3 manage.py runserver 127.0.0.1:8002` (a porta que o manifold-api espera).

Em produção (Railway), o `railway.json` roda o `collectstatic` no build, aplica as migrations no pré-deploy e sobe o gunicorn; o deploy só entra no ar depois que `GET /health` responde. O wsgi/asgi usa `config.settings_production` (HTTPS atrás do proxy, cookies seguros, HSTS), que exige `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DATABASE_URL` (Postgres), `MANIFOLD_API_BASE_URL`, `MANIFOLD_API_TOKEN` e `MANIFOLD_JWKS_URL`. Defina também `DJANGO_SETTINGS_MODULE=config.settings_production` no serviço, para que os comandos do `manage.py` usem os mesmos settings. Variáveis: `.env.example`. Passo a passo da estrutura toda: `docs/deploy.md` do manifold-api.

## Testes e lint

Instale as dependências de desenvolvimento com `python3 -m pip install -r requirements-dev.txt`.

- `ruff check .` roda o lint.
- `pytest` roda os testes unitários. Os testes marcados com `@pytest.mark.integration` ficam de fora.
- `pytest -m integration` roda só os testes de integração, que dependem do composition-engine e do manifold-api.

O CI (`.github/workflows/ci.yml`) roda lint e testes unitários a cada push na `main` e em cada pull request. Os testes de integração rodam só sob demanda, pela aba Actions (Run workflow, marcando "Rodar também os testes de integração").

## Decisões

- O Angular pode calcular previews, mas o resultado oficial é recalculado pelo backend.
- `reference_base_date` pertence a cada item de composição; `monetary_base_date` pertence ao Budget.
- `unit_cost` e `total_cost` são somente saída.
- Snapshots e overrides são resolvidos pelo backend; a estrutura integral dos overrides ainda precisa ser fechada.
