"""Usuário com login por e-mail e a tela de usuários do admin (como no manifold-api)."""

import pytest
from django.contrib.auth import authenticate, get_user_model
from django.urls import reverse

User = get_user_model()


@pytest.fixture(autouse=True)
def _test_settings(settings):
    settings.SECURE_SSL_REDIRECT = False
    # Sem o manifest do collectstatic (e sem S3) nos testes.
    settings.STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.mark.django_db
def test_user_logs_in_by_email():
    user = User.objects.create_user(email="Pessoa@Exemplo.com", password="senha-forte-123")
    assert User.USERNAME_FIELD == "email"
    assert user.email == "Pessoa@exemplo.com"  # domínio normalizado
    assert authenticate(email="Pessoa@exemplo.com", password="senha-forte-123") == user
    assert str(user) == "Pessoa@exemplo.com"
    assert User.objects.create_user(email="sem-senha@exemplo.com").has_usable_password() is False
    with pytest.raises(ValueError):
        User.objects.create_user(email="")


@pytest.mark.django_db
def test_superuser():
    admin = User.objects.create_superuser(email="admin@exemplo.com", password="senha-forte-123")
    assert admin.is_staff and admin.is_superuser and admin.is_active
    with pytest.raises(ValueError):
        User.objects.create_superuser(email="x@exemplo.com", password="x", is_staff=False)


@pytest.mark.django_db
def test_admin_users_screens(client):
    admin = User.objects.create_superuser(email="admin@exemplo.com", password="senha-forte-123")
    client.force_login(admin)

    assert client.get(reverse("admin:accounts_user_changelist")).status_code == 200
    assert client.get(reverse("admin:accounts_user_change", args=[admin.pk])).status_code == 200
    response = client.post(
        reverse("admin:accounts_user_add"),
        {
            "email": "novo@exemplo.com",
            "first_name": "Novo",
            "last_name": "Usuário",
            "password1": "senha-forte-123",
            "password2": "senha-forte-123",
            "is_active": "on",
        },
    )
    assert response.status_code == 302
    assert User.objects.get(email="novo@exemplo.com").check_password("senha-forte-123")

    response = client.post(
        reverse("admin:accounts_user_add"),
        {"email": "outro@exemplo.com", "password1": "a-senha-123", "password2": "outra-senha-123"},
    )
    assert response.status_code == 200
    assert "As senhas não coincidem." in response.content.decode()


@pytest.mark.django_db
def test_admin_login_page_asks_for_email(client):
    User.objects.create_superuser(email="admin@exemplo.com", password="senha-forte-123")
    response = client.post(
        reverse("admin:login"), {"username": "admin@exemplo.com", "password": "senha-forte-123", "next": "/admin/"}
    )
    assert response.status_code == 302
