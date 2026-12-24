import base64
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone
from openpyxl import load_workbook
from rest_framework.test import APIClient

from app.application.calculate_budget import CalculateBudget
from input_values.models import BudgetInputSubstitution
from app.models import Budget, BudgetComposition, BudgetService, BudgetServiceGroup, Project
from app.ports.composition_calculator import CalculatedComposition
from bdi.models import BDI, BDIMethod, BudgetBDI
from reports import collect
from reports.models import BudgetReport

DATE = "2023-07-01"

# Árvore: P1 usa A1 e T1; P2 usa A1; A1 usa A2. Cada auxiliar sai uma vez.
TREE = {
    "P1": [("AX", "A1"), ("TF", "T1")],
    "P2": [("AX", "A1")],
    "A1": [("AX", "A2")],
    "A2": [],
    "T1": [],
}
UNIT_COSTS = {"P1": Decimal("100.00"), "P2": Decimal("50.00")}


def detail(code, fit=Decimal("0")):
    return {
        "composition_id": code,
        "reference_base_date": DATE,
        "unit_cost": "10.00",
        "costs": {
            "production": "1", "equipment_hourly_cost": "5", "labor_hourly_cost": "3",
            "execution_hourly_cost": "8", "execution_unit_cost": "8", "fic_percentage": "0.01",
            "fic_cost": "0.08", "fit_percentage": str(fit), "fit_cost": "0", "operational_unit_cost": "8.08",
            "operational_total": "8.08", "materials_cost": "1", "auxiliary_cost": "0.92", "fixed_time_cost": "0",
        },
        "detail": {
            "equipment": [{"code": "E9001", "description": "Escavadeira", "unit": "h", "quantity": "1",
                           "input_use": "0.8", "productive_value": "6", "unproductive_value": "1", "line_cost": "5"}],
            "labor": [{"code": "P9001", "description": "Servente", "unit": "h", "quantity": "1",
                       "monetary_value": "3", "line_cost": "3"}],
            "materials": [{"code": "M0001", "description": "Areia", "unit": "m3", "quantity": "0.5",
                           "monetary_value": "2", "line_cost": "1"}],
            "composition_references": [
                {"group": group, "code": child, "description": f"Auxiliar {child}", "unit": "m3",
                 "quantity": "1", "child_unit_cost": "0.46", "line_cost": "0.46"}
                for group, child in TREE[code]
            ],
        },
    }


class FakeDetail:
    def __init__(self, fail=()):
        self.calls = []
        self.fail = set(fail)

    def calculate_detail(self, *, composition_id, reference_base_date, fit_percentage=Decimal("0"), **_):
        self.calls.append((composition_id, reference_base_date, fit_percentage))
        if composition_id in self.fail:
            raise RuntimeError(f"Composição não encontrada: {composition_id}")
        return detail(composition_id, fit_percentage)


class FakeCalculator:
    def calculate(self, *, composition_id, reference_base_date, **_):
        return CalculatedComposition(composition_id, reference_base_date, UNIT_COSTS[composition_id])


class FakeDescriptions:
    def structures(self, codes, data_base):
        return {code: {"generic_description": f"SICRO {code}", "unit": "m2"} for code in codes}


