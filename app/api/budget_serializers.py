from rest_framework import serializers

from bdi.models import BDI, BudgetBDI

from ner.api.serializers import NERCalculationResponseSerializer

from app.month_year import month_year
from app.models import (
    Budget,
    BudgetComposition,
    BudgetDomain,
    BudgetService,
    BudgetServiceGroup,
    Project,
)


# ============================================================
# PROJETOS
# ============================================================


class ProjectSerializer(serializers.ModelSerializer):
    # O modelo guarda a descrição no campo "name".
    description = serializers.CharField(
        source="name",
        max_length=200,
    )
    budget_count = serializers.SerializerMethodField()
    # Equipe dona (id no manifold-api); null = só o dono vê.
    team_id = serializers.IntegerField(min_value=1, required=False, allow_null=True)

    class Meta:
        model = Project
        fields = (
            "id",
            "code",
            "description",
            "team_id",
            "owner_user_id",
            "owner_email",
            "budget_count",
            "created_at",
            "updated_at",
        )
        read_only_fields = ("id", "owner_user_id", "owner_email", "created_at", "updated_at")
        # O código único por dono e por equipe é conferido na view
        # (_check_code), que sabe o dono; o validador automático do DRF
        # tornaria team_id obrigatório.
        validators = []

    def get_budget_count(self, project) -> int:
        annotated = getattr(project, "budget_count", None)
        if annotated is not None:
            return annotated
        return project.budgets.count()


# ============================================================
# ORÇAMENTOS
# ============================================================


class BudgetDomainSerializer(serializers.ModelSerializer):
    class Meta:
        model = BudgetDomain
        fields = ("id", "highway", "initial_km", "final_km", "snv")
        read_only_fields = ("id",)

    def validate(self, attrs):
        initial_km = attrs.get("initial_km")
        final_km = attrs.get("final_km")

        if (
            initial_km is not None
            and final_km is not None
            and final_km < initial_km
        ):
            raise serializers.ValidationError(
                {"final_km": "O km final não pode ser menor que o inicial."}
            )

        return attrs


class BudgetCompositionSerializer(serializers.ModelSerializer):
    # Opcional para compatibilidade com clientes antigos; o eng-app envia a unidade do catálogo.
    unit = serializers.CharField(max_length=50, required=False, allow_blank=True)
    budget_bdi_id = serializers.IntegerField(required=False, allow_null=True)
    fit_applies = serializers.BooleanField(required=False, write_only=True)

    def to_representation(self, instance):
        data = super().to_representation(instance)
        configuration = getattr(instance, "fit_configuration", None)
        data["fit_applies"] = configuration.applies if configuration is not None else False
        return data

    def create(self, validated_data):
        fit_applies = validated_data.pop("fit_applies", None)
        instance = super().create(validated_data)
        if fit_applies is not None:
            from fit.models import BudgetCompositionFit
            BudgetCompositionFit.objects.update_or_create(
                composition=instance, defaults={"applies": fit_applies}
            )
        return instance

    def update(self, instance, validated_data):
        fit_applies = validated_data.pop("fit_applies", None)
        instance = super().update(instance, validated_data)
        # Transportes importados seguem o BDI da composição que os originou.
        instance.transport_compositions.update(budget_bdi_id=instance.budget_bdi_id)
        if fit_applies is not None:
            from fit.models import BudgetCompositionFit
            BudgetCompositionFit.objects.update_or_create(
                composition=instance, defaults={"applies": fit_applies}
            )
        return instance

    class Meta:
        model = BudgetComposition
        fields = (
            "id",
            "label",
            "composition_id",
            "unit",
            "reference_base_date",
            "factor",
            "budget_bdi_id",
            "fit_applies",
            "transport_parent_id",
        )
        read_only_fields = ("id", "label", "transport_parent_id")

    def validate(self, attrs):
        """Uma composição tem uma só data-base de referência no orçamento.

        A data-base de referência escolhe a estrutura (quantidades e
        produção) da composição. Se cada serviço pudesse usar uma, a mesma
        composição teria custos diferentes no mesmo orçamento; os preços já
        são únicos pela data-base monetária do orçamento.
        """
        attrs = super().validate(attrs)

        instance = self.instance
        composition_id = attrs.get(
            "composition_id",
            instance.composition_id if instance else None,
        )
        reference_base_date = attrs.get(
            "reference_base_date",
            instance.reference_base_date if instance else None,
        )

        others = self.context["budget"].compositions.filter(
            composition_id=composition_id,
        )
        if instance is not None:
            others = others.exclude(pk=instance.pk)

        conflict = (
            others.exclude(reference_base_date=reference_base_date)
            .order_by("reference_base_date")
            .first()
        )

        if conflict is not None:
            existing = month_year(conflict.reference_base_date)
            raise serializers.ValidationError(
                {
                    "reference_base_date": [
                        f"A composição {composition_id} já está neste "
                        f"orçamento com data-base de referência {existing}. "
                        "Use a mesma data-base em todos os serviços."
                    ]
                }
            )

        return attrs

    def validate_budget_bdi_id(self, value):
        if value is None:
            return value

        budget = self.context["budget"]

        if not budget.budget_bdis.filter(pk=value).exists():
            raise serializers.ValidationError(
                "O BDI informado não pertence a este orçamento."
            )

        return value


