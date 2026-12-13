from app.api.budget_permissions import _MethodScope


class HasQuotationListScope(_MethodScope):
    method_scopes = {
        "GET": "quotations:quotations:read",
        "POST": "quotations:quotations:create",
    }


class HasQuotationObjectScope(_MethodScope):
    method_scopes = {
        "GET": "quotations:quotations:read",
        "PATCH": "quotations:quotations:update",
        "DELETE": "quotations:quotations:delete",
    }


class HasBudgetQuotationScope(_MethodScope):
    """Vincular cotações é alterar o orçamento."""

    method_scopes = {
        "GET": "budgets:budgets:read",
        "POST": "budgets:budgets:update",
        "PATCH": "budgets:budgets:update",
        "DELETE": "budgets:budgets:update",
    }