class ReportBase(TestCase):
    def setUp(self):
        self.project = Project.objects.create(code="PRJ-1", name="Projeto", owner_user_id=7)
        self.budget = Budget.objects.create(
            project=self.project, description="Orçamento teste", source_file_uf="df", methodology="SC",
            type_system="ON", monetary_base_date=DATE,
        )
        self.budget.refresh_from_db()
        bdi = BDI.objects.create(name="BDI obra", slug="bdi-obra", method=BDIMethod.objects.create(method="SICRO"))
        BudgetBDI.objects.create(budget=self.budget, bdi=bdi)
        s1 = BudgetService.objects.create(budget=self.budget, code="S1", description="Serviço 1", unit="m2",
                                          quantity=Decimal("10"))
        s2 = BudgetService.objects.create(budget=self.budget, code="S2", description="Serviço 2", unit="m2",
                                          quantity=Decimal("2"))
        for service, code in ((s1, "P1"), (s1, "P2"), (s2, "P1")):
            BudgetComposition.objects.create(budget=self.budget, service=service, composition_id=code,
                                             reference_base_date=DATE, factor=Decimal("1"))
        self.details = FakeDetail()
        for target, value in (
            ("app.api.views.get_calculate_budget", lambda: CalculateBudget(FakeCalculator())),
            ("reports.collect.get_detail_calculator", lambda: self.details),
            ("reports.collect.get_description_source", lambda: FakeDescriptions()),
        ):
            patcher = patch(target, side_effect=value)
            patcher.start()
            self.addCleanup(patcher.stop)


class CollectCompositionsTests(ReportBase):
    def collected(self, **kwargs):
        request = collect.calculation_request(self.budget)
        calculation = collect.calculate(self.budget, request)
        return collect.collect_compositions(self.budget, request, calculation, **kwargs)

    def test_principais_e_auxiliares_sem_repetir(self):
        sheets, truncated = self.collected()
        self.assertFalse(truncated)
        self.assertEqual([sheet.code for sheet in sheets], ["P1", "P2", "A1", "T1", "A2"])
        self.assertEqual(len(self.details.calls), 5)
        by_code = {sheet.code: sheet for sheet in sheets}
        self.assertTrue(by_code["P1"].principal)
        self.assertEqual(by_code["P1"].services, ["S1 Serviço 1", "S2 Serviço 2"])
        self.assertFalse(by_code["A1"].principal)
        self.assertEqual(by_code["A1"].parents, [f"P1 ({DATE})", f"P2 ({DATE})"])
        self.assertEqual(by_code["A2"].parents, [f"A1 ({DATE})"])
        # Descrição: a linha da composição que usa; sem ela, o SICRO.
        self.assertEqual(by_code["A1"].description, "Auxiliar A1")
        self.assertEqual(by_code["P1"].description, "SICRO P1")

    def test_limite_de_composicoes(self):
        sheets, truncated = self.collected(limit=3)
        self.assertTrue(truncated)
        self.assertEqual(len(sheets), 3)

    def test_composicao_que_falha_sai_com_o_erro(self):
        self.details.fail = {"A1"}
        sheets, _ = self.collected()
        by_code = {sheet.code: sheet for sheet in sheets}
        self.assertIn("A1", by_code["A1"].error)
        self.assertNotIn("A2", by_code)  # A1 não abriu, então A2 não aparece


