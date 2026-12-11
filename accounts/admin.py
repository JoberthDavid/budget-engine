"""
Admin dos usuários (mesmo modelo do Manifold) e o login do admin:
pelo Manifold para todos; com senha, só superusuário (acesso de
emergência, quando o Manifold está fora do ar).
"""

from django import forms
from django.contrib import admin
from django.contrib.admin.forms import AdminAuthenticationForm
from django.contrib.auth.admin import UserAdmin
from django.contrib.auth.forms import ReadOnlyPasswordHashField

from accounts.models import ManifoldLogin, User


class SuperuserOnlyLoginForm(AdminAuthenticationForm):
    """Login com senha só para superusuário; os demais entram pelo Manifold."""

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not user.is_superuser:
            raise forms.ValidationError(
                "Entre pelo Manifold (Abrir outro admin). O login com senha é só para superusuário.",
                code="use_manifold",
            )


admin.site.login_form = SuperuserOnlyLoginForm
admin.site.login_template = "admin/accounts/login.html"


class UserCreationForm(forms.ModelForm):
    password1 = forms.CharField(label="Senha", widget=forms.PasswordInput)
    password2 = forms.CharField(label="Confirmação de senha", widget=forms.PasswordInput)

    class Meta:
        model = User
        fields = ("email", "first_name", "last_name")

    def clean_password2(self):
        password1 = self.cleaned_data.get("password1")
        password2 = self.cleaned_data.get("password2")
        if password1 and password2 and password1 != password2:
            raise forms.ValidationError("As senhas não coincidem.")
        return password2

    def save(self, commit=True):
        user = super().save(commit=False)
        user.set_password(self.cleaned_data["password1"])
        if commit:
            user.save()
        return user


class UserChangeForm(forms.ModelForm):
    password = ReadOnlyPasswordHashField(
        label="Senha",
        help_text=(
            "Senhas armazenadas não podem ser exibidas. Usuários que entram pelo Manifold não têm senha aqui."
        ),
    )

    class Meta:
        model = User
        fields = (
            "email", "password", "first_name", "last_name", "is_active", "is_staff", "is_superuser", "groups",
            "user_permissions",
        )  # fmt: skip


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    add_form = UserCreationForm
    form = UserChangeForm
    model = User
    list_display = ("email", "first_name", "last_name", "is_active", "is_staff", "is_superuser", "last_login")
    list_filter = ("is_active", "is_staff", "is_superuser")
    ordering = ("email",)
    search_fields = ("email", "first_name", "last_name")
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Informações pessoais", {"fields": ("first_name", "last_name")}),
        ("Permissões", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Datas", {"fields": ("last_login", "created_at", "updated_at")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("email", "first_name", "last_name", "password1", "password2", "is_active", "is_staff"),
            },
        ),
    )
    readonly_fields = ("last_login", "created_at", "updated_at")


@admin.register(ManifoldLogin)
class ManifoldLoginAdmin(admin.ModelAdmin):
    list_display = ("user", "manifold_subject", "created_at")
    search_fields = ("user__email", "manifold_subject")
    list_select_related = ("user",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
