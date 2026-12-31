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
from openpyxl.chart import BarChart, LineChart, Reference, ScatterChart, Series
from openpyxl.worksheet.pagebreak import Break

from app.models import Budget
from app.month_year import month_year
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
    "km6": "#,##0.000000",
    "dec12": "0.000000000000",
    "dec6": "0.000000",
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


def _issues(sheet: Sheet, issues, first_column: int = 1) -> None:
    """`first_column`: a coluna da severidade; a mensagem vai na seguinte,
    que deve ser a mais larga da aba."""
    if not issues:
        return
    if first_column == 1:
        sheet.heading("Avisos do cálculo")
    else:
        sheet.ws.cell(sheet.row, first_column + 1, "Avisos do cálculo").font = HEADING_FONT
        sheet.row += 1
    sheet.table(
        # O código e o item técnico ficam de fora (a mensagem já os nomeia).
        [Col("Severidade"), Col("Mensagem")],
        [
            [issue.get("severity"), issue.get("message")]
            for issue in issues
        ],
        first_column=first_column,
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
            ("Data-base", month_year(budget.monetary_base_date)),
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
        if totals:
            _summary_groups(sheet, data, totals)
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


GROUP_TOTAL_BORDER = Border(top=Side(style="thin", color="94A3B8"), bottom=Side(style="thin", color="94A3B8"))
NO_GROUP = "Sem grupo"


def _service_groups(data: ReportData) -> tuple[dict[int, str], list[str]]:
    """Grupo de cada serviço ("01 - Descrição") e a ordem dos grupos."""
    groups = list(data.budget.service_groups.all())
    names = {group.pk: f"{group.code} - {group.description}" for group in groups}
    by_service = {
        pk: names.get(group_id, NO_GROUP)
        for pk, group_id in data.budget.services.values_list("pk", "group_id")
    }
    return by_service, [names[group.pk] for group in groups]


def _grouped(data: ReportData, budget: dict) -> dict[str, list[dict]]:
    """Serviços calculados por grupo, na ordem dos grupos; "Sem grupo" no fim."""
    group_of, order = _service_groups(data)
    grouped: dict[str, list[dict]] = {}
    for service in budget.get("services") or []:
        pk = int(service["id"]) if str(service.get("id", "")).isdigit() else None
        grouped.setdefault(group_of.get(pk, NO_GROUP), []).append(service)
    names = [name for name in order if name in grouped] + [name for name in grouped if name not in order]
    return {name: grouped[name] for name in names}


def _total(services: list[dict], key: str) -> Decimal:
    return sum((number(service.get(key)) or Decimal("0") for service in services), Decimal("0"))


def _shows_compositions(service: dict) -> bool:
    """Abre as composições do serviço só quando não são a própria linha do
    serviço (mais de uma, outro código ou fator diferente de 1)."""
    compositions = service.get("compositions") or []
    if len(compositions) != 1:
        return bool(compositions)
    only = compositions[0]
    return str(only.get("composition_id")) != str(service.get("code")) or number(only.get("factor")) != 1


def _summary_groups(sheet: Sheet, data: ReportData, budget: dict) -> None:
    """Resumo do orçamento por grupo de serviço (padrão do DNIT)."""
    grouped = _grouped(data, budget)
    total = number(budget.get("total_price")) or _total(
        [service for services in grouped.values() for service in services], "total_price")
    sheet.heading("Resumo por grupo")
    rows = []
    for name, services in grouped.items():
        price = _total(services, "total_price")
        rows.append([name, _total(services, "total_cost"), price, price / total if total else None])
    sheet.table(
        [Col("Grupo"), Col("Custo total (R$)", "money"), Col("Preço total (R$)", "money"),
         Col("% do preço total", "fraction")],
        rows,
        total=["Total Geral", budget.get("total_cost"), budget.get("total_price"), Decimal("1") if total else None],
    )


def _spreadsheet(sheet: Sheet, data: ReportData) -> None:
    """Planilha de preços por grupo de serviço, no padrão do DNIT: grupo na
    primeira coluna, total de cada grupo e total geral."""
    sheet.title("Orçamento", "Planilha de preços unitários por grupo de serviço")
    if data.calculation is None:
        sheet.note(f"O orçamento não foi calculado: {data.calculation_error}")
        return
    budget = data.calculation.get("budget")
    if budget is None:
        sheet.note("O cálculo não trouxe resultado (ver avisos).")
        _issues(sheet, data.calculation.get("issues"))
        return
    columns = [
        Col("Grupo"), Col("Item"), Col("Código"), Col("Descrição"), Col("Unidade"), Col("Data-base ref."),
        Col("Quantidade", "qty"), Col("Custo unitário (R$)", "money"), Col("BDI (%)", "pct"),
        Col("Preço unitário (R$)", "money"), Col("Custo total (R$)", "money"), Col("Preço total (R$)", "money"),
    ]
    labels = dict(data.budget.services.values_list("pk", "label"))
    described = {item.code: item for item in data.compositions if item.principal}
    grouped = _grouped(data, budget)
    names = list(grouped)

    header = sheet.row
    for index, column in enumerate(columns, start=1):
        cell = sheet.ws.cell(header, index, column.header)
        cell.font = BOLD
        cell.fill = HEADER_FILL
        cell.border = HEADER_BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    sheet.ws.row_dimensions[header].height = 30
    sheet.row += 1

    composition_font = Font(size=9, italic=True, color="475569", name="Aptos")
    position = 0
    for name in names:
        first = True
        for service in grouped[name]:
            position += 1
            pk = int(service["id"]) if str(service.get("id", "")).isdigit() else None
            item = str(labels.get(pk) or position)
            sheet._row(columns, [
                name if first else None, item, service.get("code"), service.get("description"), service.get("unit"),
                None, service.get("quantity"), service.get("unit_cost"), None, service.get("unit_price"),
                service.get("total_cost"), service.get("total_price"),
            ], 1)
            if first:
                sheet.ws.cell(sheet.row - 1, 1).font = BOLD
            first = False
            if not _shows_compositions(service):
                continue
            for index, composition in enumerate(service.get("compositions") or [], start=1):
                code = composition.get("composition_id")
                known = described.get(code)
                sheet._row(columns, [
                    None, f"{item}.{index}", code, known.description if known else "", known.unit if known else "",
                    _month(composition.get("reference_base_date")), composition.get("factor"), composition.get("unit_cost"),
                    composition.get("bdi_percent"), composition.get("unit_price"), composition.get("total_cost"),
                    composition.get("total_price"),
                ], 1)
                for column in range(2, len(columns) + 1):
                    sheet.ws.cell(sheet.row - 1, column).font = composition_font
        _group_total(sheet, len(columns), f"{name} Total", _total(grouped[name], "total_cost"),
                     _total(grouped[name], "total_price"), fill=None)
        sheet.blank()
    _group_total(sheet, len(columns), "Total Geral", budget.get("total_cost"), budget.get("total_price"),
                 fill=GRAND_TOTAL_FILL)
    sheet.blank()
    sheet.repeat_header(header, 4)
    note = sheet.ws.cell(sheet.row, 4, "Abaixo do serviço, em itálico, as composições que o formam "
                         "(quantidade = fator), quando não são a própria linha do serviço.")
    note.font = MUTED
    note.alignment = Alignment(wrap_text=True, vertical="top")
    sheet.row += 2
    _issues(sheet, data.calculation.get("issues"), first_column=3)
    sheet.widths([30, 7, 13, 60, 9, 12, 14, 15, 9, 15, 17, 17])


def _group_total(sheet: Sheet, width: int, label: str, cost, price, *, fill) -> None:
    row = sheet.row
    for column in range(1, width + 1):
        cell = sheet.ws.cell(row, column)
        cell.border = TOTAL_BORDER if fill is not None else GROUP_TOTAL_BORDER
        cell.font = BOLD
        if fill is not None:
            cell.fill = fill
    sheet.ws.cell(row, 1, label)
    for column, value in ((width - 1, cost), (width, price)):
        cell = sheet.ws.cell(row, column, _value(value, "money"))
        cell.number_format = FORMATS["money"]
        cell.alignment = Alignment(horizontal="right")
    sheet.row += 1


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

    analytic.title("Composições de custo unitário", "Marcha de cálculo de cada composição, no padrão do SICRO (DNIT)")
    anchors: dict[tuple, int] = {}
    links: list[tuple] = []  # (célula, chave da auxiliar)
    for item in data.compositions:
        anchors[item.key] = _analytic_block(analytic, item, links, data)
    analytic.widths(ANALYTIC_WIDTHS)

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
            item.code, item.description, item.unit, _composition_kind(item), _month(item.reference_base_date),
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


# Composição de custo unitário no padrão do DNIT (SICRO): uma tabela só,
# com as seções A a F, os subtotais em cinza, o custo direto em azul e o
# preço unitário em laranja.
ANALYTIC_COLUMNS = [
    Col("Código"), Col("Descrição"), Col("Unidade"), Col("Quantidade", "coef"), Col("Utilização", "fraction"),
    Col("Custo produtivo (R$/h)", "money"), Col("Custo improdutivo (R$/h)", "money"),
    Col("Preço unitário (R$)", "money"), Col("Custo total (R$)", "money"),
]
ANALYTIC_WIDTHS = [13, 58, 9, 13, 11, 15, 15, 15, 16]
ANALYTIC_LAST = len(ANALYTIC_COLUMNS)
SUBTOTAL_FILL = PatternFill("solid", fgColor="D9D9D9")
DIRECT_FILL = PatternFill("solid", fgColor="BDD7EE")
PRICE_FILL = PatternFill("solid", fgColor="F8CBAD")
SECTION_FILL = PatternFill("solid", fgColor="EEF3F9")
ONERADO_FONT = Font(bold=True, color="C00000", name="Aptos")
SECTIONS = (
    ("D", "Atividades auxiliares", ("AX",), "Custo unitário de atividades auxiliares"),
    ("E", "Tempo fixo", ("TF",), "Custo unitário de tempo fixo"),
    ("F", "Momento de transporte", ("LN", "RP", "PV", "FO"), "Custo unitário de transporte"),
)


def _wrapped_height(text: str, width: float, *, line_height: float = 16, minimum: float = 32) -> float:
    """Altura (pt) de uma linha com `text` quebrado numa coluna de `width`
    caracteres, em negrito 11 pt (cabe ~0,85 caractere por unidade de largura)."""
    per_line = max(int(width * 0.85), 1)
    lines = 0
    for paragraph in str(text).splitlines() or [""]:
        words, current = paragraph.split(), 0
        lines += 1
        for word in words:
            size = len(word) + (1 if current else 0)
            if current and current + size > per_line:
                lines += 1
                current = len(word)
            else:
                current += size
    return max(minimum, lines * line_height + 8)


def _month(value) -> str:
    """'2023-07-01' → 'jul/2023' (padrão das telas)."""
    return month_year(value)


def _band(sheet: Sheet, label: str, value, *, fill, fmt: str = "money", font=BOLD) -> None:
    """Linha de subtotal: rótulo na descrição, valor na última coluna, faixa na largura da tabela."""
    row = sheet.row
    for column in range(1, ANALYTIC_LAST + 1):
        cell = sheet.ws.cell(row, column)
        cell.fill = fill
        cell.border = BODY_BORDER
    label_cell = sheet.ws.cell(row, 2, label)
    label_cell.font = font
    value_cell = sheet.ws.cell(row, ANALYTIC_LAST, _value(value, fmt))
    value_cell.font = font
    value_cell.number_format = FORMATS[fmt]
    value_cell.alignment = Alignment(horizontal="right")
    sheet.row += 1


def _section(sheet: Sheet, letter: str, name: str) -> None:
    for column in range(1, ANALYTIC_LAST + 1):
        sheet.ws.cell(sheet.row, column).fill = SECTION_FILL
    sheet.ws.cell(sheet.row, 1, letter).font = HEADING_FONT
    sheet.ws.cell(sheet.row, 2, name.upper()).font = HEADING_FONT
    sheet.row += 1


def _lines(sheet: Sheet, rows: list[list]) -> int:
    """Linhas de insumo nas colunas da tabela; devolve a primeira linha."""
    first = sheet.row
    for position, values in enumerate(rows):
        sheet._row(ANALYTIC_COLUMNS, values, 1, fill=STRIPE_FILL if position % 2 else None)
    return first


def _prices(data: ReportData, item: CompositionSheet) -> list[dict]:
    """Custo e preço da composição principal no cálculo do orçamento, um por BDI distinto."""
    budget = (data.calculation or {}).get("budget") or {}
    found: dict[tuple, dict] = {}
    for service in budget.get("services") or []:
        for composition in service.get("compositions") or []:
            if composition.get("composition_id") != item.code:
                continue
            if str(composition.get("reference_base_date") or "")[:10] != item.reference_base_date[:10]:
                continue
            key = (str(composition.get("bdi_percent")), str(composition.get("unit_price")))
            found.setdefault(key, composition)
    return list(found.values())


def _analytic_block(sheet: Sheet, item: CompositionSheet, links: list, data: ReportData | None = None) -> int:
    anchor = sheet.row
    result = item.result or {}
    costs = result.get("costs") or {}
    production = costs.get("production")

    # Cabeçalho: código, descrição, produção da equipe e unidade; data-base e regime.
    for column in range(1, ANALYTIC_LAST + 1):
        cell = sheet.ws.cell(anchor, column)
        cell.fill = HEADER_FILL
        cell.border = HEADER_BORDER
    sheet.ws.cell(anchor, 1, item.code).font = HEADING_FONT
    description = sheet.ws.cell(anchor, 2, item.description or "")
    description.font = HEADING_FONT
    description.alignment = Alignment(wrap_text=True, vertical="center")
    sheet.ws.cell(anchor, 3, item.unit or "").font = BOLD
    sheet.ws.cell(anchor, 6, "Produção da equipe").font = BOLD
    produced = sheet.ws.cell(anchor, 8, _value(production, "qty"))
    produced.number_format = FORMATS["qty"]
    produced.font = BOLD
    sheet.ws.cell(anchor, 9, f"{item.unit or ''}/h" if item.unit else "").font = BOLD
    for column in (1, 3, 6, 8, 9):
        sheet.ws.cell(anchor, column).alignment = Alignment(vertical="center")
    # Descrição longa da composição: a linha cresce para mostrar o texto todo
    # (o Excel não ajusta sozinho a altura de linha com texto quebrado).
    sheet.ws.row_dimensions[anchor].height = _wrapped_height(item.description or "", ANALYTIC_WIDTHS[1])
    sheet.row += 1

    used = item.services if item.principal else item.parents
    sheet.ws.cell(sheet.row, 1, _composition_kind(item)).font = MUTED
    sheet.ws.cell(sheet.row, 2, f"Usada em: {'; '.join(used)}" if used else "").font = MUTED
    sheet.ws.cell(sheet.row, 6, "Data-base").font = BOLD
    sheet.ws.cell(sheet.row, 8, _month(item.reference_base_date)).font = BOLD
    budget = data.budget if data is not None else None
    regime = budget.get_type_system_display() if budget is not None and budget.type_system != "NA" else ""
    sheet.ws.cell(sheet.row, 9, regime).font = ONERADO_FONT
    sheet.row += 1
    if item.result is None:
        sheet.note(f"Não calculada: {item.error}")
        sheet.blank()
        sheet.ws.row_breaks.append(Break(id=sheet.row - 1))
        return anchor

    detail = result.get("detail") or {}
    header = sheet.row
    for index, column in enumerate(ANALYTIC_COLUMNS, start=1):
        cell = sheet.ws.cell(header, index, column.header)
        cell.font = BOLD
        cell.fill = HEADER_FILL
        cell.border = HEADER_BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    sheet.ws.row_dimensions[header].height = 44
    sheet.row += 1

    _section(sheet, "A", "Equipamentos")
    _lines(sheet, [
        [line.get("code"), line.get("description"), line.get("unit"), line.get("quantity"), line.get("input_use"),
         line.get("productive_value"), line.get("unproductive_value"), None, line.get("line_cost")]
        for line in detail.get("equipment") or []
    ])
    _band(sheet, "Custo horário de equipamentos", costs.get("equipment_hourly_cost"), fill=SUBTOTAL_FILL)

    _section(sheet, "B", "Mão de obra")
    _lines(sheet, [
        [line.get("code"), line.get("description"), line.get("unit"), line.get("quantity"), None, None, None,
         line.get("monetary_value"), line.get("line_cost")]
        for line in detail.get("labor") or []
    ])
    _band(sheet, "Custo horário de mão de obra", costs.get("labor_hourly_cost"), fill=SUBTOTAL_FILL)
    _band(sheet, "Custo horário de execução", costs.get("execution_hourly_cost"), fill=SUBTOTAL_FILL)
    _band(sheet, "Custo unitário de execução", costs.get("execution_unit_cost"), fill=SUBTOTAL_FILL)
    fic = number(costs.get("fic_percentage"))
    _band(sheet, f"Custo do FIC ({_percent(fic)})", costs.get("fic_cost"), fill=SUBTOTAL_FILL)
    fit = number(costs.get("fit_percentage"))
    _band(sheet, f"Custo do FIT ({_percent(fit)})", costs.get("fit_cost"), fill=SUBTOTAL_FILL)

    _section(sheet, "C", "Material")
    _lines(sheet, [
        [line.get("code"), line.get("description"), line.get("unit"), line.get("quantity"), None, None, None,
         line.get("monetary_value"), line.get("line_cost")]
        for line in detail.get("materials") or []
    ])
    _band(sheet, "Custo unitário de material", costs.get("materials_cost"), fill=SUBTOTAL_FILL)

    references = detail.get("composition_references") or []
    for letter, name, groups, total_label in SECTIONS:
        lines = [line for line in references if str(line.get("group") or "") in groups]
        if not lines:
            continue
        _section(sheet, letter, name)
        first = _lines(sheet, [
            [line.get("code"),
             line.get("description") if len(groups) == 1 else
             f"{line.get('description') or ''} ({REFERENCE_GROUPS.get(str(line.get('group')), '')})",
             line.get("unit"), line.get("quantity"), None, None, None, line.get("child_unit_cost"),
             line.get("line_cost")]
            for line in lines
        ])
        for offset, line in enumerate(lines):
            links.append((sheet.ws.cell(first + offset, 1), (str(line.get("code")), item.reference_base_date, Decimal("0"))))
        _band(
            sheet, total_label, sum((number(line.get("line_cost")) or Decimal("0")) for line in lines),
            fill=SUBTOTAL_FILL,
        )

    _band(sheet, "Custo unitário direto total", result.get("unit_cost"), fill=DIRECT_FILL)
    if item.principal and data is not None:
        for price in _prices(data, item):
            transport = number(price.get("transport_unit_cost")) or Decimal("0")
            if transport:
                _band(sheet, "Transporte dos materiais até a obra (fora da composição)", transport,
                      fill=SUBTOTAL_FILL)
                _band(sheet, "Custo unitário com transporte", price.get("unit_cost"), fill=DIRECT_FILL)
            bdi = number(price.get("bdi_percent"))
            unit_cost = number(price.get("unit_cost")) or Decimal("0")
            unit_price = number(price.get("unit_price")) or Decimal("0")
            if bdi is None:
                _band(sheet, "Sem BDI: o preço é o custo direto", unit_price, fill=PRICE_FILL)
                continue
            _band(sheet, f"Custo do BDI ({_percent(bdi / 100)})", unit_price - unit_cost, fill=PatternFill())
            _band(sheet, "Preço unitário", unit_price, fill=PRICE_FILL)
    applied = [*(result.get("input_values_applied") or []), *(result.get("compositions_applied") or [])]
    if applied:
        # Na coluna da descrição (a A é estreita).
        note = sheet.ws.cell(sheet.row, 2, f"Com valor ou estrutura do orçamento no lugar do SICRO: {', '.join(applied)}")
        note.font = MUTED
        note.alignment = Alignment(wrap_text=True, vertical="top")
        sheet.row += 1
    sheet.blank(2)
    # Impressão: uma composição por página.
    sheet.ws.row_breaks.append(Break(id=sheet.row - 1))
    return anchor


def _percent(fraction) -> str:
    """Fração (0,15) → '15,00 %'."""
    if fraction is None or not isinstance(fraction, Decimal):
        return "—"
    return f"{fraction * 100:,.2f} %".replace(",", "X").replace(".", ",").replace("X", ".")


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


# Gráficos (openpyxl): séries em cores validadas para daltonismo (com
# legenda quando há mais de uma), linhas finas e grade discreta.
CHART_COLORS = ("2F75B5", "C2620A", "2E8B57")
CHART_ROWS = 20  # linhas ocupadas por um gráfico de 9 cm
CHART_WIDTH_CM = 24
CHART_HEIGHT_CM = 9


def _style_chart(chart, title: str, x_title: str, y_title: str) -> None:
    chart.title = title
    chart.x_axis.title = x_title
    chart.y_axis.title = y_title
    chart.width, chart.height = CHART_WIDTH_CM, CHART_HEIGHT_CM
    chart.y_axis.majorGridlines.spPr = None
    chart.x_axis.delete = False
    chart.y_axis.delete = False
    chart.legend.position = "b"


def _line(series, color: str, *, dash: str | None = None) -> None:
    series.graphicalProperties.line.solidFill = color
    series.graphicalProperties.line.width = 22000  # ~1,75 pt
    if dash:
        series.graphicalProperties.line.dashStyle = dash
    series.marker.symbol = "none"
    series.smooth = False


def _place_chart(sheet: Sheet, chart, column: int = 1) -> None:
    sheet.ws.add_chart(chart, f"{get_column_letter(column)}{sheet.row}")
    sheet.row += CHART_ROWS


def _abc_curve_chart(title: str, curves: list[tuple[str, int, int, int, int]]):
    """Curva ABC: participação acumulada (%) pela ordem do item, uma série
    por tabela (nome, aba, linha do cabeçalho, quantidade, coluna da ordem
    e coluna da acumulada estão em `curves`)."""
    chart = ScatterChart()
    _style_chart(chart, title, "Ordem do item (do maior custo ao menor)", "Participação acumulada (%)")
    chart.style = 13
    chart.y_axis.scaling.min = 0
    chart.y_axis.scaling.max = 100
    chart.y_axis.majorUnit = 20
    chart.x_axis.scaling.min = 0
    for index, (name, ws, header, count, order_col, accumulated_col) in enumerate(curves):
        xs = Reference(ws, min_col=order_col, min_row=header + 1, max_row=header + count)
        ys = Reference(ws, min_col=accumulated_col, min_row=header + 1, max_row=header + count)
        series = Series(ys, xs, title=name)
        _line(series, CHART_COLORS[index % len(CHART_COLORS)], dash=("dash" if index == 2 else None))
        chart.series.append(series)
    if len(curves) == 1:
        chart.legend = None
    return chart


def _abc_services(sheet: Sheet, data: ReportData) -> None:
    sheet.title("Curva ABC das composições", "Limites padrão: A até 80 %, B até 95 %")
    if _error(sheet, data, "abc_services"):
        return
    curve = data.screens.get("abc_services") or {}
    classes = curve.get("classes") or []
    classes_header = sheet.table(
        [Col("Classe"), Col("Quantidade de composições", "int"), Col("Custo (R$)", "money"), Col("Participação (%)", "pct")],
        [[item.get("classification"), item.get("count"), item.get("total_cost"), item.get("participation")]
         for item in classes],
        total=["Total", curve.get("composition_count"), curve.get("total_cost"), "100"],
    )
    items = curve.get("items") or []
    chart_row = None
    if items:
        sheet.heading("Gráficos")
        chart_row = sheet.row
        sheet.row += CHART_ROWS
    descriptions = {item.code: item.description for item in data.compositions}
    header = sheet.table(
        [Col("Ordem", "int"), Col("Composição"), Col("Descrição"), Col("Data-base ref."), Col("Quantidade", "qty"),
         Col("Custo unitário (R$)", "money"), Col("Custo total (R$)", "money"), Col("Preço total (R$)", "money"),
         Col("Participação (%)", "pct"), Col("Acumulada (%)", "pct"), Col("Classe"), Col("Serviços")],
        [[item.get("order"), item.get("composition_id"), descriptions.get(item.get("composition_id"), ""),
          _month(item.get("reference_base_date")), item.get("quantity"), item.get("unit_cost"), item.get("total_cost"),
          item.get("total_price"), item.get("participation"), item.get("accumulated_participation"),
          item.get("classification"), ", ".join(item.get("service_codes") or [])] for item in items],
    )
    sheet.repeat_header(header, 2)
    if chart_row is not None:
        end = sheet.row
        sheet.row = chart_row
        curve_chart = _abc_curve_chart("Curva ABC das composições", [("Composições", sheet.ws, header, len(items), 1, 10)])
        curve_chart.width = 16
        sheet.ws.add_chart(curve_chart, f"A{chart_row}")
        if classes:
            sheet.ws.add_chart(_abc_classes_chart(sheet.ws, classes_header, len(classes)), f"E{chart_row}")
        sheet.row = end
    sheet.widths([8, 14, 50, 13, 14, 16, 18, 18, 14, 14, 8, 30])


def _abc_classes_chart(ws, header: int, count: int):
    """Custo por classe (A, B, C), em barras."""
    chart = BarChart()
    chart.type = "col"
    _style_chart(chart, "Custo por classe (R$)", "Classe", "Custo (R$)")
    chart.width = 12
    chart.gapWidth = 80
    chart.add_data(Reference(ws, min_col=3, min_row=header, max_row=header + count), titles_from_data=True)
    chart.set_categories(Reference(ws, min_col=1, min_row=header + 1, max_row=header + count))
    chart.series[0].graphicalProperties.solidFill = CHART_COLORS[0]
    chart.series[0].graphicalProperties.line.noFill = True
    chart.y_axis.numFmt = "#,##0"
    chart.legend = None
    return chart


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
    groups = [group for group in curve.get("groups") or [] if group.get("items")]
    chart_row = None
    if groups:
        sheet.heading("Gráfico")
        chart_row = sheet.row
        sheet.row += CHART_ROWS
    curves = []
    for group in curve.get("groups") or []:
        sheet.heading(f"{names.get(group['group'], group['group'])} — R$ total")
        if group.get("items"):
            curves.append((names.get(group["group"], group["group"]), sheet.ws, sheet.row, len(group["items"]), 1, 9))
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
    if chart_row is not None and curves:
        sheet.ws.add_chart(_abc_curve_chart("Curva ABC dos insumos, por grupo", curves), f"A{chart_row}")
    sheet.widths([8, 14, 55, 9, 16, 16, 18, 14, 14, 8])


# Grupos de insumo do SICRO (como nas planilhas do DNIT).
INPUT_SHEETS = (
    ("MO", "Mão de obra", "Custo da mão de obra", "30"),
    ("MA", "Materiais", "Custo dos materiais", "40"),
    ("EQ", "Equipamentos", "Custo dos equipamentos", "20"),
)


def _input_sheets(workbook: Workbook, data: ReportData) -> None:
    """Uma aba por grupo de insumo, no padrão do DNIT: item, grupo, origem,
    estado, publicação, código, descrição, unidade e custo."""
    screen = data.screens.get("inputs") or {}
    groups = {group.get("group"): group for group in screen.get("groups") or []}
    origins = screen.get("origins") or {}
    budget = data.budget
    regime = budget.get_type_system_display().lower() if budget.type_system != "NA" else ""
    for group_code, sheet_title, title, sicro_group in INPUT_SHEETS:
        sheet = Sheet(workbook, sheet_title)
        sheet.title(title, "Insumos de todas as composições do orçamento, com a origem do valor")
        if _error(sheet, data, "inputs"):
            continue
        items = sorted((groups.get(group_code) or {}).get("items") or [], key=lambda item: str(item.get("code")))
        if group_code == "EQ":
            prices = [Col(f"Custo produtivo {regime} (R$/h)".replace("  ", " "), "qty"),
                      Col(f"Custo improdutivo {regime} (R$/h)".replace("  ", " "), "qty")]
        elif group_code == "MO":
            prices = [Col(f"Custo produtivo {regime} (R$)".replace("  ", " "), "qty")]
        else:
            prices = [Col("Preço unitário (R$)", "qty")]
        columns = [Col("Item", "int"), Col("Grupo"), Col("Origem"), Col("Estado"), Col("Publicação"), Col("Código"),
                   Col("Descrição"), Col("Unidade"), *prices]
        rows = []
        for position, item in enumerate(items, start=1):
            origin = origins.get(item.get("code"))
            sicro = origin is None
            if group_code == "EQ":
                values = [item.get("productive_price"), item.get("unproductive_price")]
            else:
                values = [item.get("unit_price")]
            rows.append([
                position, sicro_group if sicro else "", "SICRO" if sicro else origin["origin"],
                budget.source_file_uf.upper() if sicro else "",
                month_year(budget.monetary_base_date) if sicro else origin.get("published", ""),
                item.get("code"), item.get("description"), item.get("unit"), *values,
            ])
        if not rows:
            sheet.note("Nenhum insumo deste grupo nas composições do orçamento.")
        else:
            header = sheet.table(columns, rows)
            sheet.repeat_header(header, 0)
            for row in range(header + 1, header + 1 + len(rows)):
                for column in (1, 2, 3, 4, 5, 6, 8):
                    sheet.ws.cell(row, column).alignment = Alignment(horizontal="center", vertical="top")
        note = sheet.ws.cell(sheet.row, 7, "Origem: SICRO (UF e data-base do orçamento), Próprio (item próprio), "
                             "Informado ou Cotação (valor do orçamento) e ANP (material asfáltico).")
        note.font = MUTED
        note.alignment = Alignment(wrap_text=True, vertical="top")
        sheet.row += 1
        sheet.widths([7, 8, 11, 8, 12, 12, 70, 9, *([20] * len(prices))])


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
    if totals and months:
        _s_curve(sheet, months, totals)
    _issues(sheet, screen.get("issues"))
    sheet.widths([14, 50, 9, 14, 18] + [12, 16] * len(months))


def _s_curve(sheet: Sheet, months: list[dict], totals: dict) -> None:
    """Curva S: execução no mês (barras) e acumulada (linha), em % do valor
    total, num só eixo; a tabela ao lado é a fonte do gráfico."""
    sheet.blank()
    sheet.ws.row_breaks.append(Break(id=sheet.row - 1))
    sheet.heading("Curva S")
    monthly = totals.get("monthly_percentages") or []
    accumulated = totals.get("accumulated_percentages") or []
    monthly_values = totals.get("monthly_values") or []
    accumulated_values = totals.get("accumulated_values") or []
    rows = [
        [month.get("label"), monthly[index] if index < len(monthly) else None,
         accumulated[index] if index < len(accumulated) else None,
         monthly_values[index] if index < len(monthly_values) else None,
         accumulated_values[index] if index < len(accumulated_values) else None]
        for index, month in enumerate(months)
    ]
    header = sheet.table(
        [Col("Mês"), Col("No mês (%)", "pct"), Col("Acumulado (%)", "pct"), Col("No mês (R$)", "money"),
         Col("Acumulado (R$)", "money")],
        rows,
    )
    ws, count = sheet.ws, len(rows)
    categories = Reference(ws, min_col=1, min_row=header + 1, max_row=header + count)
    bars = BarChart()
    bars.type = "col"
    _style_chart(bars, "Curva S — execução física-financeira (%)", "Mês", "% do valor total")
    bars.gapWidth = 60
    bars.add_data(Reference(ws, min_col=2, min_row=header, max_row=header + count), titles_from_data=True)
    bars.set_categories(categories)
    bars.series[0].graphicalProperties.solidFill = "9DC3E6"
    bars.series[0].graphicalProperties.line.noFill = True
    line = LineChart()
    line.add_data(Reference(ws, min_col=3, min_row=header, max_row=header + count), titles_from_data=True)
    line.set_categories(categories)
    _line(line.series[0], CHART_COLORS[0])
    bars.y_axis.scaling.min = 0
    bars.y_axis.scaling.max = 100
    bars.y_axis.majorUnit = 20
    # Mesmo eixo de % para as duas séries (sem segundo eixo).
    line.y_axis.axId = bars.y_axis.axId
    bars += line
    sheet.ws.add_chart(bars, f"A{sheet.row}")
    sheet.row += CHART_ROWS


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
    config = screen.get("config") or {}
    indexes = screen.get("indexes") or {}
    acquisition = indexes.get("acquisition") or {}
    sheet.pairs(
        [
            ("Mês de referência", screen.get("target_month")),
            ("BDI do material", f"{bdi.get('name')} ({bdi.get('percent')} %)" if bdi else "—"),
            *[(f"Reajuste da aquisição ({family.get('name')})", (acquisition.get(family.get("code")) or {}).get("label"))
              for family in screen.get("families") or []],
            ("Reajuste do transporte", (indexes.get("transport") or {}).get("label")),
            ("PIS / COFINS (%)", f"{config.get('pis_percent')} / {config.get('cofins_percent')}"),
            ("Destino (obra)", config.get("destination")),
        ],
        label_column=2,
        value_column=3,
    )
    origins = {origin["id"]: origin for origin in screen.get("origins") or []}
    sheet.heading("Materiais do SICRO (vínculo com a ANP)")
    sheet.table(
        [Col("Código"), Col("Descrição"), Col("Unidade"), Col("Produto ANP"),
         Col("Preço nas composições (R$)", "money"), Col("Origem do preço"), Col("Composições próprias")],
        [[material.get("code"), material.get("description"), material.get("unit"), material.get("anp_product_name"),
          material.get("composition_price"), material.get("composition_origin") or material.get("composition_error"),
          _own_codes(material.get("own_composition"))] for material in screen.get("materials") or []],
    )
    sheet.heading("Preço por produto da ANP e origem (R$/t)")
    rows = []
    for product in screen.get("products") or []:
        for result in product.get("origins") or []:
            rows.append([
                product.get("name"), (origins.get(result.get("origin_id")) or {}).get("name"), result.get("anp_month"),
                result.get("anp_price"), result.get("adjustment_factor"), result.get("icms"), result.get("tax_rate"),
                result.get("price_with_taxes"), result.get("freight_base"), result.get("freight_factor"),
                result.get("toll"), result.get("freight_with_taxes"),
                result.get("delivered_price"), "Sim" if result.get("adopted") else "", result.get("error"),
            ])
    sheet.table(
        [Col("Produto ANP"), Col("Origem"), Col("Mês ANP"), Col("Preço ANP (R$)", "money"), Col("Reajuste", "coef"),
         Col("ICMS (%)", "pct"), Col("ICMS + PIS + COFINS (%)", "pct"), Col("Aquisição c/ BDI (R$)", "money"),
         Col("Frete 07/2014 (R$)", "money"), Col("Reajuste frete", "coef"), Col("Pedágio (R$)", "money"),
         Col("Transporte c/ BDI (R$)", "money"), Col("Posto obra (R$)", "money"), Col("Adotada"), Col("Observação")],
        rows,
    )
    sheet.note("Portaria DNIT 1977/2017: frete (R$/t, 07/2014) = 26,939 + 0,253 × km pavimentada + 0,299 × km "
               "revestimento primário + 0,412 × km leito natural.")
    sheet.heading("Origens")
    sheet.table(
        [Col("Origem"), Col("Município/UF"), Col("km LN", "km"), Col("km RP", "km"), Col("km PV", "km"),
         Col("km total", "km"), Col("Pedágio (R$/t)", "money")],
        [[origin.get("name"), f"{origin.get('municipality') or ''}/{origin.get('uf') or ''}", origin.get("km_ln"),
          origin.get("km_rp"), origin.get("km_pv"), origin.get("total_km"), origin.get("toll")]
         for origin in origins.values()],
    )
    for message in screen.get("messages") or []:
        sheet.note(message)
    _site_map_section(sheet, screen.get("site_map"))
    sheet.widths([14, 45, 12, 16, 16, 30, 18, 18, 18, 14, 14, 18, 18, 10, 40])


def _canteiro(sheet: Sheet, data: ReportData) -> None:
    sheet.title("Instalação de canteiro", "Manual de Custos de Infraestrutura de Transportes, Vol. 06 (3.6.4)")
    if _error(sheet, data, "canteiro"):
        return
    screen = data.screens.get("canteiro") or {}
    canteiro = screen.get("canteiro")
    if not canteiro:
        sheet.note("O orçamento não tem canteiro gravado.")
        _site_map_section(sheet, screen.get("site_map"))
        sheet.widths([44, 30, 18, 14, 16])
        return
    sources = {"SNV": "domínios do SNV", "MANUAL": "informada", "EXTENSION": "extensão ÷ 100 km"}
    sheet.heading("Parâmetros")
    sheet.pairs(
        [
            ("Natureza do canteiro", canteiro.get("nature_label") or canteiro.get("nature")),
            ("Prazo da obra (P, meses)", canteiro.get("duration_months"), "int"),
            (f"Extensão do segmento (km, {sources.get(canteiro.get('segment_length_source'), '—')})",
             canteiro.get("segment_length_km"), "km"),
            (f"Coeficiente de proporcionalidade (Cp, {sources.get(canteiro.get('cp_source'), '—')})",
             canteiro.get("cp"), "coef"),
            ("Relação AC / AT", canteiro.get("covered_land_ratio"), "qty"),
            ("FEAT", canteiro.get("feat"), "qty"),
            ("k2", canteiro.get("k2"), "qty"),
            ("Vida útil do contêiner (n, meses)", canteiro.get("container_life_months"), "int"),
            ("CMCC da UF (R$/m²)", canteiro.get("cmcc"), "money"),
            ("Fonte do CMCC", canteiro.get("cmcc_source") or "—"),
            ("Área coberta edificada (AC, m²)", canteiro.get("covered_area_m2"), "money"),
            ("Área do terreno (AT, m²)", canteiro.get("land_area_m2"), "money"),
        ]
    )
    installations = canteiro.get("installations") or []
    sheet.heading("Instalações")
    if installations:
        sheet.table(
            [Col("Instalação"), Col("Tipo de contêiner"), Col("Área unitária (m²)", "money"), Col("Quantidade", "qty"),
             Col("Área total (m²)", "money")],
            [[item.get("installation_name"), " ".join(filter(None, [item.get("container_code"),
                                                                    item.get("container_description")])),
              item.get("unit_area_m2"), item.get("quantity"), item.get("total_area_m2")] for item in installations],
            total=["Área coberta edificada (AC)", "", None, None, canteiro.get("covered_area_m2")],
        )
    else:
        sheet.note("Nenhuma instalação informada.")
    composition = canteiro.get("composition") or {}
    if composition.get("code"):
        sheet.note(f"Composição no orçamento: {composition.get('code')} — {composition.get('description') or ''}")
    for problem in composition.get("missing") or []:
        sheet.note(str(problem))
    _site_map_section(sheet, screen.get("site_map"))
    sheet.widths([44, 30, 18, 14, 16])


def _local_administration(sheet: Sheet, data: ReportData) -> None:
    sheet.title(
        "Administração local", "Manual de Custos de Infraestrutura de Transportes, Vol. 07 (conservação rodoviária)"
    )
    if _error(sheet, data, "local_administration"):
        return
    screen = (data.screens.get("local_administration") or {}).get("administration")
    widths = [30, 12, 52, 14, 16, 16, 10, 16, 40]
    if not screen:
        sheet.note("O orçamento não tem administração local gravada.")
        sheet.widths(widths)
        return
    manual = screen.get("workers_source") == "MANUAL"
    basis = "pico do histograma" if manual and screen.get("workers_basis") == "PEAK" else "média mensal"
    origin = "digitada" if manual else "estimada pelas horas do orçamento"
    lanes = "digitado" if screen.get("manual_lane_km") else "extensão × 2 + pista dupla × 2 + terceiras faixas"
    sheet.heading("Parâmetros")
    sheet.pairs(
        [
            ("Prazo da obra (meses)", screen.get("duration_months"), "int"),
            ("Extensão do segmento (km)", screen.get("segment_length_km"), "km"),
            ("Pista dupla (km)", screen.get("dual_carriageway_km"), "km"),
            ("Terceiras faixas (km)", screen.get("third_lane_km"), "km"),
            (f"km de faixa ({lanes})", screen.get("lane_km"), "km"),
            ("Coeficiente da equipe de produção (Equação 1)", screen.get("linked_coefficient"), "coef"),
            (f"Mão de obra ordinária ({origin}, {basis})",
             screen.get("manual_workers") if manual else screen.get("estimated_workers"), "qty"),
            ("Profissionais no mês de pico (Equação 18)", screen.get("peak_workers"), "qty"),
            ("Controle tecnológico (equipes × mês)", screen.get("laboratory_teams"), "coef"),
            ("Manejo florestal (técnicos × mês)", screen.get("forestry_teams"), "coef"),
            ("Custos diversos (sobre as demais parcelas)", screen.get("miscellaneous"), "qty"),
        ]
    )
    sheet.heading("Dimensionamento")
    sheet.table(
        [Col("Parcela"), Col("Código"), Col("Descrição"), Col("Fonte"), Col("Referência/mês", "coef"),
         Col("Adotada/mês", "coef"), Col("Unidade"), Col("Total no prazo", "coef"), Col("Observação")],
        [
            [line["parcel_label"], line["code"], line["description"], line["source"], line["reference_quantity"],
             line["quantity"], line["unit"], line["total"],
             "; ".join(filter(None, [
                 "motorista incluído no veículo" if line["driver_included"] else "",
                 f"no lugar de {line['reference_code']}" if line["code"] != line["reference_code"] else "",
                 line["justification"],
             ]))]
            for line in screen.get("lines") or []
        ],
    )
    names = {family["key"]: family for family in screen.get("families") or []}
    services = {service["id"]: service for service in screen.get("services") or []}
    if screen.get("controls"):
        sheet.heading("Serviços associados às famílias do manual")
        sheet.table(
            [Col("Serviço"), Col("Tabela"), Col("Família"), Col("Unidade"), Col("Quantidade", "qty"),
             Col("Conversão", "coef"), Col("Produção/h", "coef"), Col("Equipes × mês", "coef")],
            [
                [control["service_code"], names[control["family"]]["source"], names[control["family"]]["name"],
                 (services.get(control["service_id"]) or {}).get("unit"),
                 (services.get(control["service_id"]) or {}).get("quantity"), control["conversion_factor"],
                 control["hourly_production"], control["teams"]]
                for control in screen["controls"]
            ],
        )
    composition = screen.get("composition") or {}
    if composition.get("code"):
        sheet.note(f"Composição no orçamento: {composition['code']} — {composition.get('description') or ''}")
    if composition.get("outdated"):
        sheet.note("A composição no orçamento está desatualizada em relação a este dimensionamento.")
    for problem in composition.get("missing") or []:
        sheet.note(f"Falta {problem}.")
    sheet.widths(widths)


# Origens ligadas ao canteiro no mapa (Portaria DNIT 1977/2017, art. 5º: as 3 mais próximas).
NEAREST_ORIGINS = 3
ORIGIN_KINDS = {"refinaria": "Refinaria", "distribuidora": "Distribuidora"}


def _site_points(site_map: dict):
    """Centro (canteiro) e pontos do mapa, como na tela: estações do NER
    vinculado (no ponto dele) e as origens, com as 3 mais próximas ligadas."""
    from reports.ner_map import MapPoint, straight_km

    site = site_map.get("site") or {}
    if site.get("latitude") in (None, "") or site.get("longitude") in (None, ""):
        return None, [], []
    center = (float(site["latitude"]), float(site["longitude"]))
    points = []
    ner = site_map.get("ner")
    if ner and abs(float(ner["latitude"]) - center[0]) < 5e-7 and abs(float(ner["longitude"]) - center[1]) < 5e-7:
        for station in ner.get("stations") or []:
            points.append(MapPoint(
                float(station["latitude"]), float(station["longitude"]),
                f"{station.get('code')} · NERE {str(station.get('nere', '')).replace('.', ',')}", "station",
                line=True, distance_km=station.get("distance_km"),
            ))
    origins = []
    for origin in site_map.get("origins") or []:
        if origin.get("latitude") in (None, "") or origin.get("longitude") in (None, ""):
            continue
        lat, lon = float(origin["latitude"]), float(origin["longitude"])
        origins.append((straight_km(center[0], center[1], lat, lon), origin, lat, lon))
    origins.sort(key=lambda item: item[0])
    for position, (km, origin, lat, lon) in enumerate(origins):
        kind = origin.get("kind") if origin.get("kind") in ORIGIN_KINDS else "outra"
        points.append(MapPoint(lat, lon, origin.get("name") or "", kind, line=position < NEAREST_ORIGINS,
                               distance_km=km))
    return center, points, origins[:NEAREST_ORIGINS]


def _site_map_section(sheet: Sheet, site_map: dict | None) -> None:
    """Mapa do canteiro de obras (o mesmo das telas do canteiro, dos
    asfálticos e do NER), numa página nova, e as origens mais próximas."""
    if site_map is None:
        return
    sheet.blank()
    sheet.ws.row_breaks.append(Break(id=sheet.row - 1))
    sheet.heading("Mapa do canteiro de obras")
    center, points, nearest = _site_points(site_map)
    if center is None:
        sheet.note("O ponto do canteiro de obras não foi marcado no mapa.")
        return
    from reports.ner_map import openstreetmap_url

    if not _site_map_image(sheet, center, points):
        sheet.note("O mapa não pôde ser desenhado neste servidor.")
    sheet.pairs([("Latitude do canteiro", Decimal(str(center[0])), "dec6"),
                 ("Longitude do canteiro", Decimal(str(center[1])), "dec6")])
    cell = sheet.ws.cell(sheet.row - 1, 1, "Abrir o canteiro no OpenStreetMap")
    cell.hyperlink = openstreetmap_url(center[0], center[1])
    cell.font = LINK
    sheet.row += 1
    if nearest:
        sheet.heading("Origens mais próximas do canteiro (linha reta)")
        sheet.table(
            [Col("Origem"), Col("Tipo"), Col("Município/UF"), Col("Distância em linha reta (km)", "km")],
            [[origin.get("name"), ORIGIN_KINDS.get(origin.get("kind"), origin.get("kind") or "—"),
              "/".join(filter(None, [origin.get("municipality"), origin.get("uf")])), Decimal(str(round(km, 3)))]
             for km, origin, _, _ in nearest],
        )
    for message in site_map.get("messages") or []:
        sheet.note(message)


def _site_map_image(sheet: Sheet, center, points) -> bool:
    try:
        from openpyxl.drawing.image import Image

        from reports.ner_map import (
            DISTRIBUTOR, OTHER_ORIGIN, REFINERY, STATION, MapLegend, render_map,
        )

        legend = [
            MapLegend("station", "Estação pluviométrica (NER)", STATION),
            MapLegend("refinaria", "Refinaria", REFINERY),
            MapLegend("distribuidora", "Distribuidora", DISTRIBUTOR),
            MapLegend("outra", "Outra origem", OTHER_ORIGIN),
        ]
        image = Image(BytesIO(render_map(center, "Canteiro de obras", points, legend)))
    except Exception:  # noqa: BLE001 - sem Pillow ou dados ruins: a aba sai sem o mapa
        return False
    image.width, image.height = SITE_MAP_SIZE
    sheet.ws.add_image(image, f"A{sheet.row}")
    sheet.row += SITE_MAP_ROWS
    return True


# Mapa do canteiro: cabe numa página em paisagem com o título da aba.
SITE_MAP_SIZE = (840, 560)
SITE_MAP_ROWS = 29


def _own_codes(own) -> str:
    if not own:
        return ""
    codes = []
    for key in ("acquisition", "transport", "combined"):
        item = own.get(key) if isinstance(own, dict) else None
        if isinstance(item, dict) and item.get("code"):
            codes.append(f"{item['code']} {item.get('description', '')}".strip())
    return "; ".join(codes)


VIA_NAMES = {"LN": "Leito natural", "PV": "Pavimentado", "RP": "Revestimento primário", "FO": "Ferrovia"}


def _transport_summary(sheet: Sheet, transports: list[dict]) -> int:
    """Resumo do transporte no padrão do DNIT: momento total de cada
    composição de transporte, por tipo de via (grupo numa linha própria)."""
    columns = [Col("Grupo"), Col("Código"), Col("Descrição transporte"), Col("Unidade"), Col("Total", "qty")]
    header = sheet.row
    for index, column in enumerate(columns, start=1):
        cell = sheet.ws.cell(header, index, column.header)
        cell.font = BOLD
        cell.fill = HEADER_FILL
        cell.border = HEADER_BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    sheet.ws.row_dimensions[header].height = 22
    sheet.row += 1
    order = list(VIA_NAMES)
    by_via: dict[str, list[dict]] = {}
    for item in transports:
        by_via.setdefault(str(item.get("via") or ""), []).append(item)
    for via in sorted(by_via, key=lambda via: (order.index(via) if via in order else len(order), via)):
        group = sheet.ws.cell(sheet.row, 1, VIA_NAMES.get(via, via or "Sem via").upper())
        group.font = BOLD
        sheet.row += 1
        for item in sorted(by_via[via], key=lambda item: str(item.get("transport_code"))):
            sheet._row(columns, [None, item.get("transport_code"), item.get("transport_description"),
                                 item.get("transport_unit"), item.get("momentum")], 1)
            sheet.ws.cell(sheet.row - 1, 2).alignment = Alignment(horizontal="center", vertical="top")
            sheet.ws.cell(sheet.row - 1, 4).alignment = Alignment(horizontal="center", vertical="top")
    sheet.blank()
    return header


def _transports(sheet: Sheet, data: ReportData) -> None:
    sheet.title("Resumo do transporte", "Momento de transporte por composição e tipo de via; abaixo, por serviço")
    if _error(sheet, data, "transports"):
        return
    screen = data.screens.get("transports") or {}
    transports = screen.get("transports") or []
    if transports:
        header = _transport_summary(sheet, transports)
        sheet.repeat_header(header, 0)
    else:
        sheet.note("Nenhum transporte calculado para o orçamento.")
    rows = []
    for service in screen.get("services") or []:
        for line in service.get("items") or []:
            for transport in line.get("transports") or [{}]:
                rows.append([
                    service.get("code"), line.get("item_code"), line.get("item_description"), line.get("item_unit"),
                    line.get("mass"), line.get("dmt"), VIA_NAMES.get(transport.get("via"), transport.get("via")),
                    transport.get("transport_code"), transport.get("km"), transport.get("momentum"),
                ])
    if rows:
        sheet.heading("Momento por serviço")
        first = sheet.row + 1
        sheet.table(
            [Col("Serviço"), Col("Material"), Col("Descrição"), Col("Unidade"), Col("Massa (t)", "qty"),
             Col("DMT (km)", "km"), Col("Via"), Col("Transporte"), Col("Distância (km)", "km"),
             Col("Momento (t·km)", "qty")],
            rows,
        )
        for row in range(first, first + len(rows)):
            sheet.ws.cell(row, 7).alignment = Alignment(horizontal="left", vertical="top", indent=1)
    materials = screen.get("materials") or []
    if materials:
        sheet.heading("Materiais")
        sheet.table(
            [Col("Material"), Col("Descrição"), Col("Unidade"), Col("Massa (t)", "qty"), Col("DMT (km)", "km"),
             Col("Momento (t·km)", "qty")],
            [[item.get("item_code"), item.get("item_description"), item.get("item_unit"), item.get("mass"),
              item.get("dmt"), item.get("momentum")] for item in materials],
            first_column=2,
        )
    _issues(sheet, screen.get("issues"), first_column=2)
    sheet.widths([27, 12, 75, 9, 16, 12, 24, 12, 14, 16])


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


def _ner(sheet: Sheet, data: ReportData) -> None:
    sheet.title(
        "NER — memória de cálculo",
        "Número de roçadas por ano (DNIT 182/2018 - PRO), pela ponderação do inverso da distância",
    )
    if _error(sheet, data, "ner"):
        return
    screen = data.screens.get("ner") or {}
    calculation = screen.get("calculation")
    if not calculation:
        sheet.note("Nenhum cálculo de NER está vinculado a este orçamento.")
        sheet.widths([44])
        return
    location = calculation.get("location") or {}
    sheet.heading("Local")
    sheet.pairs(
        [
            ("Nome", location.get("name") or "—"),
            ("Descrição", location.get("description") or "—"),
            ("Latitude", location.get("latitude"), "dec6"),
            ("Longitude", location.get("longitude"), "dec6"),
        ]
    )
    if location.get("latitude") is not None and location.get("longitude") is not None:
        from reports.ner_map import openstreetmap_url

        cell = sheet.ws.cell(sheet.row - 1, 1, "Abrir o local no OpenStreetMap")
        cell.hyperlink = openstreetmap_url(location["latitude"], location["longitude"])
        cell.font = LINK
        sheet.row += 1

    stations = calculation.get("stations") or []
    sheet.heading("Estações pluviométricas usadas")
    sheet.table(
        [Col("Código"), Col("Estação"), Col("Latitude", "dec6"), Col("Longitude", "dec6"),
         Col("NERE", "pct"), Col("Distância dᵢ (km)", "km6"), Col("Peso pᵢ = 1/dᵢ", "dec12"),
         Col("NEREᵢ × pᵢ", "dec12"), Col("Participação pᵢ/Σp", "fraction")],
        [[item.get("station_code"), item.get("station_name"), item.get("latitude"),
          item.get("longitude"), item.get("nere"), item.get("distance_km"), item.get("weight"),
          item.get("weighted_nere"), _share(item.get("weight"), calculation.get("sum_weights"))]
         for item in stations],
        total=["Somatório", "", "", "", "", "", calculation.get("sum_weights"),
               calculation.get("sum_weighted_nere"), Decimal("1") if stations else None],
    )

    sheet.heading("Resultado")
    sheet.pairs(
        [
            ("Método", "Ponderação pelo inverso da distância"),
            ("Norma", calculation.get("norm_reference")),
            ("Estações consideradas", calculation.get("station_count"), "int"),
            ("Σ pᵢ", calculation.get("sum_weights"), "dec12"),
            ("Σ NEREᵢ × pᵢ", calculation.get("sum_weighted_nere"), "dec12"),
            ("NERE ponderado = Σ(NEREᵢ × pᵢ) / Σ pᵢ", calculation.get("weighted_nere"), "dec6"),
            ("NERP = arredondamento do NERE ponderado", calculation.get("nerp"), "int"),
            ("Ajuste", calculation.get("adjustment"), "int"),
            ("NER = NERP + ajuste (entre 1 e 5)", calculation.get("ner"), "int"),
            ("Calculado em", _datetime(calculation.get("calculated_at"))),
        ]
    )
    sheet.ws.merge_cells(start_row=sheet.row, start_column=1, end_row=sheet.row, end_column=9)
    sheet.ws.row_dimensions[sheet.row].height = 30
    sheet.note(
        "dᵢ: distância do local à estação pela fórmula de haversine (raio da Terra de 6.371 km). "
        "Se o local coincide com uma estação, só as estações coincidentes recebem peso, em partes iguais."
    )
    sheet.blank()

    # O mapa começa numa página nova, para não sair cortado na impressão.
    sheet.ws.row_breaks.append(Break(id=sheet.row - 1))
    sheet.heading("Mapa")
    if not _ner_map(sheet, calculation):
        sheet.note("O mapa não pôde ser desenhado neste servidor.")

    usages = screen.get("usages") or []
    sheet.heading("Medições dos planos de trabalho que usam o NER")
    if usages:
        sheet.table(
            [Col("Serviço"), Col("Plano"), Col("Inventário", "qty"), Col("Unidade"), Col("NER", "int"),
             Col("Unidade do esforço"), Col("Quantidade = inventário × NER", "qty"), Col("Unidade")],
            [[f"{item.get('service_code')} {item.get('service_description')}".strip(), item.get("plan"),
              item.get("inventory_quantity"), item.get("inventory_unit"), calculation.get("ner"),
              item.get("effort_unit"), item.get("quantity"), item.get("unit")] for item in usages],
        )
    else:
        sheet.note("Nenhuma medição dos planos de trabalho usa o NER do orçamento.")
    sheet.widths([44, 34, 16, 16, 12, 18, 20, 20, 16])


def _share(weight, total):
    weight, total = number(weight), number(total)
    if isinstance(weight, Decimal) and isinstance(total, Decimal) and total:
        return weight / total
    return None


def _datetime(value) -> str:
    if not value:
        return ""
    from django.utils.dateparse import parse_datetime

    parsed = parse_datetime(str(value))
    return f"{timezone.localtime(parsed):%d/%m/%Y %H:%M}" if parsed else str(value)


# Tamanho do mapa na aba e linhas que ele ocupa (linhas de 20 px).
NER_MAP_SIZE = (960, 640)
NER_MAP_ROWS = 33


def _ner_map(sheet: Sheet, calculation: dict) -> bool:
    try:
        from openpyxl.drawing.image import Image

        from reports.ner_map import render

        image = Image(BytesIO(render(calculation)))
    except Exception:  # noqa: BLE001 - sem Pillow ou dados ruins: a aba sai sem o mapa
        return False
    image.width, image.height = NER_MAP_SIZE
    sheet.ws.add_image(image, f"A{sheet.row}")
    sheet.row += NER_MAP_ROWS
    return True


SHEETS = {
    "bdi": ("BDI", _bdi),
    "abc_services": ("ABC composições", _abc_services),
    "abc_inputs": ("ABC insumos", _abc_inputs),
    "schedule": ("Cronograma", _schedule),
    "mobilization": ("Mobilização", _mobilization),
    "canteiro": ("Canteiro", _canteiro),
    "local_administration": ("Administração local", _local_administration),
    "asphalt": ("Asfálticos", _asphalt),
    "transports": ("Transportes", _transports),
    "fit": ("FIT", _fit),
    "ner": ("NER", _ner),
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
        f"Data-base {month_year(budget.monetary_base_date)} · "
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
        elif name == "inputs":
            _input_sheets(workbook, data)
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
