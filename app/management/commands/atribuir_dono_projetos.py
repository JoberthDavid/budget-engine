"""Projetos sem dono passam a ser do usuário informado.

    python manage.py atribuir_dono_projetos --usuario-id 1 --email voce@exemplo.com

O id é o do usuário no manifold-api (admin › Usuários, ou o número em
user:<id>). Projetos que já têm dono não mudam.
"""

from django.core.management.base import BaseCommand

from app.models import Project


class Command(BaseCommand):
    help = "Atribui os projetos sem dono a um usuário do manifold-api."

    def add_arguments(self, parser):
        parser.add_argument("--usuario-id", type=int, required=True)
        parser.add_argument("--email", default="")

    def handle(self, *args, usuario_id, email, **options):
        updated = Project.objects.filter(owner_user_id__isnull=True).update(
            owner_user_id=usuario_id, owner_email=email
        )
        self.stdout.write(f"{updated} projeto(s) atribuído(s) ao usuário {usuario_id}.")
