import os

from django.core.wsgi import get_wsgi_application


os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings_production")

application = get_wsgi_application()

# Chaves do manifold-api carregadas ao iniciar o worker, e não no meio da
# primeira cadeia de chamadas (security/jwks.py).
from security.jwks import warm_up_in_background  # noqa: E402

warm_up_in_background()
