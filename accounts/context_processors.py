from django.conf import settings


def manifold(request):
    """Endereço do admin do Manifold, para o botão "Entrar pelo Manifold"."""
    return {"manifold_admin_url": settings.MANIFOLD_ADMIN_URL}
