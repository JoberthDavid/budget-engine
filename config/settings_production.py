"""
Produção (Railway): os settings comuns mais HTTPS atrás do proxy, cookies
seguros, HSTS e as variáveis obrigatórias. É o padrão do wsgi/asgi;
manage.py continua em config.settings, então defina
DJANGO_SETTINGS_MODULE=config.settings_production no serviço para os
comandos (migrate, createsuperuser, shell).
"""

import os

from django.core.exceptions import ImproperlyConfigured

from config.settings import *  # noqa: F403
from config.settings import ALLOWED_HOSTS, env_list

DEBUG = False

_missing = [
    name
    for name in (
        "DJANGO_SECRET_KEY",
        "DJANGO_ALLOWED_HOSTS",
        "DATABASE_URL",
        "MANIFOLD_API_BASE_URL",
        "MANIFOLD_API_TOKEN",
        "MANIFOLD_JWKS_URL",
    )
    if not os.getenv(name)
]
if _missing:
    raise ImproperlyConfigured("Variáveis obrigatórias em produção ausentes: " + ", ".join(_missing))

# Verificação de saúde do Railway: host próprio e HTTP direto no container.
ALLOWED_HOSTS = [*ALLOWED_HOSTS, "healthcheck.railway.app"]

# O Railway termina o HTTPS e repassa o esquema original neste cabeçalho.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_REDIRECT_EXEMPT = [r"^health$"]
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True

# Formulários do admin quando o domínio público não é o host da requisição
# (domínio próprio na frente do Railway, por exemplo).
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

# Estáticos do admin com nomes com hash (collectstatic do build).
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Pré-carregar o HSTS no navegador é um compromisso à parte, fora do
# Django (hstspreload.org): não é exigido aqui.
SILENCED_SYSTEM_CHECKS = ["security.W021"]
