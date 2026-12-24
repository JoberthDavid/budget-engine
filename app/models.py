from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models


class Project(models.Model):
    # Único por dono e, quando o projeto tem equipe, também na equipe (ver
    # Meta.constraints). Dois usuários sem relação podem usar o mesmo código.
    code = models.CharField(
        max_length=50,
    )

    # Descrição do projeto (exposta como "description" na API).
    name = models.CharField(
        max_length=200,
    )

    # Dono: usuário do manifold-api (id de user:<id> no JWT). Equipe
    # opcional (id da equipe no manifold-api): os membros também veem.
    owner_user_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)
    owner_email = models.CharField(max_length=254, blank=True, default="")
    team_id = models.PositiveIntegerField(null=True, blank=True, db_index=True)

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        db_table = "projects"
        constraints = [
            models.UniqueConstraint(
                fields=["owner_user_id", "code"],
                name="project_code_unique_per_owner",
            ),
            models.UniqueConstraint(
                fields=["team_id", "code"],
                condition=models.Q(team_id__isnull=False),
                name="project_code_unique_per_team",
            ),
        ]

    def __str__(self):
        return f"{self.code} - {self.name}"

    def save(self, *args, **kwargs):
        """Mudou a equipe ou o dono: os itens próprios gerados pelas telas
        (asfálticos, canteiro, mobilização) vão junto (own_items.relocate)."""
        previous = None
        if self.pk:
            previous = Project.objects.filter(pk=self.pk).values("team_id", "owner_user_id").first()
        super().save(*args, **kwargs)
        if previous and (previous["team_id"], previous["owner_user_id"]) != (self.team_id, self.owner_user_id):
            from own_items.relocate import relocate_for

            relocate_for(self)


class Budget(models.Model):

    class Methodology(models.TextChoices):
        SC = "SC", "SICRO"
        SN = "SN", "SINAPI"

    class TypeSystem(models.TextChoices):
        ON = "ON", "Onerado"
        DS = "DS", "Desonerado"
        NA = "NA", "Não aplicável"

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Rascunho"
        ACTIVE = "ACTIVE", "Ativo"
        FINALIZED = "FINALIZED", "Finalizado"

    class QuantitySource(models.TextChoices):
        # Quantidades digitadas no orçamento (como sempre foi).
        MANUAL = "MANUAL", "Digitadas no orçamento"
        # UC-12: a quantidade de cada serviço é a soma dos planos de trabalho.
        WORK_PLANS = "WORK_PLANS", "Soma dos planos de trabalho"

    project = models.ForeignKey(
        Project,
        on_delete=models.PROTECT,
        related_name="budgets",
    )

    description = models.CharField(
        max_length=200,
        blank=True,
        default="",
    )

    source_file_uf = models.CharField(
        max_length=2,
    )

    methodology = models.CharField(
        max_length=2,
        choices=Methodology.choices,
    )

    type_system = models.CharField(
        max_length=2,
        choices=TypeSystem.choices,
    )

    monetary_base_date = models.DateField()

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
    )

    quantity_source = models.CharField(
        max_length=20,
        choices=QuantitySource.choices,
        default=QuantitySource.MANUAL,
    )

    # Ponto do canteiro de obras (graus, SIRGAS 2000/WGS 84): um só por
    # orçamento, usado pelo canteiro, pelos materiais asfálticos (destino
    # das origens) e pelo NER (app.site).
    site_latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    site_longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        db_table = "budgets"

    def __str__(self):
        return f"Budget {self.pk}"


