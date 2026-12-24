# Imagem para a VPS (manifold-api/deploy/vps). O Railway não usa este
# arquivo: ele constrói pelo railway.json (Railpack).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Fonte com acentos para o mapa do NER no relatório (reports/ner_map.py).
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# O manifest dos estáticos (nomes com hash) só existe nos settings de
# produção, que exigem estas variáveis; no build bastam valores falsos.
RUN DJANGO_SETTINGS_MODULE=config.settings_production \
    DJANGO_SECRET_KEY=build DJANGO_ALLOWED_HOSTS=build \
    DATABASE_URL=sqlite:////tmp/build.sqlite3 \
    MANIFOLD_API_BASE_URL=build MANIFOLD_API_TOKEN=build MANIFOLD_JWKS_URL=build \
    python manage.py collectstatic --noinput

RUN useradd --create-home --uid 1000 app && chown -R app /app \
    && mkdir -p /var/cache/osm-tiles && chown app /var/cache/osm-tiles
# Cache dos tiles do OpenStreetMap dos mapas do relatório (reports/osm_tiles.py);
# no deploy, um volume guarda o cache entre as atualizações.
ENV REPORT_MAP_TILE_CACHE=/var/cache/osm-tiles
USER app

ENV DJANGO_SETTINGS_MODULE=config.settings_production

EXPOSE 8000
CMD ["gunicorn", "config.wsgi", "--bind", "0.0.0.0:8000", "--threads", "8", "--timeout", "120", "--access-logfile", "-"]
