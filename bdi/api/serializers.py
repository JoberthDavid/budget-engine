from rest_framework import serializers

from bdi.services.bdi_calculation import BDICalculationError, calculate_bdi

from bdi.models import BDI, BDIMethod


class BDIMethodResponseSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    method = serializers.CharField()


class BDIMethodCreateSerializer(serializers.Serializer):
    method = serializers.CharField(max_length=100)

    def validate_method(self, value):
        value = value.strip()

        if not value:
            raise serializers.ValidationError(
                "Informe o nome do método."
            )

        if BDIMethod.objects.filter(method__iexact=value).exists():
            raise serializers.ValidationError(
                "Já existe um método de BDI com este nome."
            )

        return value


class BDIQuotaResponseSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    group = serializers.CharField()
    description = serializers.CharField()
    percentage = serializers.DecimalField(
        max_digits=12,
        decimal_places=6,
    )
    variable = serializers.CharField()
    base = serializers.CharField()


class BDIQuotaResultSerializer(serializers.Serializer):
    id = serializers.IntegerField(allow_null=True)
    group = serializers.CharField()
    description = serializers.CharField()
    parameter = serializers.DecimalField(max_digits=None, decimal_places=None)
    pv_percent = serializers.DecimalField(max_digits=None, decimal_places=None)
    cd_percent = serializers.DecimalField(max_digits=None, decimal_places=None)


class BDIGroupResultSerializer(serializers.Serializer):
    group = serializers.CharField()
    pv_percent = serializers.DecimalField(max_digits=None, decimal_places=None)
    cd_percent = serializers.DecimalField(max_digits=None, decimal_places=None)


class BDIResultSerializer(serializers.Serializer):
    """Resultado do cálculo (bdi.services.bdi_calculation)."""

    pv_over_cd = serializers.DecimalField(max_digits=None, decimal_places=None)
    bdi_over_cd = serializers.DecimalField(max_digits=None, decimal_places=None)
    bdi_over_pv = serializers.DecimalField(max_digits=None, decimal_places=None)
    quotas = BDIQuotaResultSerializer(many=True)
    groups = BDIGroupResultSerializer(many=True)
    total_pv_percent = serializers.DecimalField(max_digits=None, decimal_places=None)
    total_cd_percent = serializers.DecimalField(max_digits=None, decimal_places=None)


def bdi_result_data(quotas):
    """(resultado, erro): o resultado serializado, ou None e a mensagem."""
    try:
        result = calculate_bdi(quotas)
    except BDICalculationError as exc:
        return None, str(exc)

    return BDIResultSerializer(result.as_dict()).data, None


class BDIResponseSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    slug = serializers.CharField()
    method = BDIMethodResponseSerializer()
    observation = serializers.CharField()
    quotas = BDIQuotaResponseSerializer(many=True)
    # Calculado das parcelas a cada leitura; null se elas não formam um BDI.
    result = serializers.SerializerMethodField()
    result_error = serializers.SerializerMethodField()

    def _result(self, bdi):
        cache = self.context.setdefault("_bdi_results", {})
        if bdi.pk not in cache:
            cache[bdi.pk] = bdi_result_data(bdi.quotas.all())
        return cache[bdi.pk]

    def get_result(self, bdi):
        return self._result(bdi)[0]

    def get_result_error(self, bdi):
        return self._result(bdi)[1]


class BDICalculateSerializer(serializers.Serializer):
    """Parcelas para calcular sem gravar (a tela de BDI, durante a edição)."""

    quotas = serializers.ListField(
        child=serializers.DictField(),
        allow_empty=False,
    )

    def validate_quotas(self, quotas):
        validated = []
        for quota in quotas:
            item = BDIQuotaCalculateItemSerializer(data=quota)
            item.is_valid(raise_exception=True)
            validated.append(item.validated_data)
        return validated


class BDIQuotaCalculateItemSerializer(serializers.Serializer):
    id = serializers.IntegerField(required=False, allow_null=True)
    group = serializers.CharField(max_length=100, allow_blank=True, required=False, default="")
    description = serializers.CharField(max_length=200)
    percentage = serializers.DecimalField(max_digits=12, decimal_places=6)


class BDIQuotaInputSerializer(serializers.Serializer):
    group = serializers.CharField(max_length=100)
    description = serializers.CharField(max_length=200)
    percentage = serializers.DecimalField(
        max_digits=12,
        decimal_places=6,
    )
    variable = serializers.CharField(max_length=100)
    base = serializers.ChoiceField(
        choices=("CD", "PV"),
    )


class BDIAggregateInputSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=150)
    slug = serializers.SlugField(max_length=150)
    method_id = serializers.IntegerField()
    observation = serializers.CharField(
        required=False,
        allow_blank=True,
        default="",
    )
    quotas = BDIQuotaInputSerializer(many=True)

    def validate_method_id(self, value):
        if not BDIMethod.objects.filter(id=value).exists():
            raise serializers.ValidationError(
                "Método de BDI não encontrado."
            )
        return value

    def validate_slug(self, value):
        queryset = BDI.objects.filter(slug=value)
        instance = self.context.get("instance")

        if instance:
            queryset = queryset.exclude(pk=instance.pk)

        if queryset.exists():
            raise serializers.ValidationError(
                "Já existe um BDI com este slug."
            )

        return value

    def validate_quotas(self, quotas):
        for quota in quotas:
            if quota["percentage"] < 0:
                raise serializers.ValidationError(
                    "O percentual da quota não pode ser negativo."
                )
        return quotas


class BDICreateSerializer(BDIAggregateInputSerializer):
    pass


class BDIUpdateSerializer(BDIAggregateInputSerializer):
    pass