class BudgetServiceGroupSerializer(serializers.ModelSerializer):
    """Grupo de serviços (UC-12): código único no orçamento."""

    class Meta:
        model = BudgetServiceGroup
        fields = ("id", "code", "description", "position")
        read_only_fields = ("id",)
        validators = []

    def validate_code(self, value):
        value = value.strip()
        budget = self.context["budget"]
        others = budget.service_groups.filter(code=value)
        if self.instance is not None:
            others = others.exclude(pk=self.instance.pk)
        if others.exists():
            raise serializers.ValidationError(f"Já há um grupo {value} neste orçamento.")
        return value


class BudgetServiceSerializer(serializers.ModelSerializer):
    compositions = BudgetCompositionSerializer(
        many=True,
        read_only=True,
    )
    # Grupo do serviço (UC-12); null = sem grupo.
    group_id = serializers.IntegerField(required=False, allow_null=True)

    class Meta:
        model = BudgetService
        fields = (
            "id",
            "label",
            "code",
            "description",
            "unit",
            "quantity",
            "group_id",
            "generated_transport_code",
            "compositions",
        )
        read_only_fields = ("id", "label", "generated_transport_code", "compositions")

    def validate_quantity(self, value):
        """UC-12: com as quantidades vindas dos planos, não se digita quantidade."""
        budget = self.context.get("budget") or getattr(self.instance, "budget", None)
        if budget is None or budget.quantity_source != Budget.QuantitySource.WORK_PLANS:
            return value
        current = self.instance.quantity if self.instance is not None else 0
        if value != current:
            raise serializers.ValidationError(
                "A quantidade deste orçamento é a soma dos planos de trabalho: altere-a nos planos."
            )
        return value

    def validate_group_id(self, value):
        if value is None:
            return value
        budget = self.context.get("budget") or getattr(self.instance, "budget", None)
        if budget is None or not budget.service_groups.filter(pk=value).exists():
            raise serializers.ValidationError("O grupo informado não pertence a este orçamento.")
        return value


# Campos que definem a base de preços: mudá-los muda todos os valores.
PRICE_BASE_FIELDS = (
    "source_file_uf",
    "methodology",
    "type_system",
    "monetary_base_date",
)

# Transições de status pelo PATCH. Finalizar e reabrir são feitos por
# budgets/<id>/finalization (13, passo 3): copiam e apagam os dados do
# SICRO usados e o resultado guardado.
STATUS_TRANSITIONS = {
    Budget.Status.DRAFT: {Budget.Status.ACTIVE},
    Budget.Status.ACTIVE: {Budget.Status.DRAFT},
    Budget.Status.FINALIZED: set(),
}


