import os
from pathlib import Path

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "development-only-secret-key")
DEBUG = os.getenv("DJANGO_DEBUG", "false").lower() == "true"
ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv(
        "DJANGO_ALLOWED_HOSTS",
        "localhost,127.0.0.1,testserver",
    ).split(",")
    if host.strip()
]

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
                "accounts.context_processors.manifold",
            ],
        },
    },
]

STATIC_URL = "static/"

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "corsheaders",
    "rest_framework",
    "accounts",
    "app.apps.BudgetApiConfig",
    "occurrences.apps.OccurrencesConfig",
    "quotations.apps.QuotationsConfig",
    "bdi.apps.BdiConfig",
    "ner.apps.NerConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

CORS_ALLOWED_ORIGINS = [
    "http://localhost:4200",
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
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

# Usuários com login pelo e-mail (mesmo modelo do manifold-api) e login
# integrado: o admin do Manifold abre este admin com um JWT de uso único
# (app accounts). MANIFOLD_ADMIN_AUDIENCE tem de ser igual à audience da
# aplicação cadastrada no Manifold.
AUTH_USER_MODEL = "accounts.User"
MANIFOLD_ADMIN_AUDIENCE = os.getenv("MANIFOLD_ADMIN_AUDIENCE", "budget-engine-admin")
MANIFOLD_ADMIN_URL = os.getenv("MANIFOLD_ADMIN_URL", "http://127.0.0.1:8000/admin/")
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