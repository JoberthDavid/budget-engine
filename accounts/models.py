"""
Usuário do admin com login por e-mail, igual ao app accounts do
manifold-api (sem as sessões da API e o código por e-mail, que ficam no
manifold: a API deste serviço é acessada com o JWT do manifold).
"""

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.db import models


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("O usuário deve possuir um e-mail.")

        email = self.normalize_email(email)

        user = self.model(
            email=email,
            **extra_fields,
        )

        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()

        user.save(using=self._db)

        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superusuário deve possuir is_staff=True.")

        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superusuário deve possuir is_superuser=True.")

        return self.create_user(
            email=email,
            password=password,
            **extra_fields,
        )


class User(AbstractBaseUser, PermissionsMixin):
    email = models.EmailField(
        unique=True,
        verbose_name="e-mail",
    )

    first_name = models.CharField(
        max_length=150,
        blank=True,
        verbose_name="nome",
    )

    last_name = models.CharField(
        max_length=150,
        blank=True,
        verbose_name="sobrenome",
    )

    is_staff = models.BooleanField(
        default=False,
        verbose_name="acesso administrativo",
    )

    is_active = models.BooleanField(
        default=True,
        verbose_name="ativo",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
        verbose_name="data de criação",
    )

    updated_at = models.DateTimeField(
        auto_now=True,
        verbose_name="data de atualização",
    )

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        verbose_name = "usuário"
        verbose_name_plural = "usuários"

    def __str__(self):
        return self.email