class BudgetSerializer(serializers.ModelSerializer):
    project_id = serializers.IntegerField(read_only=True)
    domains = BudgetDomainSerializer(
        source="budget_domains",
        many=True,
        required=False,
    )

    class Meta:
        model = Budget
        fields = (
            "id",
            "project_id",
            "description",
            "source_file_uf",
            "methodology",
            "type_system",
            "monetary_base_date",
            "status",
            "quantity_source",
            "site_latitude",
            "site_longitude",
            "domains",
            "created_at",
            "updated_at",
        )
        # O ponto do canteiro muda pelas telas do canteiro, dos asfálticos e do NER (app.site).
        read_only_fields = ("id", "project_id", "site_latitude", "site_longitude", "created_at", "updated_at")

    def validate_source_file_uf(self, value):
        value = value.strip().upper()

        if len(value) != 2 or not value.isalpha():
            raise serializers.ValidationError(
                "Informe a UF com duas letras."
            )

        return value

    def validate_status(self, value):
        if self.instance is None:
            if value != Budget.Status.DRAFT:
                raise serializers.ValidationError(
                    "Um orçamento novo começa como rascunho (DRAFT)."
                )
            return value

        current = self.instance.status

        if value == Budget.Status.FINALIZED and current != value:
            raise serializers.ValidationError(
                "Finalize pelo budgets/<id>/finalization: a finalização copia os dados do SICRO usados."
            )

        if value != current and value not in STATUS_TRANSITIONS[current]:
            raise serializers.ValidationError(
                f"Transição de status não permitida: {current} → {value}."
            )

        return value

    def validate(self, attrs):
        budget = self.instance

        if budget is not None and budget.status == Budget.Status.ACTIVE:
            changed = [
                field
                for field in PRICE_BASE_FIELDS
                if field in attrs and attrs[field] != getattr(budget, field)
            ]

            if changed:
                raise serializers.ValidationError(
                    {
                        field: (
                            "Não pode mudar com o orçamento ativo. "
                            "Volte-o para rascunho antes."
                        )
                        for field in changed
                    }
                )

        return attrs

    def create(self, validated_data):
        domains = validated_data.pop("budget_domains", [])
        budget = Budget.objects.create(**validated_data)
        self._replace_domains(budget, domains)
        return budget

    def update(self, instance, validated_data):
        domains = validated_data.pop("budget_domains", None)

        for field, value in validated_data.items():
            setattr(instance, field, value)

        instance.save()

        # UC-12: passando a somar os planos, as quantidades já mudam.
        if instance.quantity_source == Budget.QuantitySource.WORK_PLANS:
            from work_plans.application import sync_budget_quantities

            sync_budget_quantities(instance)

        # A lista de trechos, quando enviada, substitui a anterior.
        if domains is not None:
            self._replace_domains(instance, domains)

        return instance

    @staticmethod
    def _replace_domains(budget, domains):
        budget.budget_domains.all().delete()

        BudgetDomain.objects.bulk_create(
            BudgetDomain(budget=budget, **domain)
            for domain in domains
        )


# ============================================================
# BDIS DO ORÇAMENTO
# ============================================================


class BudgetBDISerializer(serializers.ModelSerializer):
    """
    Vínculo de um BDI cadastrado com o orçamento. O id do vínculo é
    o que as composições usam em budget_bdi_id.
    """

    bdi_id = serializers.PrimaryKeyRelatedField(
        source="bdi",
        queryset=BDI.objects.all(),
        error_messages={
            "does_not_exist": "BDI {pk_value} não encontrado.",
        },
    )
    bdi_name = serializers.CharField(source="bdi.name", read_only=True)
    bdi_slug = serializers.CharField(source="bdi.slug", read_only=True)
    composition_count = serializers.SerializerMethodField()
    # BDI sobre o custo direto (%), o mesmo que o cálculo do orçamento usa;
    # None quando as parcelas não fecham um resultado válido.
    bdi_percent = serializers.SerializerMethodField()

    class Meta:
        model = BudgetBDI
        fields = (
            "id",
            "bdi_id",
            "bdi_name",
            "bdi_slug",
            "bdi_percent",
            "composition_count",
            "created_at",
        )
        read_only_fields = ("id", "created_at")

    def get_composition_count(self, obj) -> int:
        return obj.compositions.count()

    def get_bdi_percent(self, obj) -> str | None:
        from bdi.services.bdi_calculation import BDICalculationError, calculate_bdi

        try:
            return str(calculate_bdi(obj.bdi.quotas.all()).bdi_over_cd)
        except BDICalculationError:
            return None

    def validate_bdi_id(self, value):
        budget = self.context["budget"]

        if budget.budget_bdis.filter(bdi=value).exists():
            raise serializers.ValidationError(
                "Este BDI já está vinculado ao orçamento."
            )

        return value


class BudgetDetailSerializer(BudgetSerializer):
    services = BudgetServiceSerializer(many=True, read_only=True)
    service_groups = BudgetServiceGroupSerializer(many=True, read_only=True)
    bdis = BudgetBDISerializer(
        source="budget_bdis",
        many=True,
        read_only=True,
    )

    # Resumo do NER vinculado (detalhes em GET budgets/<id>/ner).
    ner = serializers.SerializerMethodField()
    # 13, passo 3: data, autor e totais da finalização (null se não finalizado).
    finalization = serializers.SerializerMethodField()

    class Meta(BudgetSerializer.Meta):
        fields = BudgetSerializer.Meta.fields + ("services", "service_groups", "bdis", "ner", "finalization")

    def get_finalization(self, budget):
        from input_values.finalization import stored, summary

        return summary(stored(budget))

    def get_ner(self, budget):
        workload = getattr(budget, "mowing_workload", None)

        if workload is None:
            return None

        calculation = workload.calculation

        return {
            "calculation_id": calculation.pk,
            "ner": calculation.ner,
            "location_name": workload.location.name,
            # Snapshot integral do cálculo, incluindo ponto, parâmetros e
            # estações efetivamente utilizadas. A tela não precisa recalcular.
            "calculation": NERCalculationResponseSerializer(calculation).data,
        }