class BudgetDomain(models.Model):

    budget = models.ForeignKey(
        Budget,
        on_delete=models.PROTECT,
        related_name="budget_domains",
    )

    highway = models.CharField(
        max_length=50,
        blank=True,
    )

    initial_km = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
    )

    final_km = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
    )

    snv = models.CharField(
        max_length=100,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        db_table = "budget_domains"

    def __str__(self):
        return f"{self.highway} - KM {self.initial_km} ao KM {self.final_km}"


class BudgetServiceGroup(models.Model):
    """Grupo de serviços do orçamento (UC-12).

    Só organiza: não tem quantidade, unidade nem preço. A estrutura (grupos,
    serviços, composições) é a do orçamento; os planos de trabalho a usam.
    """

    budget = models.ForeignKey(
        Budget,
        on_delete=models.CASCADE,
        related_name="service_groups",
    )
    code = models.CharField(max_length=20)
    description = models.CharField(max_length=300)
    position = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "budget_service_groups"
        ordering = ["position", "code", "id"]
        constraints = [
            models.UniqueConstraint(fields=["budget", "code"], name="unique_budget_service_group_code"),
        ]

    def __str__(self):
        return f"{self.code} - {self.description}"


class BudgetService(models.Model):
    budget = models.ForeignKey(
        Budget,
        on_delete=models.PROTECT,
        related_name="services",
    )

    label = models.PositiveIntegerField(
        null=True,
        blank=True,
        editable=True,
    )

    code = models.CharField(
        max_length=100,
    )

    description = models.CharField(
        max_length=500,
    )

    unit = models.CharField(
        max_length=50,
    )

    quantity = models.DecimalField(
        max_digits=20,
        decimal_places=6,
    )

    # Grupo do serviço (UC-12); vazio = sem grupo.
    group = models.ForeignKey(
        BudgetServiceGroup,
        on_delete=models.SET_NULL,
        related_name="services",
        null=True,
        blank=True,
    )

    # Serviço de transporte gerado pelo relatório auxiliar de transportes
    # (UC-10, transportes como serviços): guarda o código da composição de
    # transporte. Vazio nos serviços incluídos pelo usuário.
    generated_transport_code = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        db_table = "budget_services"
        ordering = ["label"]
        constraints = [
            models.UniqueConstraint(
                fields=["budget", "label"],
                name="unique_budget_service_label",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.label is None:
            last_label = (
                BudgetService.objects
                .filter(budget=self.budget)
                .aggregate(max_label=models.Max("label"))
                ["max_label"]
            )

            self.label = (last_label or 0) + 1

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.label} - {self.code} - {self.description}"


class BudgetComposition(models.Model):
    budget = models.ForeignKey(
        Budget,
        on_delete=models.PROTECT,
        related_name="compositions",
    )

    service = models.ForeignKey(
        BudgetService,
        on_delete=models.PROTECT,
        related_name="compositions",
    )

    # Opcional: a composição pode entrar no orçamento antes de
    # o BDI ser definido.
    budget_bdi = models.ForeignKey(
        "bdi.BudgetBDI",
        on_delete=models.PROTECT,
        related_name="compositions",
        null=True,
        blank=True,
    )

    label = models.PositiveIntegerField(
        null=True,
        blank=True,
        editable=True,
    )

    composition_id = models.CharField(
        max_length=100,
    )

    # Unidade da composição no momento em que ela foi incluída no orçamento.
    # É uma cópia histórica: não depende de consultas futuras ao SICRO.
    unit = models.CharField(
        max_length=50,
        blank=True,
        default="",
    )

    reference_base_date = models.DateField()

    factor = models.DecimalField(
        max_digits=24,
        decimal_places=10,
    )

    # Composição de transporte importada pelos transportes do orçamento
    # (UC-10, modo SERVICES): aponta a composição principal do mesmo
    # serviço cujo material ela transporta. O fator é o momento por
    # unidade do serviço (t·km); sai com a composição principal e é
    # refeita a cada importação.
    transport_parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        related_name="transport_compositions",
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        db_table = "budget_compositions"
        ordering = ["label"]
        constraints = [
            models.UniqueConstraint(
                fields=["service", "label"],
                name="unique_service_composition_label",
            ),
        ]

    def clean(self):
        super().clean()

        errors = {}

        if self.service_id is not None:
            if self.budget_id is not None:
                if self.service.budget_id != self.budget_id:
                    errors["service"] = (
                        "O serviço deve pertencer ao mesmo orçamento "
                        "da composição."
                    )

            if self.budget_bdi_id is not None:
                if self.budget_bdi.budget_id != self.service.budget_id:
                    errors["budget_bdi"] = (
                        "O BDI deve pertencer ao mesmo orçamento "
                        "do serviço."
                    )

        if self.budget_bdi_id is not None:
            if self.budget_id is not None:
                if self.budget_bdi.budget_id != self.budget_id:
                    errors["budget_bdi"] = (
                        "O BDI deve pertencer ao mesmo orçamento "
                        "da composição."
                    )

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if self.label is None:
            last_label = (
                BudgetComposition.objects
                .filter(service=self.service)
                .aggregate(max_label=models.Max("label"))
                ["max_label"]
            )

            self.label = (last_label or 0) + 1

        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.label} - {self.composition_id}"


class BudgetSchedule(models.Model):
    """Cronograma físico-financeiro do orçamento (UC-06).

    O prazo é contado em meses a partir do mês de início. A distribuição
    mensal de cada serviço fica em BudgetScheduleDistribution; os valores
    em reais não são gravados: saem do cálculo do orçamento.
    """

    budget = models.OneToOneField(
        Budget,
        on_delete=models.CASCADE,
        related_name="schedule",
    )

    duration_months = models.PositiveSmallIntegerField()

    # Sempre o primeiro dia do mês de início.
    start_month = models.DateField()

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    class Meta:
        db_table = "budget_schedules"

    def __str__(self):
        return f"Cronograma do orçamento {self.budget_id}"


class BudgetScheduleDistribution(models.Model):
    """Percentual de execução de um serviço em um mês do cronograma."""

    schedule = models.ForeignKey(
        BudgetSchedule,
        on_delete=models.CASCADE,
        related_name="distributions",
    )

    service = models.ForeignKey(
        BudgetService,
        on_delete=models.CASCADE,
        related_name="schedule_distributions",
    )

    # 1 = mês de início.
    month = models.PositiveSmallIntegerField()

    percentage = models.DecimalField(
        max_digits=7,
        decimal_places=4,
    )

    class Meta:
        db_table = "budget_schedule_distributions"
        ordering = ["service_id", "month"]
        constraints = [
            models.UniqueConstraint(
                fields=["schedule", "service", "month"],
                name="unique_schedule_service_month",
            ),
        ]

    def __str__(self):
        return f"{self.service_id} mês {self.month}: {self.percentage} %"


class CompositionInputsCache(models.Model):
    """Insumos valorizados de uma composição, por unidade dela (UC-07).

    Cache da curva ABC de insumos. A chave é a composição no seu contexto
    (UF, metodologia, sistema, data-base de referência e monetária); a
    quantidade no orçamento não entra, então a mesma linha serve a todos
    os orçamentos. O payload é o ValuedComposition, com decimais em texto.
    """

    source_file_uf = models.CharField(max_length=2)
    methodology = models.CharField(max_length=2)
    type_system = models.CharField(max_length=2)
    monetary_base_date = models.DateField()
    composition_id = models.CharField(max_length=100)
    reference_base_date = models.DateField()

    payload = models.JSONField()

    # Quando a valorização foi calculada; vale por ABC_INPUTS_CACHE_TTL_DAYS.
    calculated_at = models.DateTimeField()

    class Meta:
        db_table = "composition_inputs_cache"
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "source_file_uf",
                    "methodology",
                    "type_system",
                    "monetary_base_date",
                    "composition_id",
                    "reference_base_date",
                ],
                name="unique_composition_inputs_context",
            ),
        ]
        indexes = [
            models.Index(fields=["monetary_base_date", "source_file_uf"]),
        ]

    def __str__(self):
        return (
            f"{self.composition_id} {self.reference_base_date:%m/%Y} "
            f"({self.source_file_uf}, monetária {self.monetary_base_date:%m/%Y})"
        )


