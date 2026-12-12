"""Pontos de que o deploy no Railway depende."""

import pytest


@pytest.mark.django_db
def test_health_without_token_or_https(client, settings):
    settings.SECURE_SSL_REDIRECT = True
    settings.SECURE_REDIRECT_EXEMPT = [r"^health$"]
    settings.ALLOWED_HOSTS = ["healthcheck.railway.app"]

    response = client.get("/health", HTTP_HOST="healthcheck.railway.app")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    # O resto continua indo para HTTPS.
    assert client.get("/admin/", HTTP_HOST="healthcheck.railway.app").status_code == 301
