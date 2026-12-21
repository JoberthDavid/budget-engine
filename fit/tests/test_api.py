from decimal import Decimal
from types import SimpleNamespace

from django.test import TestCase
from rest_framework.test import APIClient

from app.domain.models import BudgetCalculationRequest, CompositionItemInput, ServiceItemInput
from app.models import Budget, BudgetComposition, BudgetService, Project
from fit.application import fit_percentages
from fit.models import BudgetCompositionFit, BudgetFit

URL = "/budgets/{}/fit"

PAYLOAD = {
    "base_year": 2019,
    "target_year": 2024,
    "growth_rate": "0.03",
    "stretches": [
        {"snv": "010BG00090", "start": "ENTR GO-118(A)", "end": "ENTR GO-430(A)",
         "length_km": "5", "base_vmd": 3006},
        {"snv": "010BG00170", "start": "ENTR GO-239(B)", "end": "ENTR GO-118(B)",
         "length_km": "15", "base_vmd": 2412},
    ],
    "urban_centers": [{"city": "Alto Paraíso de Goiás", "perimeter_km": "2"}],
}


class FitAPITests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.authenticate("budgets:budgets:read", "budgets:budgets:update")
        project = Project.objects.create(code="PRJ", name="Projeto")
        self.budget = Budget.objects.create(
            project=project, source_file_uf="GO", methodology="SC",
            type_system="ON", monetary_base_date="2024-01-01",
        )
        self.s1 = BudgetService.objects.create(
            budget=self.budget, code="S1", description="Conservação", unit="m", quantity=Decimal("10")
        )
        self.s2 = BudgetService.objects.create(
            budget=self.budget, code="S2", description="Obra nova", unit="m", quantity=Decimal("5")
        )
        self.c1 = self.composition(self.s1, "4011209", 1)
        self.c2 = self.composition(self.s1, "0307731", 2)
        self.c3 = self.composition(self.s2, "4011209", 1)

    def composition(self, service, code, label, **extra):
        return BudgetComposition.objects.create(
            budget=self.budget, service=service, label=label, composition_id=code,
            reference_base_date="2023-07-01", factor=Decimal("1"), **extra,
        )

    def authenticate(self, *scopes):
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:test"),
            token={"sub": "user:test", "scope": list(scopes), "superuser": True},
        )

    def url(self):
        return URL.format(self.budget.pk)

    def put(self, payload):
        return self.client.put(self.url(), payload, format="json")

    def test_sem_configuracao_devolve_padroes_e_fit_zero(self):
        response = self.client.get(self.url())

        self.assertEqual(response.status_code, 200, response.data)
        data = response.data
        self.assertFalse(data["configured"])
        self.assertEqual(data["method"], "DNIT_2017_GRAFICO_01")
        self.assertEqual((data["base_year"], data["target_year"]), (2024, 2024))
        self.assertEqual(data["growth_rate"], "0.0300")
        self.assertEqual(data["result"]["fit"], "0")
        # Composição nova não tem FIT: o usuário marca uma a uma.
        self.assertEqual(
            [(item["service_code"], item["composition_id"], item["fit_applies"]) for item in data["compositions"]],
            [("S1", "4011209", False), ("S1", "0307731", False), ("S2", "4011209", False)],
        )
        self.assertEqual(data["curve"]["origin_vmd"], "2000")

    def test_grava_e_calcula(self):
        response = self.put(PAYLOAD)

        self.assertEqual(response.status_code, 200, response.data)
        data = response.data
        self.assertTrue(data["configured"])
        first, second = data["stretches"]
        # 5/20 e 15/20 da extensão; VMD 2019 projetado para 2024.
        self.assertEqual((first["projected_vmd"], first["proportion"], first["fit"]), (3485, "0.2500", "0.0248"))
        self.assertEqual((second["projected_vmd"], second["proportion"], second["fit"]), (2796, "0.7500", "0.0133"))
        self.assertEqual(data["result"]["weighted_fit"], "0.0162")
        # 2/20 × 5% = 0,50%.
        self.assertEqual(data["urban_centers"][0]["factor"], "0.0500")
        self.assertEqual(data["result"]["urban_interference"], "0.0050")
        self.assertEqual(data["result"]["fit"], "0.0212")

    def test_listas_trocam_inteiras_e_campos_ausentes_ficam(self):
        self.put(PAYLOAD)
        response = self.put({"stretches": [PAYLOAD["stretches"][0]]})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(len(response.data["stretches"]), 1)
        self.assertEqual(len(response.data["urban_centers"]), 1)
        self.assertEqual(response.data["target_year"], 2024)

    def calculation_request(self):
        def service(item, codes):
            return ServiceItemInput(
                id=str(item.pk), code=item.code, description="", unit="m", quantity=Decimal("1"),
                compositions=tuple(
                    CompositionItemInput(composition_id=code, reference_base_date="2023-07-01", factor=Decimal("1"))
                    for code in codes
                ),
            )

        return BudgetCalculationRequest(
            project_id=str(self.budget.project_id), source_file_uf="GO", methodology="SC",
            type_system="ON", monetary_base_date="2024-01-01", budget_id=str(self.budget.pk),
            services=(service(self.s1, ("4011209", "0307731")), service(self.s2, ("4011209",))),
        )

    def test_fit_so_nas_composicoes_marcadas(self):
        self.put(PAYLOAD)
        # A mesma composição em outro serviço segue sem FIT.
        BudgetCompositionFit.objects.create(composition=self.c1, applies=True)

        response = self.client.get(self.url())
        self.assertEqual([item["fit_applies"] for item in response.data["compositions"]], [True, False, False])

        percentages, issues = fit_percentages(self.calculation_request())
        self.assertEqual(percentages, {(str(self.s1.pk), "4011209"): Decimal("0.0212")})
        self.assertEqual(issues, [])

    def test_marcada_sem_fit_gravado_nao_recebe(self):
        BudgetComposition.objects.filter(pk=self.c1.pk).update(fit_applies=True)

        self.assertEqual(fit_percentages(self.calculation_request()), ({}, []))

    def test_marca_e_desmarca_pela_composicao_do_orcamento(self):
        url = f"/budget-compositions/{self.c2.pk}"
        response = self.client.patch(url, {"fit_applies": True}, format="json")

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(response.data["fit_applies"])
        self.assertTrue(BudgetCompositionFit.objects.get(composition=self.c2).applies)
        self.assertFalse(self.client.patch(url, {"fit_applies": False}, format="json").data["fit_applies"])
        self.assertFalse(BudgetCompositionFit.objects.get(composition=self.c2).applies)

    def test_validacoes(self):
        for payload, field in (
            ({"base_year": 2024, "target_year": 2019}, "target_year"),
            ({"urban_centers": [{"city": "C", "perimeter_km": "1", "factor": "0.06"}]}, "urban_centers"),
            ({"method": "OUTRO"}, "method"),
            ({"stretches": [{"snv": "A", "length_km": "-1", "base_vmd": 1}]}, "stretches"),
        ):
            response = self.put(payload)
            self.assertEqual(response.status_code, 400, payload)
            self.assertIn(field, response.data.get("details", response.data))
        self.assertFalse(BudgetFit.objects.exists())

    def test_orcamento_finalizado_nao_muda(self):
        Budget.objects.filter(pk=self.budget.pk).update(status=Budget.Status.FINALIZED)

        self.assertEqual(self.put(PAYLOAD).status_code, 409)

    def test_escopos(self):
        self.authenticate("budgets:budgets:read")

        self.assertEqual(self.client.get(self.url()).status_code, 200)
        self.assertEqual(self.put(PAYLOAD).status_code, 403)

    def test_orcamento_sem_fit_nao_altera_o_calculo(self):
        request = BudgetCalculationRequest(
            project_id="1", source_file_uf="GO", methodology="SC", type_system="ON",
            monetary_base_date="2024-01-01", budget_id=str(self.budget.pk), services=(),
        )

        self.assertEqual(fit_percentages(request), ({}, []))