class BudgetComment(models.Model):
    """Comentário de revisão num orçamento (grupo Revisor).

    Pode apontar para um serviço ou uma composição do orçamento. O
    orçamentista aceita ou recusa, com uma resposta opcional.
    """

    class Status(models.TextChoices):
        OPEN = "OPEN", "Aberto"
        ACCEPTED = "ACCEPTED", "Aceito"
        REJECTED = "REJECTED", "Recusado"

    budget = models.ForeignKey(Budget, on_delete=models.CASCADE, related_name="comments")
    service = models.ForeignKey(
        BudgetService, on_delete=models.SET_NULL, null=True, blank=True, related_name="comments"
    )
    budget_composition = models.ForeignKey(
        BudgetComposition, on_delete=models.SET_NULL, null=True, blank=True, related_name="comments"
    )
    text = models.TextField()
    author_user_id = models.PositiveIntegerField(null=True, blank=True)
    author_email = models.CharField(max_length=254, blank=True, default="")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.OPEN)
    response = models.TextField(blank=True, default="")
    resolved_by_email = models.CharField(max_length=254, blank=True, default="")
    resolved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "budget_comments"
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"Orçamento {self.budget_id}: {self.text[:40]}"



class Canteiro(models.Model):
    """Enquadramento físico de canteiro associado a um orçamento."""

    class Nature(models.TextChoices):
        ROAD_MAINTENANCE = "ROAD_MAINTENANCE", "Conservação rodoviária"

    budget = models.OneToOneField(
        Budget,
        on_delete=models.CASCADE,
        related_name="canteiro",
    )
    nature = models.CharField(
        max_length=32,
        choices=Nature.choices,
        default=Nature.ROAD_MAINTENANCE,
    )
    # Fallback usado somente enquanto a extensão não estiver nos domínios SNV.
    manual_segment_length_km = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        null=True,
        blank=True,
    )
    covered_land_ratio = models.DecimalField(
        max_digits=5,
        decimal_places=4,
        # Decimal, não float: um canteiro recém-criado calcula as áreas com
        # o valor em memória (Decimal / float quebrava o primeiro PUT).
        default=Decimal("0.5000"),
    )
    feat = models.DecimalField(max_digits=6, decimal_places=4, default=Decimal("0.0300"))
    k2 = models.DecimalField(max_digits=6, decimal_places=4, default=Decimal("1.1100"))
    # Equação 16 do Manual de Custos (Vol. 06, 3.6.4): vida útil do
    # contêiner (n, 10 anos) e o Custo Médio da Construção Civil por m²
    # (CMCC) da UF, informado pelo usuário com a fonte.
    container_life_months = models.PositiveSmallIntegerField(default=120)
    # Cp informado pelo usuário; nulo = extensão do segmento / 100 km.
    manual_cp = models.DecimalField(max_digits=8, decimal_places=4, null=True, blank=True)
    cmcc = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    cmcc_source = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "canteiros"

    @property
    def segment_length_km(self):
        domains = self.budget.budget_domains.all()
        # O sentido do km (crescente ou decrescente) não muda a extensão.
        lengths = [
            abs(domain.final_km - domain.initial_km)
            for domain in domains
            if domain.initial_km is not None and domain.final_km is not None
        ]
        if lengths:
            return sum(lengths, start=0)
        return self.manual_segment_length_km

    @property
    def segment_length_source(self):
        """SNV (domínios com km inicial e final), MANUAL ou None."""
        if any(
            domain.initial_km is not None and domain.final_km is not None
            for domain in self.budget.budget_domains.all()
        ):
            return "SNV"
        return "MANUAL" if self.manual_segment_length_km is not None else None

    @property
    def cp_source(self):
        """MANUAL (informado), EXTENSION (extensão / 100 km) ou None."""
        if self.manual_cp is not None:
            return "MANUAL"
        return "EXTENSION" if self.segment_length_km is not None else None

    @property
    def cp(self):
        if self.manual_cp is not None:
            return self.manual_cp
        length = self.segment_length_km
        if length is None:
            return None
        return length / 100

    @property
    def duration_months(self):
        # Quando o orçamento agrega planos, o cronograma canônico é a
        # extensão de calendário dos cronogramas dos planos.
        if self.budget.quantity_source == Budget.QuantitySource.WORK_PLANS:
            from work_plans.models import WorkPlanSchedule

            periods = list(
                WorkPlanSchedule.objects.filter(plan__budget_id=self.budget_id)
                .values_list("start_month", "duration_months")
            )
            if not periods:
                return None
            start_index = min(
                month.year * 12 + month.month - 1 for month, _duration in periods
            )
            end_index = max(
                month.year * 12 + month.month - 1 + duration - 1
                for month, duration in periods
            )
            return end_index - start_index + 1

        schedule = getattr(self.budget, "schedule", None)
        return schedule.duration_months if schedule is not None else None

    @property
    def covered_area_m2(self):
        return sum(
            (
                row.unit_area_m2 * row.quantity
                for row in self.installations.all()
            ),
            start=0,
        )

    @property
    def land_area_m2(self):
        if not self.covered_land_ratio:
            return None
        return self.covered_area_m2 / self.covered_land_ratio

    def __str__(self):
        return f"Canteiro do orçamento {self.budget_id}"


