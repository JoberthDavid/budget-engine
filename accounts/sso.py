"""
Login integrado pelo Manifold.

O admin do Manifold envia (POST) um JWT de uso único para /admin/sso/:
audience MANIFOLD_ADMIN_AUDIENCE, scope admin:login, válido por 60 s,
com e-mail, nome e app_admin. Conferido o token (assinatura pelo JWKS
do Manifold, issuer, audience, validade, jti ainda não usado), o usuário
é criado ou atualizado pelo e-mail e a sessão do admin é aberta.

Quem decide se a pessoa entra e se entra como superusuário é o Manifold
(acessos a aplicações, no usuário). Usuários criados aqui não têm senha:
só entram pelo Manifold.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.contrib.auth import login
from django.db import IntegrityError, transaction
from django.http import HttpResponse, HttpResponseNotAllowed
from django.shortcuts import redirect
from django.views.decorators.csrf import csrf_exempt
from jwt.exceptions import InvalidTokenError

from accounts.models import ManifoldLogin, User
from security.authentication import decode
from security.jwks import JWKSUnavailableError

logger = logging.getLogger(__name__)

SCOPE = "admin:login"


def reason(exc, audience):
    """O motivo da recusa, em texto (sem o token)."""
    import jwt

    if isinstance(exc, jwt.ExpiredSignatureError):
        return "expirado"
    if isinstance(exc, jwt.InvalidAudienceError):
        return f"audience diferente de {audience!r}"
    if isinstance(exc, jwt.InvalidIssuerError):
        return f"issuer diferente de {settings.MANIFOLD_JWT_ISSUER!r}"
    if isinstance(exc, jwt.InvalidSignatureError):
        return "assinatura não confere com as chaves do JWKS"
    if isinstance(exc, jwt.MissingRequiredClaimError):
        return f"falta a claim {exc.claim!r}"
    return str(exc) or exc.__class__.__name__
BACKEND = "django.contrib.auth.backends.ModelBackend"


class LoginRefused(Exception):
    pass


def _claims(token: str) -> dict:
    audience = settings.MANIFOLD_ADMIN_AUDIENCE
    try:
        claims = decode(token, audience=audience)
    except JWKSUnavailableError as exc:
        raise LoginRefused("não foi possível consultar as chaves do Manifold (MANIFOLD_JWKS_URL)") from exc
    except InvalidTokenError as exc:
        raise LoginRefused(f"token inválido: {reason(exc, audience)}") from exc
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject.startswith("user:") or subject == "user:":
        raise LoginRefused("o token não é de um usuário do Manifold")
    if SCOPE not in (claims.get("scope") or []):
        raise LoginRefused(f"o token não tem o scope {SCOPE}")
    if not isinstance(claims.get("email"), str) or "@" not in claims["email"]:
        raise LoginRefused("o token não traz o e-mail do usuário")
    return claims


def _user(claims: dict) -> User:
    email = User.objects.normalize_email(claims["email"]).strip()
    user = User.objects.filter(email__iexact=email).first()
    if user is None:
        user = User(email=email)
        user.set_unusable_password()
    if not user.is_active and user.pk:
        raise LoginRefused(f"o usuário {email} está desativado neste app")
    user.first_name = (claims.get("given_name") or user.first_name or "")[:150]
    user.last_name = (claims.get("family_name") or user.last_name or "")[:150]
    user.is_staff = True
    user.is_superuser = bool(claims.get("app_admin"))
    user.is_active = True
    user.save()
    return user


@csrf_exempt  # o próprio token (assinado, de uso único) prova a origem
def manifold_login(request):
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    try:
        claims = _claims(request.POST.get("token", ""))
        with transaction.atomic():
            user = _user(claims)
            ManifoldLogin.objects.create(jti=str(claims["jti"])[:64], user=user, manifold_subject=claims["sub"])
    except IntegrityError:
        logger.warning("login integrado recusado: token já usado")
        return _refused("este link de acesso já foi usado; abra o app de novo pelo Manifold")
    except LoginRefused as error:
        logger.warning("login integrado recusado: %s", error)
        return _refused(str(error))
    login(request, user, backend=BACKEND)
    logger.info("login integrado: %s (%s)", user.email, claims["sub"])
    return redirect("admin:index")


def _refused(message: str) -> HttpResponse:
    return HttpResponse(
        f"<h1>Acesso pelo Manifold recusado</h1><p>{message}.</p>"
        f'<p><a href="{settings.MANIFOLD_ADMIN_URL}">Voltar ao Manifold</a></p>',
        status=403,
    )
