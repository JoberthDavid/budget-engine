"""Login integrado pelo Manifold e login com senha só para superusuário."""

import base64
import time
import uuid

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from django.contrib.auth import get_user_model

from accounts.models import ManifoldLogin
from security.jwks import jwks_client

pytestmark = pytest.mark.django_db
User = get_user_model()
KID = "teste"


@pytest.fixture
def key(settings, monkeypatch):
    settings.MANIFOLD_JWKS_URL = "http://manifold.test/.well-known/jwks.json"
    settings.MANIFOLD_ADMIN_AUDIENCE = "budget-engine-admin"
    settings.MANIFOLD_ADMIN_URL = "http://manifold.test/admin/"
    private_key = Ed25519PrivateKey.generate()
    raw = private_key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    jwk = {"kty": "OKP", "crv": "Ed25519", "alg": "EdDSA", "kid": KID,
           "x": base64.urlsafe_b64encode(raw).rstrip(b"=").decode()}  # fmt: skip
    monkeypatch.setattr(jwks_client, "get_key", lambda kid: jwk if kid == KID else (_ for _ in ()).throw(KeyError(kid)))
    yield private_key


def token(private_key, **changes):
    now = int(time.time())
    claims = {
        "iss": "manifold-api", "sub": "user:7", "aud": "budget-engine-admin", "scope": ["admin:login"],
        "iat": now, "exp": now + 60, "jti": str(uuid.uuid4()), "email": "Ana@Example.com",
        "given_name": "Ana", "family_name": "Lima", "app_admin": False,
    }  # fmt: skip
    claims.update(changes)
    return jwt.encode(claims, private_key, algorithm="EdDSA", headers={"kid": KID})


def test_login_creates_the_user_and_opens_the_admin(client, key):
    response = client.post("/admin/sso/", {"token": token(key)})

    assert response.status_code == 302 and response["Location"] == "/admin/"
    user = User.objects.get()
    assert (user.email, user.first_name, user.is_staff, user.is_superuser) == ("Ana@example.com", "Ana", True, False)
    assert not user.has_usable_password()
    assert client.get("/admin/").status_code == 200
    assert ManifoldLogin.objects.get().manifold_subject == "user:7"


def test_existing_user_is_updated_and_becomes_admin_when_the_manifold_says(client, key):
    User.objects.create_user(email="ana@example.com", password="x-senha-123")
    client.post("/admin/sso/", {"token": token(key, app_admin=True, family_name="Souza")})
    user = User.objects.get()
    assert (user.is_superuser, user.last_name) == (True, "Souza")
    assert user.has_usable_password()  # a senha que já existia continua


def test_token_is_single_use(client, key):
    value = token(key)
    assert client.post("/admin/sso/", {"token": value}).status_code == 302
    client.logout()
    response = client.post("/admin/sso/", {"token": value})
    assert response.status_code == 403 and "já foi usado" in response.content.decode()


@pytest.mark.parametrize(
    "changes, message",
    [
        ({"aud": "budget-engine"}, "audience diferente de 'budget-engine-admin'"),
        ({"scope": ["sicro:read"]}, "scope admin:login"),
        ({"sub": "service:3"}, "não é de um usuário"),
        ({"email": ""}, "e-mail"),
        ({"exp": int(time.time()) - 10}, "expirado"),
    ],
)
def test_invalid_tokens_are_refused(client, key, changes, message):
    response = client.post("/admin/sso/", {"token": token(key, **changes)})
    assert response.status_code == 403
    assert message in response.content.decode()
    assert not User.objects.exists()


def test_inactive_local_user_is_refused(client, key):
    User.objects.create_user(email="ana@example.com", is_active=False)
    assert client.post("/admin/sso/", {"token": token(key)}).status_code == 403


def test_get_is_not_allowed(client, key):
    assert client.get("/admin/sso/").status_code == 405


def test_password_login_only_for_superusers(client):
    User.objects.create_user(email="staff@example.com", password="senha-forte-123", is_staff=True)
    User.objects.create_superuser(email="root@example.com", password="senha-forte-123")

    page = client.get("/admin/login/")
    assert "Entrar pelo Manifold" in page.content.decode()

    refused = client.post("/admin/login/", {"username": "staff@example.com", "password": "senha-forte-123"})
    assert refused.status_code == 200 and "Entre pelo Manifold" in refused.content.decode()

    accepted = client.post("/admin/login/", {"username": "root@example.com", "password": "senha-forte-123"})
    assert accepted.status_code == 302
