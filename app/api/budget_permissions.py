from security.access import check_access
from security.permissions import HasScope


class _MethodScope(HasScope):
    """Escolhe o escopo exigido pelo método HTTP e confere se o usuário vê
    o projeto apontado pela URL (security/access.py: 404 se não vê)."""

    method_scopes: dict[str, str] = {}

    def has_permission(self, request, view):
        allowed = self.has_required_scope(
            request,
            self.method_scopes.get(request.method),
        )
        if allowed:
            check_access(request, view)
        return allowed


class HasProjectListScope(_MethodScope):
    method_scopes = {
        "GET": "budgets:projects:read",
        "POST": "budgets:projects:create",
    }


class HasProjectObjectScope(_MethodScope):
    method_scopes = {
        "GET": "budgets:projects:read",
        "PUT": "budgets:projects:update",
        "PATCH": "budgets:projects:update",
        "DELETE": "budgets:projects:delete",
    }


class HasBudgetListScope(_MethodScope):
    method_scopes = {
        "GET": "budgets:budgets:read",
        "POST": "budgets:budgets:create",
    }


class HasBudgetObjectScope(_MethodScope):
    method_scopes = {
        "GET": "budgets:budgets:read",
        "PATCH": "budgets:budgets:update",
        "DELETE": "budgets:budgets:delete",
    }


class HasBudgetContentScope(_MethodScope):
    """Serviços e composições: alterá-los é alterar o orçamento."""

    method_scopes = {
        "POST": "budgets:budgets:update",
        "PATCH": "budgets:budgets:update",
        "DELETE": "budgets:budgets:update",
    }


class HasBudgetBDIScope(_MethodScope):
    """BDIs do orçamento: vincular ou desvincular altera o orçamento."""

    method_scopes = {
        "GET": "budgets:budgets:read",
        "POST": "budgets:budgets:update",
        "DELETE": "budgets:budgets:update",
    }


class HasBudgetCanteiroScope(_MethodScope):
    method_scopes = {
        "GET": "budgets:budgets:read",
        "PUT": "budgets:budgets:update",
        "POST": "budgets:budgets:update",
    }
