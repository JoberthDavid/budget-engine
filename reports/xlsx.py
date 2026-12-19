"""Planilha do relatório (openpyxl): uma aba por tela de cálculo.

Os valores são os do cálculo (não fórmulas): o arquivo mostra o que as
telas mostram. A aba "Composições" lista as principais e as auxiliares com
link para a marcha de cálculo de cada uma na aba "Analíticas", e cada linha
de composição referenciada leva à auxiliar.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO

from django.utils import timezone
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.pagebreak import Break

from app.models import Budget
from reports.collect import REFERENCE_GROUPS, SECTION_LABELS, CompositionSheet, ReportData, number

CONTENT_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

FORMATS = {
    "text": None,
    "int": "0",
    "money": "#,##0.00",
    "qty": "#,##0.0000",
    "coef": "#,##0.000000",
    "pct": "#,##0.00",  # valor já em %
    "fraction": "0.00%",  # fração (0,15 = 15 %)
    "km": "#,##0.000",
}

INK = "17365D"
NAVY = "123B63"
BLUE = "2F75B5"
HEADER_FILL = PatternFill("solid", fgColor="D9E5F4")
TOTAL_FILL = PatternFill("solid", fgColor="E8EDF3")
SERVICE_FILL = PatternFill("solid", fgColor="F1F5F9")
STRIPE_FILL = PatternFill("solid", fgColor="F8FAFC")
GRAND_TOTAL_FILL = PatternFill("solid", fgColor="D9E5F4")
THIN = Side(style="hair", color="D6DEE8")
ACCENT = Side(style="thin", color=BLUE)
BODY_BORDER = Border(bottom=THIN)
HEADER_BORDER = Border(bottom=ACCENT)
TOTAL_BORDER = Border(top=ACCENT, bottom=THIN)
TITLE_FONT = Font(bold=True, size=16, color=NAVY, name="Aptos Display")
HEADING_FONT = Font(bold=True, size=11, color=NAVY, name="Aptos")
BOLD = Font(bold=True, color=INK, name="Aptos")
MUTED = Font(size=9, italic=True, color="64748B", name="Aptos")
LINK = Font(color=BLUE, underline="single", name="Aptos")


@dataclass(frozen=True)
class Col:
    header: str
    fmt: str = "text"
    width: float | None = None


def _value(value, fmt: str):
    if value is None or value == "":
        return None
    if fmt == "text":
        return value if isinstance(value, (int, Decimal)) and not isinstance(value, bool) else str(value)
    parsed = number(value)
    return parsed if isinstance(parsed, Decimal) else str(parsed)


class Sheet:
    def __init__(self, workbook: Workbook, title: str):
        self.ws = workbook.create_sheet(title[:31])
        self.row = 1
        self.report_context = getattr(workbook, "report_context", "")
        self.ws.sheet_view.showGridLines = False
        self.ws.sheet_view.zoomScale = 90
        self.ws.sheet_properties.tabColor = BLUE

    def repeat_header(self, header: int, columns: int = 1) -> None:
        """Cabeçalho da tabela principal fixo na tela e repetido em cada
        página impressa; `columns` colunas à esquerda também ficam fixas."""
        self.ws.freeze_panes = self.ws.cell(header + 1, columns + 1)
        self.ws.print_title_rows = f"{header}:{header}"

    def title(self, text: str, subtitle: str = "") -> None:
        title = self.ws.cell(self.row, 1, text)
        title.font = TITLE_FONT
        title.alignment = Alignment(vertical="center")
        self.ws.row_dimensions[self.row].height = 26
        self.row += 1
        if subtitle:
            subtitle_cell = self.ws.cell(self.row, 1, subtitle)
            subtitle_cell.font = MUTED
            subtitle_cell.alignment = Alignment(vertical="center")
            self.row += 1
        if self.report_context:
            context = self.ws.cell(self.row, 1, self.report_context)
            context.font = MUTED
            context.alignment = Alignment(vertical="center")
            self.row += 1
        self.row += 1

    def heading(self, text: str):
        cell = self.ws.cell(self.row, 1, text)
        cell.font = HEADING_FONT
        cell.fill = SERVICE_FILL
        cell.border = HEADER_BORDER
        cell.alignment = Alignment(vertical="center")
        self.ws.row_dimensions[self.row].height = 19
        self.row += 1
        return cell

    def note(self, text: str) -> None:
        cell = self.ws.cell(self.row, 1, text)
        cell.font = MUTED
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        self.row += 1

    def blank(self, count: int = 1) -> None:
        self.row += count

    def pairs(self, items, *, label_column: int = 1, value_column: int = 2) -> None:
        """Rótulo e valor; as colunas mudam onde a coluna A é estreita
        (códigos), para o rótulo não sair cortado na tela nem no papel."""
        for label, value, *rest in items:
            fmt = rest[0] if rest else "text"
            self.ws.cell(self.row, label_column, label).font = BOLD
            cell = self.ws.cell(self.row, value_column, _value(value, fmt))
            if FORMATS.get(fmt):
                cell.number_format = FORMATS[fmt]
            cell.alignment = Alignment(horizontal="left" if fmt == "text" else "right")
            self.row += 1
        self.row += 1

    def table(self, columns: list[Col], rows, *, total=None, fills=None, first_column: int = 1) -> int:
        """Tabela com cabeçalho; devolve a linha do cabeçalho."""
        header_row = self.row
        for index, column in enumerate(columns, start=first_column):
            cell = self.ws.cell(self.row, index, column.header)
            cell.font = BOLD
            cell.fill = HEADER_FILL
            cell.border = HEADER_BORDER
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        self.ws.row_dimensions[self.row].height = 30
        self.row += 1
        for position, values in enumerate(rows):
            fill = (fills or {}).get(position)
            if fill is None and position % 2 == 1:
                fill = STRIPE_FILL
            self._row(columns, values, first_column, fill=fill)
        if total is not None:
            self._row(columns, total, first_column, fill=GRAND_TOTAL_FILL, bold=True, total=True)
        self.row += 1
        return header_row

    def _row(self, columns, values, first_column, *, fill=None, bold=False, total=False) -> None:
        for index, (column, value) in enumerate(zip(columns, values), start=first_column):
            cell = self.ws.cell(self.row, index, _value(value, column.fmt))
            cell.border = TOTAL_BORDER if total else BODY_BORDER
            if FORMATS.get(column.fmt):
                cell.number_format = FORMATS[column.fmt]
            cell.alignment = Alignment(
                horizontal="left" if column.fmt == "text" else "right",
                vertical="top" if column.fmt == "text" else "center",
                wrap_text=column.fmt == "text",
            )
            if fill is not None:
                cell.fill = fill
            if bold:
                cell.font = BOLD
        self.row += 1

    def widths(self, widths: list[float]) -> None:
        for index, width in enumerate(widths, start=1):
            self.ws.column_dimensions[get_column_letter(index)].width = width


def _link(cell, sheet_title: str, row: int) -> None:
    """Link para outra célula do arquivo."""
    cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"'{sheet_title}'!A{row}")
    cell.font = LINK


def _issues(sheet: Sheet, issues) -> None:
    if not issues:
        return
    sheet.heading("Avisos do cálculo")
    sheet.table(
        # A mensagem na coluna B, a mais larga em quase todas as abas; o
        # código e o item técnico ficam de fora (a mensagem já os nomeia).
        [Col("Severidade"), Col("Mensagem")],
        [
            [issue.get("severity"), issue.get("message")]
            for issue in issues
        ],
    )


def _error(sheet: Sheet, data: ReportData, name: str) -> bool:
    message = data.errors.get(name)
    if message:
        sheet.note(f"Esta seção não pôde ser gerada: {message}")
        return True
    return False


# ------------------------------------------------------------------ abas


def _summary(sheet: Sheet, data: ReportData) -> None:
    budget = data.budget
    project = budget.project
    totals = (data.calculation or {}).get("budget") or {}
    sheet.title("Relatório do orçamento", f"Gerado em {timezone.localtime():%d/%m/%Y %H:%M}")
    sheet.pairs(
        [
            ("Projeto", f"{project.code} — {project.name}"),
            ("Orçamento", budget.description or f"Orçamento {budget.pk}"),
            ("UF de referência", budget.source_file_uf.upper()),
            ("Data-base", budget.monetary_base_date.strftime("%m/%Y")),
            ("Metodologia", budget.get_methodology_display()),
            ("Sistema", budget.get_type_system_display()),
            ("Situação", budget.get_status_display()),
            ("Quantidades", budget.get_quantity_source_display()),
        ]
    )
    sheet.heading("Totais")
    if data.calculation_error:
        sheet.note(f"O orçamento não foi calculado: {data.calculation_error}")
    else:
        sheet.pairs(
            [
                ("Custo total (R$)", totals.get("total_cost"), "money"),
                ("BDI (R$)", totals.get("total_bdi"), "money"),
                ("Preço total (R$)", totals.get("total_price"), "money"),
                ("Composições abertas", len(data.compositions) if "compositions" in data.sections else None, "int"),
            ]
        )
    sheet.heading("Abas")
    for name in data.sections:
        sheet.ws.cell(sheet.row, 1, SECTION_LABELS[name])
        sheet.row += 1
    sheet.blank()
    if data.messages:
        sheet.heading("Avisos da geração")
        for message in data.messages:
            sheet.ws.cell(sheet.row, 1, message).alignment = Alignment(wrap_text=True)
            sheet.ws.merge_cells(start_row=sheet.row, start_column=1, end_row=sheet.row, end_column=4)
            sheet.row += 1
    sheet.widths([28, 60, 16, 16])


def _spreadsheet(sheet: Sheet, data: ReportData) -> None:
    sheet.title("Orçamento", "Serviços e composições com custo, BDI e preço")
    if data.calculation is None:
        sheet.note(f"O orçamento não foi calculado: {data.calculation_error}")
        return
    budget = data.calculation.get("budget")
    columns = [
        Col("Item"), Col("Código"), Col("Descrição"), Col("Unidade"), Col("Data-base ref."),
        Col("Quantidade / fator", "qty"), Col("Custo unitário (R$)", "money"), Col("BDI (%)", "pct"),
        Col("Preço unitário (R$)", "money"), Col("Custo total (R$)", "money"), Col("Preço total (R$)", "money"),
    ]
    if budget is None:
        sheet.note("O cálculo não trouxe resultado (ver avisos).")
        _issues(sheet, data.calculation.get("issues"))
        return
    labels = dict(data.budget.services.values_list("pk", "label"))
    rows, fills = [], {}
    for position, service in enumerate(budget.get("services") or [], start=1):
        item = str(labels.get(int(service["id"]), position)) if str(service.get("id", "")).isdigit() else str(position)
        fills[len(rows)] = SERVICE_FILL
        rows.append([
            item, service.get("code"), service.get("description"), service.get("unit"), None,
            service.get("quantity"), service.get("unit_cost"), None, service.get("unit_price"),
            service.get("total_cost"), service.get("total_price"),
        ])
        for index, composition in enumerate(service.get("compositions") or [], start=1):
            rows.append([
                f"{item}.{index}", composition.get("composition_id"), "", "",
                composition.get("reference_base_date"), composition.get("factor"), composition.get("unit_cost"),
                composition.get("bdi_percent"), composition.get("unit_price"), composition.get("total_cost"),
                composition.get("total_price"),
            ])
    described = {item.code: item for item in data.compositions if item.principal}
    for row in rows:
        if row[2] == "" and row[1] in described:
            row[2] = described[row[1]].description
            row[3] = described[row[1]].unit
    header = sheet.table(
        columns,
        rows,
        fills=fills,
        total=["", "", "Total", "", "", None, None, None, None, budget.get("total_cost"), budget.get("total_price")],
    )
    sheet.repeat_header(header, 3)
    sheet.note("Linhas sombreadas: serviços. Abaixo de cada serviço, as composições (quantidade = fator).")
    _issues(sheet, data.calculation.get("issues"))
    sheet.widths([8, 14, 60, 9, 13, 16, 16, 10, 16, 18, 18])


def _composition_kind(item: CompositionSheet) -> str:
    return "Principal" if item.principal else "Auxiliar"


def _compositions(summary: Sheet, analytic: Sheet, data: ReportData) -> None:
    summary.title(
        "Composições",
        "Principais (do orçamento) e auxiliares (atividades auxiliares, tempos fixos e transportes)",
    )
    if _error(summary, data, "compositions"):
        return
    if data.calculation is None:
        summary.note("Sem o cálculo do orçamento não há composições a abrir.")
        return

    analytic.title("Composições analíticas", "Marcha de cálculo de cada composição, como na tela da composição")
    anchors: dict[tuple, int] = {}
    links: list[tuple] = []  # (célula, chave da auxiliar)
    for item in data.compositions:
        anchors[item.key] = _analytic_block(analytic, item, links)
    analytic.widths([14, 60, 9, 14, 12, 16, 16, 16])

    for cell, key in links:
        if key in anchors:
            _link(cell, analytic.ws.title, anchors[key])

    columns = [
        Col("Código"), Col("Descrição"), Col("Unidade"), Col("Tipo"), Col("Data-base ref."),
        Col("FIT", "fraction"), Col("Custo unitário (R$)", "money"), Col("Transporte (R$/un)", "money"),
        Col("Usada em"),
    ]
    rows = []
    for item in data.compositions:
        result = item.result or {}
        costs = result.get("costs") or {}
        used = item.services if item.principal else item.parents
        rows.append([
            item.code, item.description, item.unit, _composition_kind(item), item.reference_base_date,
            costs.get("fit_percentage") if item.result else None,
            result.get("unit_cost") if item.result else None,
            item.transport_unit_cost,
            item.error or "; ".join(used),
        ])
    header = summary.table(columns, rows)
    for offset, item in enumerate(data.compositions, start=1):
        cell = summary.ws.cell(header + offset, 1)
        if item.key in anchors:
            _link(cell, analytic.ws.title, anchors[item.key])
    summary.repeat_header(header, 2)
    summary.note("Clique no código para ver a marcha de cálculo na aba Analíticas.")
    summary.note("Transporte: custo do transporte dos materiais somado no orçamento (UC-10), fora da composição.")
    if data.compositions_truncated:
        summary.note("Lista incompleta: o relatório abre um número limitado de composições.")
    summary.widths([14, 60, 9, 11, 13, 9, 16, 16, 60])


def _analytic_block(sheet: Sheet, item: CompositionSheet, links: list) -> int:
    anchor = sheet.row
    title = f"{item.code} — {item.description}" if item.description else item.code
    cell = sheet.ws.cell(sheet.row, 1, title)
    cell.font = HEADING_FONT
    sheet.row += 1
    used = item.services if item.principal else item.parents
    sheet.ws.cell(
        sheet.row, 1,
        f"{_composition_kind(item)} · unidade {item.unit or '—'} · data-base {item.reference_base_date}"
        + (f" · usada em: {'; '.join(used)}" if used else ""),
    ).font = MUTED
    sheet.row += 1
    if item.result is None:
        sheet.note(f"Não calculada: {item.error}")
        sheet.blank()
        return anchor

    result = item.result
    costs = result.get("costs") or {}
    detail = result.get("detail") or {}
    # Coluna A é a dos códigos (estreita): rótulo na B, valor na D.
    sheet.pairs([("Produção da equipe", costs.get("production"), "qty")], label_column=2, value_column=4)

    equipment = detail.get("equipment") or []
    sheet.heading("A — Equipamentos")
    sheet.table(
        [Col("Código"), Col("Descrição"), Col("Unidade"), Col("Quantidade", "qty"), Col("Utilização", "fraction"),
         Col("Produtivo (R$/h)", "money"), Col("Improdutivo (R$/h)", "money"), Col("Custo horário (R$)", "money")],
        [[line.get("code"), line.get("description"), line.get("unit"), line.get("quantity"), line.get("input_use"),
          line.get("productive_value"), line.get("unproductive_value"), line.get("line_cost")] for line in equipment],
        total=["", "Total equipamentos", "", None, None, None, None, costs.get("equipment_hourly_cost")],
    )
    labor = detail.get("labor") or []
    sheet.heading("B — Mão de obra")
    sheet.table(
        [Col("Código"), Col("Descrição"), Col("Unidade"), Col("Quantidade", "qty"), Col("Salário-hora (R$)", "money"),
         Col("Custo horário (R$)", "money")],
        [[line.get("code"), line.get("description"), line.get("unit"), line.get("quantity"), line.get("monetary_value"),
          line.get("line_cost")] for line in labor],
        total=["", "Total mão de obra", "", None, None, costs.get("labor_hourly_cost")],
    )
    sheet.pairs(
        [
            ("Custo horário de execução (R$)", costs.get("execution_hourly_cost"), "money"),
            ("Custo unitário de execução (R$)", costs.get("execution_unit_cost"), "money"),
            ("FIC", costs.get("fic_percentage"), "fraction"),
            ("Custo do FIC (R$)", costs.get("fic_cost"), "money"),
            ("FIT", costs.get("fit_percentage"), "fraction"),
            ("Custo do FIT (R$)", costs.get("fit_cost"), "money"),
            ("Custo unitário operacional (R$)", costs.get("operational_unit_cost"), "money"),
        ],
        label_column=2,
        value_column=4,
    )
    materials = detail.get("materials") or []
    sheet.heading("C — Materiais")
    sheet.table(
        [Col("Código"), Col("Descrição"), Col("Unidade"), Col("Quantidade", "coef"), Col("Preço unitário (R$)", "money"),
         Col("Custo unitário (R$)", "money")],
        [[line.get("code"), line.get("description"), line.get("unit"), line.get("quantity"), line.get("monetary_value"),
          line.get("line_cost")] for line in materials],
        total=["", "Total materiais", "", None, None, costs.get("materials_cost")],
    )

    references = detail.get("composition_references") or []
    groups: dict[str, list] = {}
    for line in references:
        groups.setdefault(str(line.get("group") or ""), []).append(line)
    for letter, (group, lines) in zip("DEFGHIJ", groups.items()):
        sheet.heading(f"{letter} — {REFERENCE_GROUPS.get(group, group or 'Composições')}")
        first = sheet.row + 1
        sheet.table(
            [Col("Código"), Col("Descrição"), Col("Unidade"), Col("Quantidade", "coef"),
             Col("Custo unitário (R$)", "money"), Col("Custo (R$)", "money")],
            [[line.get("code"), line.get("description"), line.get("unit"), line.get("quantity"),
              line.get("child_unit_cost"), line.get("line_cost")] for line in lines],
            total=["", "Total", "", None, None, sum((number(line.get("line_cost")) or Decimal("0")) for line in lines)],
        )
        for offset, line in enumerate(lines):
            links.append((sheet.ws.cell(first + offset, 1), (str(line.get("code")), item.reference_base_date, Decimal("0"))))

    total = sheet.ws.cell(sheet.row, 2, "Custo unitário total (R$)")
    total.font = BOLD
    total.fill = GRAND_TOTAL_FILL
    total.border = TOTAL_BORDER
    value = sheet.ws.cell(sheet.row, 4, _value(result.get("unit_cost"), "money"))
    value.number_format = FORMATS["money"]
    value.font = BOLD
    value.fill = GRAND_TOTAL_FILL
    value.border = TOTAL_BORDER
    value.alignment = Alignment(horizontal="right")
    sheet.row += 1
    applied = [*(result.get("input_values_applied") or []), *(result.get("compositions_applied") or [])]
    if applied:
        sheet.note(f"Com valor ou estrutura do orçamento no lugar do SICRO: {', '.join(applied)}")
    sheet.blank(2)
    # Impressão: uma composição por página.
    sheet.ws.row_breaks.append(Break(id=sheet.row - 1))
    return anchor


def _bdi(sheet: Sheet, data: ReportData) -> None:
    sheet.title("BDI", "Composição do BDI de cada BDI vinculado ao orçamento")
    if _error(sheet, data, "bdi"):
        return
    bdis = data.screens.get("bdi", {}).get("bdis") or []
    if not bdis:
        sheet.note("Nenhum BDI vinculado ao orçamento.")
    for bdi in bdis:
        sheet.heading(bdi["name"])
        sheet.table(
            [Col("Grupo"), Col("Parcela"), Col("Parâmetro"), Col("% sobre PV", "pct"), Col("% sobre CD", "pct")],
            [[quota.get("group"), quota.get("description"), quota.get("parameter"), quota.get("pv_percent"),
              quota.get("cd_percent")] for quota in bdi.get("quotas") or []],
            total=["Total", "", "", bdi.get("total_pv_percent"), bdi.get("total_cd_percent")],
        )
        sheet.pairs(
            [
                ("BDI sobre o custo direto (%)", bdi.get("bdi_over_cd"), "pct"),
                ("BDI sobre o preço de venda (%)", bdi.get("bdi_over_pv"), "pct"),
                ("PV / CD", bdi.get("pv_over_cd"), "coef"),
            ]
        )
    sheet.widths([30, 50, 18, 14, 14])


def _abc_services(sheet: Sheet, data: ReportData) -> None:
    sheet.title("Curva ABC das composições", "Limites padrão: A até 80 %, B até 95 %")
    if _error(sheet, data, "abc_services"):
        return
    curve = data.screens.get("abc_services") or {}
    sheet.table(
        [Col("Classe"), Col("Quantidade de composições", "int"), Col("Custo (R$)", "money"), Col("Participação (%)", "pct")],
        [[item.get("classification"), item.get("count"), item.get("total_cost"), item.get("participation")]
         for item in curve.get("classes") or []],
        total=["Total", curve.get("composition_count"), curve.get("total_cost"), "100"],
    )
    descriptions = {item.code: item.description for item in data.compositions}
    header = sheet.table(
        [Col("Ordem", "int"), Col("Composição"), Col("Descrição"), Col("Data-base ref."), Col("Quantidade", "qty"),
         Col("Custo unitário (R$)", "money"), Col("Custo total (R$)", "money"), Col("Preço total (R$)", "money"),
         Col("Participação (%)", "pct"), Col("Acumulada (%)", "pct"), Col("Classe"), Col("Serviços")],
        [[item.get("order"), item.get("composition_id"), descriptions.get(item.get("composition_id"), ""),
          item.get("reference_base_date"), item.get("quantity"), item.get("unit_cost"), item.get("total_cost"),
          item.get("total_price"), item.get("participation"), item.get("accumulated_participation"),
          item.get("classification"), ", ".join(item.get("service_codes") or [])] for item in curve.get("items") or []],
    )
    sheet.repeat_header(header, 2)
    sheet.widths([8, 14, 50, 13, 14, 16, 18, 18, 14, 14, 8, 30])


def _abc_inputs(sheet: Sheet, data: ReportData) -> None:
    sheet.title("Curva ABC dos insumos", "Materiais, mão de obra e equipamentos de todas as composições")
    if _error(sheet, data, "abc_inputs"):
        return
    curve = data.screens.get("abc_inputs") or {}
    sheet.pairs(
        [
            ("Custo das composições (R$)", curve.get("compositions_cost"), "money"),
            ("Custo dos insumos (R$)", curve.get("inputs_cost"), "money"),
            ("FIC e FIT (R$)", curve.get("fic_cost"), "money"),
            ("Arredondamentos (R$)", curve.get("rounding"), "money"),
        ],
        label_column=3,
        value_column=5,
    )
    names = {"MA": "Materiais", "MO": "Mão de obra", "EQ": "Equipamentos"}
    for group in curve.get("groups") or []:
        sheet.heading(f"{names.get(group['group'], group['group'])} — R$ total")
        sheet.table(
            [Col("Ordem", "int"), Col("Código"), Col("Descrição"), Col("Unidade"), Col("Quantidade", "qty"),
             Col("Preço unitário (R$)", "money"), Col("Custo total (R$)", "money"), Col("Participação (%)", "pct"),
             Col("Acumulada (%)", "pct"), Col("Classe")],
            [[item.get("order"), item.get("code"), item.get("description"), item.get("unit"), item.get("quantity"),
              item.get("unit_price") if item.get("unit_price") is not None else item.get("productive_price"),
              item.get("total_cost"), item.get("participation"), item.get("accumulated_participation"),
              item.get("classification")] for item in group.get("items") or []],
            total=["", "", "Total", "", None, None, group.get("total_cost"), "100", None, ""],
        )
    sheet.note("Equipamentos: preço unitário produtivo; o custo total soma as horas produtivas e improdutivas.")
    sheet.widths([8, 14, 55, 9, 16, 16, 18, 14, 14, 8])


def _schedule(sheet: Sheet, data: ReportData) -> None:
    sheet.title("Cronograma físico-financeiro")
    if _error(sheet, data, "schedule"):
        return
    screen = data.screens.get("schedule") or {}
    schedule = screen.get("schedule")
    if not schedule:
        sheet.note("O orçamento não tem cronograma gravado.")
        return
    months = schedule.get("months") or []
    month_cols = []
    for month in months:
        month_cols += [Col(f"{month.get('label')} (%)", "pct"), Col(f"{month.get('label')} (R$)", "money")]
    rows = []
    for service in schedule.get("services") or []:
        values = service.get("values") or [None] * len(months)
        row = [service.get("code"), service.get("description"), service.get("unit"), service.get("quantity"),
               service.get("total_value")]
        for percent, value in zip(service.get("percentages") or [], values):
            row += [percent, value]
        rows.append(row)
    totals = schedule.get("totals") or {}
    total = None
    if totals:
        total = ["", "Total no mês", "", None, totals.get("total_value")]
        for percent, value in zip(totals.get("monthly_percentages") or [], totals.get("monthly_values") or []):
            total += [percent, value]
    header = sheet.table(
        [Col("Código"), Col("Descrição"), Col("Unidade"), Col("Quantidade", "qty"), Col("Valor (R$)", "money"),
         *month_cols],
        rows,
        total=total,
    )
    if totals:
        accumulated = ["", "Acumulado", "", None, None]
        for percent, value in zip(totals.get("accumulated_percentages") or [], totals.get("accumulated_values") or []):
            accumulated += [percent, value]
        sheet.row -= 1
        sheet._row(
            [Col(""), Col(""), Col(""), Col("", "qty"), Col("", "money"), *month_cols], accumulated, 1,
            fill=TOTAL_FILL, bold=True,
        )
        sheet.row += 1
    sheet.repeat_header(header, 2)
    # Muitos meses: sem encolher para caber; código e descrição repetem
    # em cada página.
    sheet.ws.print_title_cols = "A:B"
    _issues(sheet, screen.get("issues"))
    sheet.widths([14, 50, 9, 14, 18] + [12, 16] * len(months))


def _mobilization(sheet: Sheet, data: ReportData) -> None:
    sheet.title("Mobilização e desmobilização")
    if _error(sheet, data, "mobilization"):
        return
    screen = data.screens.get("mobilization") or {}
    route = screen.get("route") or {}
    sheet.heading("Rota")
    sheet.pairs(
        [
            ("Origem", route.get("origin")),
            ("Destino", route.get("destination")),
            ("Rodovia não pavimentada (km)", route.get("km_ln"), "km"),
            ("Revestimento primário (km)", route.get("km_rp"), "km"),
            ("Rodovia pavimentada (km)", route.get("km_pv"), "km"),
            ("Distância total (km)", route.get("total_km"), "km"),
            ("Tempo de ida (h)", route.get("one_way_hours"), "qty"),
            ("Carga e descarga (h)", route.get("loading_hours"), "qty"),
        ]
    )
    modes = {"SELF_PROPELLED": "Autopropelido", "TRANSPORTED": "Transportado"}
    sheet.heading("Equipamentos")
    sheet.table(
        [Col("Código"), Col("Descrição"), Col("Quantidade", "qty"), Col("Deslocamento"), Col("Transportador"),
         Col("Horas do transportador", "qty"), Col("Horas do equipamento", "qty"), Col("Custo da viagem (R$)", "money"),
         Col("Mobilização (R$)", "money"), Col("Desmobilização (R$)", "money"), Col("Total (R$)", "money")],
        [[line.get("code"), line.get("description"), line.get("quantity"), modes.get(line.get("mode"), line.get("mode")),
          (line.get("transporter") or {}).get("code"), line.get("transporter_hours"), line.get("equipment_hours"),
          line.get("trip_cost"), line.get("mobilization_cost"), line.get("demobilization_cost"), line.get("total_cost")]
         for line in screen.get("equipments") or []],
        total=["", "Total", None, "", "", None, None, None, screen.get("mobilization_cost"),
               screen.get("demobilization_cost"), screen.get("total_cost")],
    )
    composition = screen.get("composition") or {}
    if composition.get("main_code"):
        sheet.note(f"Composição no orçamento: {composition.get('main_code')} — {composition.get('description', '')}")
    _issues(sheet, screen.get("issues"))
    sheet.widths([30, 50, 12, 15, 14, 14, 14, 16, 16, 16, 16])


def _asphalt(sheet: Sheet, data: ReportData) -> None:
    sheet.title("Materiais asfálticos")
    if _error(sheet, data, "asphalt"):
        return
    screen = data.screens.get("asphalt") or {}
    bdi = screen.get("bdi") or {}
    sheet.pairs(
        [
            ("Mês de referência", screen.get("target_month")),
            ("BDI do material", f"{bdi.get('name')} ({bdi.get('percent')} %)" if bdi else "—"),
            ("Índice de reajuste", (screen.get("adjustment_index") or {}).get("name")),
            ("Destino (obra)", (screen.get("config") or {}).get("destination")),
        ],
        label_column=2,
        value_column=3,
    )
    origins = {origin["id"]: origin for origin in screen.get("origins") or []}
    sheet.heading("Materiais")
    sheet.table(
        [Col("Código"), Col("Descrição"), Col("Unidade"), Col("Preço nas composições (R$)", "money"),
         Col("Origem do preço"), Col("Origem adotada"), Col("Preço posto obra (R$)", "money"),
         Col("Composições próprias")],
        [[material.get("code"), material.get("description"), material.get("unit"), material.get("composition_price"),
          material.get("composition_origin") or material.get("composition_error"),
          (origins.get(material.get("adopted_origin_id")) or {}).get("name"), material.get("adopted_price"),
          _own_codes(material.get("own_composition"))] for material in screen.get("materials") or []],
    )
    sheet.heading("Preço por origem")
    rows = []
    for material in screen.get("materials") or []:
        for result in material.get("origins") or []:
            rows.append([
                material.get("code"), (origins.get(result.get("origin_id")) or {}).get("name"), result.get("anp_month"),
                result.get("anp_price"), result.get("adjustment_factor"), result.get("icms"),
                result.get("price_with_taxes"), result.get("freight"), result.get("freight_with_taxes"),
                result.get("delivered_price"), "Sim" if result.get("adopted") else "", result.get("error"),
            ])
    sheet.table(
        [Col("Material"), Col("Origem"), Col("Mês ANP"), Col("Preço ANP (R$)", "money"), Col("Reajuste", "coef"),
         Col("ICMS (%)", "pct"), Col("Preço c/ impostos (R$)", "money"), Col("Frete (R$)", "money"),
         Col("Frete c/ impostos (R$)", "money"), Col("Posto obra (R$)", "money"), Col("Adotada"), Col("Observação")],
        rows,
    )
    sheet.heading("Origens")
    sheet.table(
        [Col("Origem"), Col("Município/UF"), Col("km LN", "km"), Col("km RP", "km"), Col("km PV", "km"),
         Col("km total", "km")],
        [[origin.get("name"), f"{origin.get('municipality') or ''}/{origin.get('uf') or ''}", origin.get("km_ln"),
          origin.get("km_rp"), origin.get("km_pv"), origin.get("total_km")] for origin in origins.values()],
    )
    for message in screen.get("messages") or []:
        sheet.note(message)
    sheet.widths([14, 45, 12, 16, 16, 30, 18, 18, 18, 18, 10, 40])


def _own_codes(own) -> str:
    if not own:
        return ""
    codes = []
    for key in ("acquisition", "transport", "combined"):
        item = own.get(key) if isinstance(own, dict) else None
        if isinstance(item, dict) and item.get("code"):
            codes.append(f"{item['code']} {item.get('description', '')}".strip())
    return "; ".join(codes)


def _transports(sheet: Sheet, data: ReportData) -> None:
    sheet.title("Transportes", "Massa, DMT e momento de transporte por serviço")
    if _error(sheet, data, "transports"):
        return
    screen = data.screens.get("transports") or {}
    rows = []
    for service in screen.get("services") or []:
        for line in service.get("items") or []:
            transports = line.get("transports") or [{}]
            for transport in transports:
                rows.append([
                    service.get("code"), line.get("item_code"), line.get("item_description"), line.get("item_unit"),
                    line.get("mass"), line.get("dmt"), transport.get("via"), transport.get("transport_code"),
                    transport.get("km"), transport.get("momentum"),
                ])
    header = sheet.table(
        [Col("Serviço"), Col("Material"), Col("Descrição"), Col("Unidade"), Col("Massa (t)", "qty"),
         Col("DMT (km)", "km"), Col("Via"), Col("Transporte"), Col("Distância (km)", "km"), Col("Momento (t·km)", "qty")],
        rows,
    )
    sheet.repeat_header(header, 1)
    sheet.heading("Materiais")
    sheet.table(
        [Col("Material"), Col("Descrição"), Col("Unidade"), Col("Massa (t)", "qty"), Col("Momento (t·km)", "qty"),
         Col("DMT (km)", "km")],
        [[item.get("item_code"), item.get("item_description"), item.get("item_unit"), item.get("mass"),
          item.get("momentum"), item.get("dmt")] for item in screen.get("materials") or []],
    )
    sheet.heading("Momento por transporte")
    sheet.table(
        [Col("Transporte"), Col("Descrição"), Col("Unidade"), Col("Via"), Col("Momento", "qty")],
        [[item.get("transport_code"), item.get("transport_description"), item.get("transport_unit"), item.get("via"),
          item.get("momentum")] for item in screen.get("transports") or []],
    )
    _issues(sheet, screen.get("issues"))
    sheet.widths([14, 14, 45, 9, 14, 12, 8, 14, 14, 16])


def _fit(sheet: Sheet, data: ReportData) -> None:
    sheet.title("FIT — fator de interferência de tráfego")
    if _error(sheet, data, "fit"):
        return
    screen = data.screens.get("fit") or {}
    if not screen.get("configured"):
        sheet.note("O FIT não foi configurado neste orçamento.")
    result = screen.get("result") or {}
    sheet.pairs(
        [
            ("Ano-base", screen.get("base_year")),
            ("Ano de execução", screen.get("target_year")),
            ("Crescimento anual", screen.get("growth_rate"), "fraction"),
            ("Extensão total (km)", result.get("total_km"), "km"),
            ("VMD ponderado", result.get("weighted_vmd"), "qty"),
            ("FIT ponderado (trechos)", result.get("weighted_fit"), "fraction"),
            ("Interferência urbana", result.get("urban_interference"), "fraction"),
            ("FIT", result.get("fit"), "fraction"),
        ]
    )
    sheet.heading("Trechos")
    sheet.table(
        [Col("SNV"), Col("Início"), Col("Fim"), Col("Extensão (km)", "km"), Col("VMD base", "qty"),
         Col("VMD projetado", "qty"), Col("Proporção", "fraction"), Col("FIT", "fraction"), Col("FIT ponderado", "fraction")],
        [[item.get("snv"), item.get("start"), item.get("end"), item.get("length_km"), item.get("base_vmd"),
          item.get("projected_vmd"), item.get("proportion"), item.get("fit"), item.get("weighted_fit")]
         for item in screen.get("stretches") or []],
    )
    sheet.heading("Centros urbanos")
    sheet.table(
        [Col("Cidade"), Col("Perímetro (km)", "km"), Col("Fator", "coef"), Col("Proporção", "fraction"),
         Col("Interferência", "fraction")],
        [[item.get("city"), item.get("perimeter_km"), item.get("factor"), item.get("proportion"),
          item.get("interference")] for item in screen.get("urban_centers") or []],
    )
    sheet.heading("Composições com FIT")
    sheet.table(
        [Col("Serviço"), Col("Composição"), Col("Aplica FIT")],
        [[item.get("service_code"), item.get("composition_id"), "Sim" if item.get("fit_applies") else "Não"]
         for item in screen.get("compositions") or []],
    )
    sheet.widths([28, 18, 18, 14, 14, 14, 14, 14, 14])


SHEETS = {
    "bdi": ("BDI", _bdi),
    "abc_services": ("ABC composições", _abc_services),
    "abc_inputs": ("ABC insumos", _abc_inputs),
    "schedule": ("Cronograma", _schedule),
    "mobilization": ("Mobilização", _mobilization),
    "asphalt": ("Asfálticos", _asphalt),
    "transports": ("Transportes", _transports),
    "fit": ("FIT", _fit),
}


# Abas que cabem em retrato; as demais saem em paisagem.
PORTRAIT = {"Resumo", "BDI"}
# Cronograma com mais meses que isso não encolhe para caber na largura.
FIT_MONTHS = 6
SCHEDULE_SCALE = 55


def _print_setup(ws, footer: str) -> None:
    """A4, largura numa página (altura livre), margens estreitas, nome da
    aba no cabeçalho e "Página X de Y" no rodapé."""
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = "portrait" if ws.title in PORTRAIT else "landscape"
    many_months = ws.title == "Cronograma" and ws.max_column > 5 + 2 * FIT_MONTHS
    ws.sheet_properties.pageSetUpPr.fitToPage = not many_months
    if many_months:
        # Escala fixa: cerca de 6 meses por página, com código e descrição
        # repetidos à esquerda.
        ws.page_setup.scale = SCHEDULE_SCALE
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.page_margins.left = ws.page_margins.right = 0.4
    ws.page_margins.top = ws.page_margins.bottom = 0.6
    ws.page_margins.header = ws.page_margins.footer = 0.3
    ws.print_options.horizontalCentered = True
    ws.oddHeader.center.text = "&A"
    ws.oddHeader.center.size = 9
    ws.oddFooter.left.text = footer.replace("&", "&&")
    ws.oddFooter.left.size = 8
    ws.oddFooter.right.text = "Página &P de &N"
    ws.oddFooter.right.size = 8


def build(data: ReportData) -> bytes:
    workbook = Workbook()
    workbook.remove(workbook.active)
    workbook.properties.title = f"Relatório do orçamento {data.budget.pk}"
    workbook.properties.creator = "Orçamento Infra"
    budget = data.budget
    workbook.report_context = (
        f"{budget.project.code} · {budget.source_file_uf.upper()} · "
        f"Data-base {budget.monetary_base_date:%m/%Y} · "
        f"{budget.get_methodology_display()} · {budget.get_type_system_display()}"
    )

    summary = Sheet(workbook, "Resumo")
    spreadsheet = Sheet(workbook, "Orçamento")
    compositions = analytic = None
    if "compositions" in data.sections:
        compositions = Sheet(workbook, "Composições")
        analytic = Sheet(workbook, "Analíticas")
    for name in data.sections:
        if name in SHEETS:
            title, writer = SHEETS[name]
            writer(Sheet(workbook, title), data)
    if compositions is not None:
        _compositions(compositions, analytic, data)
    _spreadsheet(spreadsheet, data)
    _summary(summary, data)

    budget = data.budget
    footer = f"{budget.project.code} · {budget.description or f'Orçamento {budget.pk}'} · {timezone.localtime():%d/%m/%Y}"
    for ws in workbook.worksheets:
        _print_setup(ws, footer)

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def filename(budget: Budget) -> str:
    stamp = timezone.localtime().strftime("%Y%m%d-%H%M")
    project = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in budget.project.code)
    return f"relatorio-{project}-orcamento-{budget.pk}-{stamp}.xlsx"
