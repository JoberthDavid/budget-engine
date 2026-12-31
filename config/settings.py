import os
import sys
import tempfile
from pathlib import Path

import dj_database_url
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "development-only-secret-key")
DEBUG = os.getenv("DJANGO_DEBUG", "false").lower() == "true"
def env_list(name: str, default: str = "") -> list[str]:
    """Variável com valores separados por vírgula."""
    return [value.strip() for value in os.getenv(name, default).split(",") if value.strip()]


ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "django.template.context_processors.static",
            ],
        },
    },
]

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "accounts.apps.AccountsConfig",
    "app.apps.BudgetApiConfig",
    "occurrences.apps.OccurrencesConfig",
    "quotations.apps.QuotationsConfig",
    "bdi.apps.BdiConfig",
    "ner.apps.NerConfig",
    "transports.apps.TransportsConfig",
    "asphalt.apps.AsphaltConfig",
    "anp.apps.AnpConfig",
    "mobilization.apps.MobilizationConfig",
    "local_administration.apps.LocalAdministrationConfig",
    "fit.apps.FitConfig",
    "work_plans.apps.WorkPlansConfig",
    "input_values.apps.InputValuesConfig",
    "own_items.apps.OwnItemsConfig",
    "reports.apps.ReportsConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

# Medição de desempenho (config/perf_timing.py): mede as requisições que o
# manifold marca (X-Perf: 1) quando a medição está ligada no admin dele; as
# outras só passam. PERF_ENABLED=True força medir tudo. Os números vão no
# Server-Timing, que o manifold guarda. Para remover: apagar estas linhas
# e o arquivo.
MIDDLEWARE.insert(0, "config.perf_timing.PerfTimingMiddleware")


CORS_ALLOWED_ORIGINS = env_list("DJANGO_CORS_ALLOWED_ORIGINS", "http://localhost:4200")

# Usuário do admin com login por e-mail, como no manifold-api.
AUTH_USER_MODEL = "accounts.User"

# Sem DATABASE_URL, SQLite na raiz do projeto (desenvolvimento). Em
# produção, o Postgres do Railway (DATABASE_URL=${{Postgres.DATABASE_URL}}).
DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600,
        conn_health_checks=True,
    ),
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.AllowAny"],
    "UNAUTHENTICATED_USER": None,
    "EXCEPTION_HANDLER": "app.api.exceptions.api_exception_handler",
    "COERCE_DECIMAL_TO_STRING": True,
}

# Manifold JWT authentication
MANIFOLD_JWKS_URL = os.getenv("MANIFOLD_JWKS_URL", "")
MANIFOLD_JWT_ISSUER = os.getenv(
    "MANIFOLD_JWT_ISSUER",
    "manifold-api",
)
MANIFOLD_JWT_AUDIENCE = os.getenv(
    "MANIFOLD_JWT_AUDIENCE",
    "budget-engine",
)

LANGUAGE_CODE = "pt-br"
TIME_ZONE = "America/Sao_Paulo"
USE_I18N = True
USE_TZ = True

# Cache dos insumos valorizados por composição (curva ABC de insumos).
# Os dados de uma data-base do pricebook não mudam; o prazo cobre recargas
# e mudanças de regra no composition-engine. 0 desliga o cache.
ABC_INPUTS_CACHE_TTL_DAYS = int(os.getenv("ABC_INPUTS_CACHE_TTL_DAYS", "30"))

# Logs no stdout (o Railway guarda o que sai no console). Sem isto, com
# DEBUG=False o Django não mostra os erros 500 em lugar nenhum.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "simples": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "simples"},
    },
    "root": {"handlers": ["console"], "level": os.getenv("LOG_LEVEL", "INFO")},
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
    },
}


# Fundo do OpenStreetMap nos mapas do relatório XLSX (reports.osm_tiles):
# o servidor baixa os tiles na hora de gerar a planilha. Desligado nos testes
# (sem rede); sem rede em produção, o mapa sai como esquema.
TESTING = len(sys.argv) > 1 and sys.argv[1] == "test"
REPORT_MAP_TILES = os.getenv("REPORT_MAP_TILES", "false" if TESTING else "true").lower() == "true"
REPORT_MAP_TILE_URL = os.getenv("REPORT_MAP_TILE_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
REPORT_MAP_TILE_CACHE = os.getenv("REPORT_MAP_TILE_CACHE", os.path.join(tempfile.gettempdir(), "osm-tiles"))