class CanteiroInstallation(models.Model):
    """Instalação de referência selecionada para um canteiro.

    O catálogo pertence ao pricebook-engine; catalog_installation_id é uma
    referência remota, e os snapshots preservam a memória de cálculo.
    """

    canteiro = models.ForeignKey(
        Canteiro,
        on_delete=models.CASCADE,
        related_name="installations",
    )
    catalog_installation_id = models.PositiveIntegerField()
    installation_code = models.CharField(max_length=32)
    installation_name = models.CharField(max_length=160)
    container_code = models.CharField(max_length=32)
    container_description = models.CharField(max_length=200)
    unit_area_m2 = models.DecimalField(max_digits=9, decimal_places=3)
    quantity = models.PositiveSmallIntegerField(default=0)
    position = models.PositiveSmallIntegerField(default=0)

    class Meta:
        db_table = "canteiro_installations"
        ordering = ["position", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["canteiro", "catalog_installation_id"],
                name="unique_canteiro_catalog_installation",
            ),
        ]

    @property
    def total_area_m2(self):
        return self.unit_area_m2 * self.quantity

    def __str__(self):
        return self.installation_name


class CanteiroComposition(models.Model):
    """Composição própria do canteiro (Equação 16), criada pela tela.

    Uma por orçamento: os contêineres (materiais SICRO) e o terreno (item
    próprio do CMCC, R$/m²), com as quantidades da equação. Entra num
    serviço do orçamento com quantidade 1 e fator 1."""

    budget = models.OneToOneField(Budget, on_delete=models.CASCADE, related_name="canteiro_composition")
    main = models.ForeignKey("own_items.OwnItem", on_delete=models.CASCADE, related_name="+")
    cmcc_item = models.ForeignKey(
        "own_items.OwnItem", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    service = models.ForeignKey(
        BudgetService, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "canteiro_compositions"

    def __str__(self):
        return f"{self.budget_id}: {self.main_id}"
