"""Regras dos itens próprios (UC-19): domínio, código e preço.

Domínio: o item é do usuário (team_id nulo) ou da equipe. O projeto
pessoal usa os itens do dono; o projeto de equipe, os da equipe.

Código: sugerido por tipo (PM-0001, PE-0001, PO-0001; PC- fica para as
composições próprias) e trocável. Nunca no padrão do SICRO, nunca um
código que o pricebook-engine tenha e nunca repetido no domínio.
"""

from __future__ import annotations

import re

from django.db.models import Q

PREFIXES = {"MA": "PM", "EQ": "PE", "MO": "PO", "CO": "PC"}

# Padrões do SICRO (pricebook-engine, structures/codes.py).
SICRO_PATTERNS = (
    re.compile(r"\d{7}"),
    re.compile(r"[EA]\d{4}"),
    re.compile(r"P\d{4}"),
    re.compile(r"M\d{4}"),
)
ALLOWED = re.compile(r"[A-Z0-9][A-Z0-9._/-]{0,19}")


def normalize_code(code: str) -> str:
    return (code or "").strip().upper()


def code_problem(code: str) -> str | None:
    """Motivo para recusar o formato do código, ou None."""
    if not ALLOWED.fullmatch(code):
        return "Use até 20 letras, números, ponto, hífen, barra ou sublinhado, começando por letra ou número."
    if any(pattern.fullmatch(code) for pattern in SICRO_PATTERNS):
        return "O código segue o padrão do SICRO e poderia colidir com uma tabela futura."
    return None


def domain_q(team_id: int | None, owner_user_id: int | None) -> Q:
    if team_id is not None:
        return Q(team_id=team_id)
    return Q(team_id__isnull=True, owner_user_id=owner_user_id)


def project_domain_q(project) -> Q:
    """Itens que o projeto pode usar."""
    return domain_q(project.team_id, project.owner_user_id)


def project_domain_q_for(item) -> Q:
    """Projetos que podem usar o item (filtro de Project)."""
    if item.team_id is not None:
        return Q(team_id=item.team_id)
    return Q(team_id__isnull=True, owner_user_id=item.owner_user_id)


def visible_q(principal) -> Q:
    """Itens que o usuário vê: os dele e os das equipes dele."""
    if principal.superuser:
        return Q()
    condition = Q(pk__in=[])
    if principal.user_id is not None:
        condition |= Q(team_id__isnull=True, owner_user_id=principal.user_id)
    if principal.teams:
        condition |= Q(team_id__in=sorted(principal.teams))
    return condition


def next_code(kind: str, existing: list[str]) -> str:
    """Próximo código livre do tipo: PM-0001, PM-0002…"""
    prefix = PREFIXES[kind]
    pattern = re.compile(rf"{prefix}-(\d+)")
    numbers = [int(match.group(1)) for code in existing if (match := pattern.fullmatch(code))]
    return f"{prefix}-{(max(numbers, default=0) + 1):04d}"