@override_settings(REPORTS_RUN_INLINE=True)
class ReportAPITests(ReportBase):
    def setUp(self):
        super().setUp()
        self.client = APIClient()
        self.client.force_authenticate(
            user=SimpleNamespace(is_authenticated=True, is_anonymous=False, username="user:7"),
            token={"sub": "user:7", "scope": ["budgets:budgets:read"], "teams": [], "superuser": False},
        )

    def url(self):
        return f"/budgets/{self.budget.pk}/reports"

    def generate(self, sections):
        response = self.client.post(self.url(), {"sections": sections}, format="json")
        self.assertEqual(response.status_code, 202, response.data)
        return response.data

    def workbook(self, report_id):
        response = self.client.get(f"/reports/{report_id}/file")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["filename"].startswith("relatorio-PRJ-1-orcamento-"))
        return load_workbook(BytesIO(base64.b64decode(response.data["content_base64"])))

    def test_gera_planilha_com_composicoes_e_bdi(self):
        report = self.generate(["compositions", "bdi"])
        self.assertEqual(report["status"], "DONE")
        self.assertEqual(report["sections"], ["summary", "spreadsheet", "compositions", "bdi"])
        self.assertEqual(report["composition_count"], 5)

        book = self.workbook(report["id"])
        self.assertEqual(book.sheetnames, ["Resumo", "Orçamento", "Composições", "Analíticas", "BDI"])
        summary = [row[:2] for row in book["Resumo"].iter_rows(values_only=True)]
        self.assertIn(("Projeto", "PRJ-1 — Projeto"), summary)

        budget_rows = list(book["Orçamento"].iter_rows(values_only=True))
        totals = [row for row in budget_rows if row[0] == "Total Geral"]
        # S1: 10 × (100 + 50) + S2: 2 × 100
        self.assertEqual(Decimal(str(totals[0][10])), Decimal("1700"))

        listing = book["Composições"]
        codes = [listing.cell(row, 1).value for row in range(1, listing.max_row + 1)]
        self.assertEqual(codes[codes.index("Código") + 1:codes.index("Código") + 6], ["P1", "P2", "A1", "T1", "A2"])
        first = listing.cell(codes.index("P1") + 1, 1)
        self.assertTrue(first.hyperlink.location.startswith("'Analíticas'!A"))
        anchor = int(first.hyperlink.location.rsplit("A", 1)[1])
        sheet = book["Analíticas"]
        self.assertEqual((sheet.cell(anchor, 1).value, sheet.cell(anchor, 2).value), ("P1", "SICRO P1"))
        # Na marcha da P1, a linha da auxiliar A1 leva à A1.
        links = [cell.hyperlink.location for row in sheet.iter_rows() for cell in row if cell.hyperlink]
        targets = {sheet.cell(int(link.rsplit("A", 1)[1]), 1).value for link in links}
        self.assertEqual(targets, {"A1", "T1", "A2"})

        # Padrão do DNIT: uma tabela por composição, seções A a F, subtotais
        # em cinza, custo direto em azul e preço unitário em laranja.
        labels = {}
        for row in range(anchor, sheet.max_row + 1):
            label = sheet.cell(row, 2).value
            if sheet.cell(row, 1).value == "P2":
                break
            labels.setdefault(label, row)
        self.assertGreaterEqual(sheet.row_dimensions[anchor].height, 32)
        self.assertEqual(sheet.cell(anchor + 1, 8).value, "jul/2023")
        self.assertEqual(sheet.cell(anchor + 1, 9).value, "Onerado")
        self.assertEqual(sheet.cell(anchor + 2, 9).value, "Custo total (R$)")
        for label in ("EQUIPAMENTOS", "MÃO DE OBRA", "MATERIAL", "ATIVIDADES AUXILIARES", "TEMPO FIXO",
                      "Custo horário de equipamentos", "Custo unitário de execução", "Custo unitário de material",
                      "Custo unitário de atividades auxiliares", "Custo unitário de tempo fixo"):
            self.assertIn(label, labels)
        self.assertIn("Custo do FIC (1,00 %)", labels)
        direct = labels["Custo unitário direto total"]
        self.assertEqual(Decimal(str(sheet.cell(direct, 9).value)), Decimal("10.00"))
        self.assertTrue(sheet.cell(direct, 9).fill.fgColor.rgb.endswith("BDD7EE"))
        self.assertTrue(sheet.cell(labels["Custo horário de equipamentos"], 1).fill.fgColor.rgb.endswith("D9D9D9"))
        self.assertEqual(Decimal(str(sheet.cell(labels["Custo horário de equipamentos"], 9).value)), Decimal("5"))
        price = next(label for label in labels if str(label).startswith(("Preço unitário", "Sem BDI")))
        self.assertTrue(sheet.cell(labels[price], 9).fill.fgColor.rgb.endswith("F8CBAD"))

        auxiliary = [row[0] for row in sheet.iter_rows(values_only=True)]
        self.assertIn("A2", auxiliary)
        self.assertIn("Auxiliar", auxiliary)

    def test_orcamento_por_grupo_no_padrao_do_dnit(self):
        group = BudgetServiceGroup.objects.create(budget=self.budget, code="01", description="Pavimentação")
        BudgetService.objects.filter(budget=self.budget, code="S2").update(group=group)
        book = self.workbook(self.generate([])["id"])
        rows = [row for row in book["Orçamento"].iter_rows(values_only=True)]
        firsts = [row[0] for row in rows]
        # Grupos na ordem do orçamento; "Sem grupo" no fim; total de cada grupo e geral.
        self.assertLess(firsts.index("01 - Pavimentação"), firsts.index("Sem grupo"))
        group_total = rows[firsts.index("01 - Pavimentação Total")]
        self.assertEqual(Decimal(str(group_total[10])), Decimal("200"))
        self.assertEqual(Decimal(str(rows[firsts.index("Sem grupo Total")][10])), Decimal("1500"))
        self.assertEqual(Decimal(str(rows[firsts.index("Total Geral")][10])), Decimal("1700"))
        # S1 tem duas composições: abertas abaixo do serviço.
        items = [row[1] for row in rows]
        self.assertIn("1.1", items)
        self.assertIn("1.2", items)

        summary = [row for row in book["Resumo"].iter_rows(values_only=True)]
        resumo = {row[0]: row for row in summary if row[0] in {"01 - Pavimentação", "Sem grupo", "Total Geral"}}
        self.assertEqual(Decimal(str(resumo["01 - Pavimentação"][2])), Decimal("200"))
        self.assertAlmostEqual(float(resumo["01 - Pavimentação"][3]), 200 / 1700)
        self.assertEqual(Decimal(str(resumo["Total Geral"][2])), Decimal("1700"))

    def test_configuracao_de_impressao(self):
        report = self.generate(["compositions", "bdi"])
        book = self.workbook(report["id"])
        for ws in book.worksheets:
            self.assertEqual(str(ws.page_setup.paperSize), str(ws.PAPERSIZE_A4))
            self.assertTrue(ws.sheet_properties.pageSetUpPr.fitToPage)
            self.assertEqual(ws.oddFooter.right.text, "Página &P de &N")
            self.assertIn("PRJ-1 · Orçamento teste", ws.oddFooter.left.text)
        self.assertEqual(book["Resumo"].page_setup.orientation, "portrait")
        self.assertEqual(book["BDI"].page_setup.orientation, "portrait")
        self.assertEqual(book["Orçamento"].page_setup.orientation, "landscape")
        for ws in book.worksheets:
            self.assertFalse(ws.sheet_view.showGridLines)
            self.assertEqual(ws.sheet_view.zoomScale, 90)
            self.assertIn("Data-base jul/2023", ws["A3"].value or "")
        budget_sheet = book["Orçamento"]
        self.assertEqual(budget_sheet["A5"].value, "Grupo")
        self.assertTrue(budget_sheet["A5"].fill.fgColor.rgb.endswith("D9E5F4"))
        self.assertEqual(budget_sheet["D6"].alignment.horizontal, "left")
        self.assertEqual(budget_sheet["G6"].alignment.horizontal, "right")
        grand = [row[0].row for row in budget_sheet.iter_rows() if row[0].value == "Total Geral"][0]
        self.assertTrue(budget_sheet.cell(grand, 1).fill.fgColor.rgb.endswith("D9E5F4"))
        # Cabeçalho da tabela repetido em cada página.
        header = [row[0].row for row in book["Orçamento"].iter_rows() if row[0].value == "Grupo"][0]
        self.assertEqual(book["Orçamento"].print_title_rows, f"${header}:${header}")
        # Uma composição por página nas Analíticas.
        self.assertEqual(len(book["Analíticas"].row_breaks.brk), 5)

    def test_abas_de_custo_dos_insumos(self):
        curve = {"groups": [
            {"group": "MO", "items": [{"code": "P9824", "description": "Servente", "unit": "h", "unit_price": "20.3836"}]},
            {"group": "MA", "items": [
                {"code": "M1943", "description": "CAP 50/70", "unit": "t", "unit_price": "4184.67"},
                {"code": "M0424", "description": "Cimento", "unit": "kg", "unit_price": "0.5966"},
            ]},
            {"group": "EQ", "items": [{"code": "E9519", "description": "Betoneira", "unit": "h",
                                       "productive_price": "48.8494", "unproductive_price": "29.7939"}]},
        ]}
        BudgetInputSubstitution.objects.create(
            budget=self.budget, group="MA", source="QUOTATION", sicro_code="M0400", code="M0424",
            description="Cimento", value=Decimal("0.5966"), quoted_at=date(2023, 6, 1),
        )
        with patch("reports.collect._abc_inputs", return_value=curve):
            report = self.generate(["inputs"])
        self.assertEqual(report["status"], "DONE", report["messages"])
        book = self.workbook(report["id"])
        self.assertEqual(book.sheetnames[2:], ["Mão de obra", "Materiais", "Equipamentos"])
        rows = [row for row in book["Materiais"].iter_rows(values_only=True) if isinstance(row[0], int)]
        # Ordem por código; SICRO com UF e data-base do orçamento; cotação com a data da cotação.
        self.assertEqual(rows[0][:8], (1, None, "Cotação", None, "jun/2023", "M0424", "Cimento", "kg"))
        self.assertEqual(rows[1][:6], (2, "40", "SICRO", "DF", "jul/2023", "M1943"))
        equipment = [row for row in book["Equipamentos"].iter_rows(values_only=True)]
        header = next(row for row in equipment if row[0] == "Item")
        self.assertEqual(header[8:10], ("Custo produtivo onerado (R$/h)", "Custo improdutivo onerado (R$/h)"))
        line = next(row for row in equipment if row[0] == 1)
        self.assertEqual((line[1], Decimal(str(line[9]))), ("20", Decimal("29.7939")))

    def test_resumo_do_transporte_por_via(self):
        screen = {"transports": [
            {"transport_code": "5914479", "transport_description": "Transporte 15 t - pavimentada",
             "transport_unit": "tkm", "via": "PV", "momentum": "125312.535"},
            {"transport_code": "5914314", "transport_description": "Transporte 6 m³ - leito natural",
             "transport_unit": "tkm", "via": "LN", "momentum": "0"},
            {"transport_code": "5914344", "transport_description": "Transporte 6 m³ - pavimentada",
             "transport_unit": "tkm", "via": "PV", "momentum": "138145.206"},
        ], "services": [], "materials": [], "issues": []}
        with patch("reports.collect._transports", return_value=screen):
            report = self.generate(["transports"])
        rows = [row for row in self.workbook(report["id"])["Transportes"].iter_rows(values_only=True)]
        start = next(index for index, row in enumerate(rows) if row[0] == "Grupo")
        self.assertEqual(rows[start][:5], ("Grupo", "Código", "Descrição transporte", "Unidade", "Total"))
        body = [row[:2] for row in rows[start + 1:start + 6]]
        # Leito natural antes de pavimentado; dentro do grupo, por código.
        self.assertEqual(body, [("LEITO NATURAL", None), (None, "5914314"), ("PAVIMENTADO", None),
                                (None, "5914344"), (None, "5914479")])
        self.assertEqual(Decimal(str(rows[start + 4][4])), Decimal("138145.206"))

    def test_memoria_de_calculo_do_ner_com_mapa(self):
        from ner.models import (
            BudgetMowingWorkload, MowingWorkloadCalculation, MowingWorkloadCalculationStation,
            MowingWorkloadLocation,
        )
        from work_plans.models import WorkPlan, WorkPlanService

        report = self.generate(["ner"])
        sheet = self.workbook(report["id"])["NER"]
        texts = [row[0] for row in sheet.iter_rows(values_only=True)]
        self.assertIn("Nenhum cálculo de NER está vinculado a este orçamento.", texts)

        location = MowingWorkloadLocation.objects.create(
            name="Trecho A", latitude=Decimal("-15.780000"), longitude=Decimal("-47.930000"))
        calculation = MowingWorkloadCalculation.objects.create(
            location=location, station_count=2, weighted_nere=Decimal("5.600000"), nerp=6, adjustment=-1,
            ner=5, sum_weighted_nere=Decimal("0.700000000000"), sum_weights=Decimal("0.125000000000"))
        for sequence, (code, distance, weight, nere, lat) in enumerate(
            (("ST1", "10", "0.100000000000", "6", "-15.70"), ("ST2", "40", "0.025000000000", "4", "-16.10")),
            start=1,
        ):
            MowingWorkloadCalculationStation.objects.create(
                calculation=calculation, sequence=sequence, distance_km=Decimal(distance), weight=Decimal(weight),
                weighted_nere=Decimal(weight) * Decimal(nere), station_code_snapshot=code,
                station_name_snapshot=f"Estação {code}", latitude_snapshot=Decimal(lat),
                longitude_snapshot=Decimal("-47.90"), nere_snapshot=Decimal(nere))
        BudgetMowingWorkload.objects.create(budget=self.budget, location=location, calculation=calculation)
        plan = WorkPlan.objects.create(budget=self.budget, name="Plano 2026", start_date=date(2026, 1, 1),
                                       end_date=date(2026, 12, 31))
        WorkPlanService.objects.create(plan=plan, service=self.budget.services.get(code="S1"),
                                       inventory_quantity=Decimal("1000"), inventory_unit="m²",
                                       effort_source="NER", quantity=Decimal("5000"))

        report = self.generate(["ner"])
        self.assertEqual(report["status"], "DONE")
        sheet = self.workbook(report["id"])["NER"]
        rows = [row for row in sheet.iter_rows(values_only=True)]
        by_label = {row[0]: row[1] for row in rows if row[0]}
        self.assertEqual(by_label["Nome"], "Trecho A")
        self.assertEqual(by_label["NER = NERP + ajuste (entre 1 e 5)"], 5)
        self.assertEqual(by_label["NERP = arredondamento do NERE ponderado"], 6)
        stations = [row for row in rows if row[0] in ("ST1", "ST2")]
        self.assertEqual([row[1] for row in stations], ["Estação ST1", "Estação ST2"])
        self.assertAlmostEqual(stations[0][8], 0.8)
        total = next(row for row in rows if row[0] == "Somatório")
        self.assertAlmostEqual(total[6], 0.125)
        link = next(cell for row in sheet.iter_rows() for cell in row if cell.value == "Abrir o local no OpenStreetMap")
        self.assertIn("openstreetmap.org", link.hyperlink.target)
        self.assertEqual(len(sheet._images), 1)
        usage = next(row for row in rows if row[1] == "Plano 2026")
        self.assertEqual((usage[0], usage[4], usage[6]), ("S1 Serviço 1", 5, 5000))

    def test_secao_que_falha_nao_derruba_o_relatorio(self):
        with patch("reports.collect._mobilization", side_effect=RuntimeError("pricebook fora do ar")):
            report = self.generate(["mobilization"])
        self.assertEqual(report["status"], "DONE")
        self.assertIn("Mobilização e desmobilização: pricebook fora do ar", report["messages"])
        book = self.workbook(report["id"])
        notes = [row[0] for row in book["Mobilização"].iter_rows(values_only=True)]
        self.assertIn("Esta seção não pôde ser gerada: pricebook fora do ar", notes)

    def test_lista_e_secoes(self):
        self.generate([])
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["reports"]), 1)
        self.assertNotIn("content", response.data["reports"][0])
        self.assertEqual(response.data["sections"][0], {"code": "summary", "label": "Resumo"})

    def test_secao_desconhecida(self):
        response = self.client.post(self.url(), {"sections": ["xyz"]}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_um_por_vez(self):
        BudgetReport.objects.create(budget=self.budget, status=BudgetReport.Status.RUNNING)
        response = self.client.post(self.url(), {"sections": []}, format="json")
        self.assertEqual(response.status_code, 409)

    def test_parado_ha_muito_tempo_vira_falha(self):
        stale = BudgetReport.objects.create(budget=self.budget, status=BudgetReport.Status.RUNNING)
        BudgetReport.objects.filter(pk=stale.pk).update(created_at=timezone.now() - timedelta(hours=1))
        response = self.client.post(self.url(), {"sections": []}, format="json")
        self.assertEqual(response.status_code, 202)
        stale.refresh_from_db()
        self.assertEqual(stale.status, BudgetReport.Status.FAILED)

    def test_arquivo_antes_de_pronto(self):
        report = BudgetReport.objects.create(budget=self.budget)
        self.assertEqual(self.client.get(f"/reports/{report.pk}/file").status_code, 409)

    def test_excluir(self):
        report = self.generate([])
        self.assertEqual(self.client.delete(f"/reports/{report['id']}").status_code, 204)
        self.assertFalse(BudgetReport.objects.filter(pk=report["id"]).exists())

    def test_guarda_os_ultimos(self):
        for _ in range(12):
            self.generate([])
        self.assertEqual(BudgetReport.objects.filter(budget=self.budget).count(), 10)

    def test_falha_geral(self):
        with patch("reports.xlsx.build", side_effect=RuntimeError("disco cheio")):
            report = self.generate([])
        self.assertEqual(report["status"], "FAILED")
        self.assertEqual(report["progress"], "disco cheio")


SITE_MAP = {
    "budget_id": 1,
    "site": {"latitude": "-15.780000", "longitude": "-47.930000"},
    "ner": {
        "calculation_id": 1, "ner": 4, "latitude": "-15.780000", "longitude": "-47.930000",
        "stations": [{"code": "ST1", "name": "Estação 1", "latitude": "-15.70", "longitude": "-47.90",
                      "nere": "4.30", "distance_km": "9.4"}],
    },
    "origins": [
        {"id": index, "name": f"Origem {index}", "kind": kind, "municipality": "Cidade", "uf": "GO",
         "latitude": lat, "longitude": lon, "straight_km": None}
        for index, (kind, lat, lon) in enumerate(
            (("refinaria", "-19.97", "-44.09"), ("distribuidora", "-16.68", "-49.25"),
             ("distribuidora", "-15.60", "-47.70"), ("refinaria", "-23.00", "-46.00")), start=1)
    ],
    "messages": [],
}


class ChartsAndMapsTests(ReportBase):
    """Gráficos das curvas ABC e da curva S e mapas do canteiro (xlsx.build direto)."""

    def build(self, sections, screens):
        from reports import xlsx

        data = collect.ReportData(budget=self.budget, sections=["summary", "spreadsheet", *sections], screens=screens)
        return load_workbook(BytesIO(xlsx.build(data)))

    def test_graficos_das_curvas_abc_e_curva_s(self):
        items = [{"order": index, "composition_id": f"P{index}", "total_cost": str(100 - index * 10),
                  "participation": "10", "accumulated_participation": str(min(100, index * 30)),
                  "classification": "A"} for index in range(1, 5)]
        inputs = {"groups": [
            {"group": group, "total_cost": "10", "items": [
                {"order": n, "code": f"{group}{n}", "total_cost": "1", "accumulated_participation": str(n * 50)}
                for n in (1, 2)]}
            for group in ("MA", "MO", "EQ")]}
        schedule = {"schedule": {
            "months": [{"label": "01/2026"}, {"label": "02/2026"}],
            "services": [{"code": "S1", "description": "Serviço 1", "percentages": ["40", "60"],
                          "values": ["400", "600"], "total_value": "1000"}],
            "totals": {"total_value": "1000", "monthly_percentages": ["40", "60"], "monthly_values": ["400", "600"],
                       "accumulated_percentages": ["40", "100"], "accumulated_values": ["400", "1000"]},
        }}
        book = self.build(["abc_services", "abc_inputs", "schedule"], {
            "abc_services": {"classes": [{"classification": "A", "count": 4, "total_cost": "300",
                                          "participation": "100"}], "items": items},
            "abc_inputs": inputs,
            "schedule": schedule,
        })
        self.assertEqual(len(book["ABC composições"]._charts), 2)
        self.assertEqual(len(book["ABC insumos"]._charts), 1)
        cronograma = book["Cronograma"]
        self.assertEqual(len(cronograma._charts), 1)
        rows = [row for row in cronograma.iter_rows(values_only=True)]
        self.assertIn("Curva S", [row[0] for row in rows])
        self.assertEqual(next(row for row in rows if row[0] == "02/2026")[:3], ("02/2026", 60, 100))

    def test_mapa_do_canteiro_nos_asfalticos_e_no_canteiro(self):
        canteiro = {"nature_label": "Conservação rodoviária", "duration_months": 12, "covered_area_m2": "14.64",
                    "installations": [{"installation_name": "Escritório", "container_code": "C1",
                                       "container_description": "Contêiner", "unit_area_m2": "14.64",
                                       "quantity": "1", "total_area_m2": "14.64"}], "composition": {}}
        book = self.build(["canteiro", "asphalt"], {
            "canteiro": {"canteiro": canteiro, "site_map": SITE_MAP},
            "asphalt": {"site_map": SITE_MAP},
        })
        for title in ("Canteiro", "Asfálticos"):
            sheet = book[title]
            self.assertEqual(len(sheet._images), 1, title)
            rows = [row for row in sheet.iter_rows(values_only=True)]
            nearest = [row[0] for row in rows if str(row[0]).startswith("Origem ")]
            # As 3 mais próximas, da mais perto à mais longe.
            self.assertEqual(nearest, ["Origem 3", "Origem 2", "Origem 1"])
        self.assertIn("Escritório", [row[0] for row in book["Canteiro"].iter_rows(values_only=True)])

        moved = {**SITE_MAP, "site": {"latitude": None, "longitude": None}}
        sheet = self.build(["canteiro"], {"canteiro": {"canteiro": None, "site_map": moved}})["Canteiro"]
        texts = [row[0] for row in sheet.iter_rows(values_only=True)]
        self.assertIn("O ponto do canteiro de obras não foi marcado no mapa.", texts)
        self.assertEqual(len(sheet._images), 0)

    def test_mapa_desenha_o_canteiro_e_as_origens(self):
        from PIL import Image

        from reports import xlsx
        from reports.ner_map import MapLegend, render_map

        center, points, nearest = xlsx._site_points(SITE_MAP)
        self.assertEqual([point.kind for point in points if point.line], ["station", "distribuidora",
                                                                          "distribuidora", "refinaria"])
        png = render_map(center, "Canteiro de obras", points, [MapLegend("refinaria", "Refinaria", "#C2620A")])
        self.assertEqual(Image.open(BytesIO(png)).size, (1200, 800))


class WrappedHeightTests(TestCase):
    def test_descricao_longa_aumenta_a_linha(self):
        from reports.xlsx import ANALYTIC_WIDTHS, _wrapped_height

        short = _wrapped_height("Roçada manual", ANALYTIC_WIDTHS[1])
        long = _wrapped_height(" ".join(["Escavação, carga e transporte de material de 1ª categoria"] * 3),
                               ANALYTIC_WIDTHS[1])
        self.assertEqual(short, 32)
        self.assertGreater(long, short)
        self.assertEqual(long, 4 * 16 + 8)
