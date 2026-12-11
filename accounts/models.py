"""
Usuários: o mesmo modelo do manifold-api (login pelo e-mail), para que o
login integrado ligue a pessoa do Manifold ao usuário daqui pelo e-mail.
"""

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.conf import settings
from django.contrib.auth.models import PermissionsMixin
from django.db import models


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("O usuário deve possuir um e-mail.")
        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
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
        return self.create_user(email=email, password=password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    email = models.EmailField(unique=True, verbose_name="e-mail")
    first_name = models.CharField(max_length=150, blank=True, verbose_name="nome")
    last_name = models.CharField(max_length=150, blank=True, verbose_name="sobrenome")
    is_staff = models.BooleanField(default=False, verbose_name="acesso administrativo")
    is_active = models.BooleanField(default=True, verbose_name="ativo")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="data de criação")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="data de atualização")

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    def __str__(self):
        return self.email


class ManifoldLogin(models.Model):
    """Cada login integrado aceito: o jti do token (uso único) e quem entrou."""

    jti = models.CharField(max_length=64, unique=True, verbose_name="identificador do token")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="manifold_logins", verbose_name="usuário")
    manifold_subject = models.CharField(max_length=100, verbose_name="usuário no Manifold")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="entrou em")

    class Meta:
        ordering = ("-created_at",)
        verbose_name = "login pelo Manifold"
        verbose_name_plural = "logins pelo Manifold"

    def __str__(self):
        return f"{self.user} ({self.created_at:%d/%m/%Y %H:%M})"
