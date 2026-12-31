"""Tabelas de referência da administração local (conservação rodoviária).

Manual de Custos de Infraestrutura de Transportes, Volume 07 - Administração
Local (DNIT, nov/2025), roteiro da Tabela A2. Quantidades por mês.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

D = Decimal

# Horas trabalháveis por mês e utilização dos veículos (3.5).
MONTH_HOURS = D("182.49")
OPERATIVE_HOURS = D(44)
# Equação 1: a equipe da Tabela 16 atende até 200 km de faixa.
REFERENCE_LANE_KM = D(200)
# Equação 18: pico sobre a média mensal, sem histograma.
PEAK_FACTOR = D("1.33")
# Custos diversos (3.7), sobre a soma das demais parcelas.
MISCELLANEOUS = D("0.05")

FIXED = "FIXED"
LINKED = "LINKED"
SAFETY = "SAFETY"
VARIABLE = "VARIABLE"
SITE = "SITE"
PARCELS = {
    FIXED: "Fixa",
    LINKED: "Vinculada - equipe de produção",
    SAFETY: "Vinculada - segurança do trabalho",
    VARIABLE: "Variável",
    SITE: "Manutenção do canteiro",
}

# Tipo da linha: pessoas (mês), veículo (44 h operativas e 138,49 h
# improdutivas por mês) ou horas produtivas de equipamento por mês.
LABOR = "LABOR"
VEHICLE = "VEHICLE"
HOURS = "HOURS"


@dataclass(frozen=True)
class ReferenceLine:
    key: str
    parcel: str
    kind: str
    code: str
    description: str
    quantity: Decimal
    source: str


def _line(key, parcel, kind, code, description, quantity, source):
    return ReferenceLine(key, parcel, kind, code, description, D(quantity), source)


VEHICLE_LIGHT = "Veículo leve (sem motorista)"

LINES = (
    _line("fixed.P9819", FIXED, LABOR, "P9819", "Engenheiro supervisor", "0.25", "Tabela 6"),
    _line("fixed.P9958", FIXED, LABOR, "P9958", "Motorista de ônibus - mensalista", "1", "Tabela 6"),
    _line("fixed.E9093.tec", FIXED, VEHICLE, "E9093", f"{VEHICLE_LIGHT} - gerência técnica", "0.25", "Tabela 6"),
    _line("fixed.E9239", FIXED, VEHICLE, "E9239", "Miniônibus com capacidade para 30 passageiros (sem motorista)",
          "1", "Tabela 6"),
    _line("fixed.E9093.adm", FIXED, VEHICLE, "E9093", f"{VEHICLE_LIGHT} - gerência administrativa", "1", "Tabela 6"),
    _line("fixed.P9806", FIXED, LABOR, "P9806", "Auxiliar administrativo", "1", "Tabela 6"),
    _line("fixed.P9803", FIXED, LABOR, "P9803", "Almoxarife", "1", "Tabela 6"),
    _line("fixed.P9842", FIXED, LABOR, "P9842", "Faxineiro", "1", "Tabela 6"),
    _line("linked.P9916", LINKED, LABOR, "P9916", "Encarregado de conservação rodoviária", "1", "Tabela 16"),
    _line("linked.P9875", LINKED, LABOR, "P9875", "Encarregado de turma", "2", "Tabela 16"),
    _line("linked.E9093", LINKED, VEHICLE, "E9093", VEHICLE_LIGHT, "1", "Tabela 16"),
    # Quantidade pela Tabela 22 (grau de risco 3).
    _line("safety.P9876", SAFETY, LABOR, "P9876", "Técnico de segurança do trabalho", "0", "Tabela 22"),
    # Por equipe × mês de laboratório (Tabela 30) e de manejo florestal (Tabela 44).
    _line("variable.P9858", VARIABLE, LABOR, "P9858", "Laboratorista", "1", "Tabela 30"),
    _line("variable.P9833", VARIABLE, LABOR, "P9833", "Auxiliar de laboratório", "2", "Tabela 30"),
    _line("variable.P9948", VARIABLE, LABOR, "P9948", "Motorista de veículo leve - mensalista", "1", "Tabela 30"),
    _line("variable.E9131", VARIABLE, VEHICLE, "E9131", "Veículo tipo van furgão (sem motorista)", "1", "Tabela 30"),
    _line("variable.P9947", VARIABLE, LABOR, "P9947", "Técnico florestal", "1", "Tabela 44"),
    _line("site.P9953", SITE, LABOR, "P9953", "Eletricista mensalista", "0.10", "Tabela 48"),
    _line("site.P9952", SITE, LABOR, "P9952", "Pedreiro mensalista", "0.10", "Tabela 48"),
    _line("site.P9954", SITE, LABOR, "P9954", "Servente mensalista", "0.10", "Tabela 48"),
    _line("site.E9686", SITE, HOURS, "E9686", "Caminhão carroceria com guindauto", "5.5", "Tabela 48"),
    _line("site.E9669", SITE, HOURS, "E9669", "Caminhão tanque", "11", "Tabela 48"),
    _line("site.E9524", SITE, HOURS, "E9524", "Motoniveladora", "5.5", "Tabela 48"),
)
BY_KEY = {line.key: line for line in LINES}
FORESTRY_KEY = "variable.P9947"


@dataclass(frozen=True)
class Equivalent:
    code: str
    description: str
    # O custo horário já inclui o motorista: a linha dele sai.
    with_driver: bool = False


# Códigos que podem entrar no lugar do indicado pelo manual (ausente nas
# tabelas antigas do SICRO; Tabela 45 para os veículos leves).
EQUIVALENTS = {
    "E9239": (
        Equivalent("E9134", "Miniônibus com capacidade para 30 passageiros (com motorista)", True),
        Equivalent("E9560", "Ônibus com capacidade para 80 passageiros (com motorista)", True),
    ),
    "E9131": (Equivalent("E9125", "Veículo tipo van furgão (com motorista)", True),),
    "E9093": (
        Equivalent("E9129", "Veículo leve picape compacta 4 x 2 com cabine dupla (sem motorista)"),
        Equivalent("E9130", "Veículo leve picape média 4 x 4 com cabine dupla (sem motorista)"),
    ),
    "P9803": (Equivalent("P9806", "Auxiliar administrativo"),),
}
# Motorista separado que sai quando o veículo já o inclui.
DRIVER_OF = {"fixed.E9239": "fixed.P9958", "variable.E9131": "variable.P9948"}

# Funções e veículos do manual fora da referência de conservação, que o
# orçamentista pode incluir com justificativa (ex.: vigia).
EXTRAS = {
    code: (kind, description)
    for code, kind, description in (
        ("P9827", LABOR, "Vigia"),
        ("P9896", LABOR, "Porteiro"),
        ("P9840", LABOR, "Encarregado geral"),
        ("P9809", LABOR, "Encarregado administrativo"),
        ("P9883", LABOR, "Chefe do setor administrativo"),
        ("P9946", LABOR, "Engenheiro auxiliar"),
        ("P9903", LABOR, "Auxiliar técnico"),
        ("P9897", LABOR, "Técnico ambiental"),
        ("P9804", LABOR, "Apontador"),
        ("P9948", LABOR, "Motorista de veículo leve - mensalista"),
        ("E9093", VEHICLE, VEHICLE_LIGHT),
        ("E9129", VEHICLE, "Veículo leve picape compacta 4 x 2 com cabine dupla (sem motorista)"),
        ("E9130", VEHICLE, "Veículo leve picape média 4 x 4 com cabine dupla (sem motorista)"),
    )
}



def input_reference(code: str) -> tuple[str, str] | None:
    """(descrição, unidade) de um insumo da administração local."""
    names = {item.code: item.description.split(" - gerência")[0] for item in LINES}
    names |= {option.code: option.description for options in EQUIVALENTS.values() for option in options}
    names |= {extra: description for extra, (_, description) in EXTRAS.items()}
    if code not in names:
        return None
    return names[code], "mês" if code.startswith("P") else "h"


# ---------------------------------------------------------------- famílias

SOILS_EARTH = "Laboratório de solos para terraplenagem"
SOILS_PAVEMENT = "Laboratório de solos para pavimentação"
ASPHALT = "Laboratório de asfaltos"
CONCRETE_PAVEMENT = "Laboratório de concreto - pavimento rígido"
CONCRETE_CULVERT = "Laboratório de concreto - obras de arte correntes"
CONCRETE_OTHER = "Laboratório de concreto - demais serviços"
FORESTRY = "Manejo florestal"


@dataclass(frozen=True)
class Family:
    key: str
    group: str
    name: str
    unit: str
    # Quantidade que uma equipe ensaia por mês (Equação 14) ...
    capacity: Decimal | None = None
    # ... ou equipe × mês por unidade de serviço (Equação 15).
    coefficient: Decimal | None = None

    @property
    def source(self) -> str:
        return f"Tabela {self.key.split('.')[0]}"


def _qe(key, group, name, unit, capacity):
    return Family(key, group, name, unit, capacity=D(capacity))


def _elu(key, name, unit, coefficient):
    return Family(key, CONCRETE_CULVERT, name, unit, coefficient=D(coefficient))


# Equação 16: depende da produção horária da composição do serviço.
FORESTRY_FAMILY = "44.01"

FAMILIES = (
    _qe("32.01", SOILS_EARTH, "Compactação de aterros a 100% do Proctor normal", "m³", "165000.00"),
    _qe("32.02", SOILS_EARTH, "Compactação de aterros a 100% do Proctor intermediário", "m³", "24300.00"),
    _qe("33.01", SOILS_PAVEMENT, "Regularização do subleito", "m²", "76500.00"),
    _qe("33.02", SOILS_PAVEMENT, "Reforço do subleito", "m³", "13900.00"),
    _qe("33.03", SOILS_PAVEMENT, "Base e sub-base de solo-cal", "m³", "5100.00"),
    _qe("33.04", SOILS_PAVEMENT, "Base de solo estabilizada granulometricamente sem mistura", "m³", "14100.00"),
    _qe("33.05", SOILS_PAVEMENT, "Sub-base de solo estabilizada granulometricamente sem mistura", "m³", "14600.00"),
    _qe("33.06", SOILS_PAVEMENT, "Base e sub-base estabilizadas granulometricamente com mistura", "m³", "14600.00"),
    _qe("33.07", SOILS_PAVEMENT, "Base e sub-base estabilizadas granulometricamente com mistura solo escória de aciaria", "m³", "13500.00"),
    _qe("33.08", SOILS_PAVEMENT, "Base e sub-base de brita graduada", "m³", "10700.00"),
    _qe("33.09", SOILS_PAVEMENT, "Base e sub-base de macadame hidráulico ou seco", "m³", "25600.00"),
    _qe("33.10", SOILS_PAVEMENT, "Base e sub-base de solo melhorado com cimento", "m³", "8300.00"),
    _qe("33.11", SOILS_PAVEMENT, "Base de solo-cimento", "m³", "14200.00"),
    _qe("33.12", SOILS_PAVEMENT, "Sub-base de solo-cimento com mistura em usina", "m³", "6700.00"),
    _qe("33.13", SOILS_PAVEMENT, "Sub-base de solo-cimento com mistura na pista", "m³", "6300.00"),
    _qe("33.14", SOILS_PAVEMENT, "Reciclagem de base estabilizada granulometricamente", "m³", "8100.00"),
    _qe("33.15", SOILS_PAVEMENT, "Reciclagem de base com adição de espuma de asfalto na pista", "m³", "4200.00"),
    _qe("33.16", SOILS_PAVEMENT, "Reciclagem de base com adição de espuma de asfalto em usina", "m³", "4100.00"),
    _qe("33.17", SOILS_PAVEMENT, "Reciclagem de base com adição de cimento", "m³", "5900.00"),
    _qe("34.01", ASPHALT, "Imprimação com asfalto diluído", "m²", "2164000.00"),
    _qe("34.02", ASPHALT, "Imprimação com emulsão asfáltica", "m²", "1674000.00"),
    _qe("34.03", ASPHALT, "Pintura de ligação", "m²", "1906000.00"),
    _qe("34.04", ASPHALT, "Tratamento superficial simples com banho diluído", "m²", "456000.00"),
    _qe("34.05", ASPHALT, "Tratamento superficial simples com banho diluído - emulsão com polímero", "m²", "268000.00"),
    _qe("34.06", ASPHALT, "Tratamento superficial simples com CAP", "m²", "611000.00"),
    _qe("34.07", ASPHALT, "Tratamento superficial simples com CAP com polímero", "m²", "409000.00"),
    _qe("34.08", ASPHALT, "Tratamento superficial simples com emulsão", "m²", "584000.00"),
    _qe("34.09", ASPHALT, "Tratamento superficial simples com emulsão com polímero", "m²", "346000.00"),
    _qe("34.10", ASPHALT, "Tratamentos superficiais duplo e triplo com banho diluído", "m²", "111000.00"),
    _qe("34.11", ASPHALT, "Tratamentos superficiais duplo e triplo com banho diluído - emulsão com polímero", "m²", "105000.00"),
    _qe("34.12", ASPHALT, "Tratamentos superficiais duplo e triplo com CAP", "m²", "135000.00"),
    _qe("34.13", ASPHALT, "Tratamentos superficiais duplo e triplo com CAP com polímero", "m²", "154000.00"),
    _qe("34.14", ASPHALT, "Tratamentos superficiais duplo e triplo com emulsão", "m²", "139000.00"),
    _qe("34.15", ASPHALT, "Tratamentos superficiais duplo e triplo com emulsão com polímero", "m²", "131000.00"),
    _qe("34.16", ASPHALT, "Concreto asfáltico e concreto asfáltico reciclado", "t", "6100.00"),
    _qe("34.17", ASPHALT, "Concreto asfáltico com borracha", "t", "6600.00"),
    _qe("34.18", ASPHALT, "Concreto asfáltico com polímero", "t", "9500.00"),
    _qe("34.19", ASPHALT, "Areia asfalto", "t", "7500.00"),
    _qe("34.20", ASPHALT, "Areia asfalto com asfalto polímero", "t", "6300.00"),
    _qe("34.21", ASPHALT, "Micro pré-misturado a quente com asfalto polímero", "t", "7400.00"),
    _qe("34.22", ASPHALT, "Microrrevestimento a frio com emulsão modificada com polímero de 0,8 cm - faixa II", "m²", "327000.00"),
    _qe("34.23", ASPHALT, "Microrrevestimento a frio com emulsão modificada com polímero de 1,5 cm - faixa III", "m²", "186000.00"),
    _qe("34.24", ASPHALT, "Microrrevestimento a frio com emulsão modificada com polímero de 2,0 cm - faixa II", "m²", "140000.00"),
    _qe("34.25", ASPHALT, "Micro pré-misturado a quente", "t", "13400.00"),
    _qe("34.26", ASPHALT, "Lama asfáltica - faixa I", "m²", "55000.00"),
    _qe("34.27", ASPHALT, "Lama asfáltica - faixa II", "m²", "56200.00"),
    _qe("34.28", ASPHALT, "Lama asfáltica - faixa III", "m²", "53700.00"),
    _qe("34.29", ASPHALT, "Pré-misturado a frio com emulsão modificada por polímero", "m³", "2800.00"),
    _qe("34.30", ASPHALT, "Pré-misturado a frio com emulsão asfáltica convencional", "m³", "3400.00"),
    _qe("34.31", ASPHALT, "Macadame betuminoso com ligante asfáltico com polímero", "m³", "2600.00"),
    _qe("34.32", ASPHALT, "Macadame betuminoso com ligante asfáltico convencional - faixa A", "m³", "8000.00"),
    _qe("34.33", ASPHALT, "Macadame betuminoso com ligante asfáltico convencional - faixa B", "m³", "7900.00"),
    _qe("34.34", ASPHALT, "Macadame betuminoso com ligante asfáltico convencional - faixa C", "m³", "7800.00"),
    _qe("34.35", ASPHALT, "Macadame betuminoso com ligante asfáltico convencional - faixa D", "m³", "7700.00"),
    _qe("35.01", CONCRETE_PAVEMENT, "Concreto pavimento rígido - equipamento de pequeno porte", "m³", "8000.00"),
    _qe("35.02", CONCRETE_PAVEMENT, "Concreto pavimento rígido - equipamento fôrma-trilho", "m³", "13500.00"),
    _qe("35.03", CONCRETE_PAVEMENT, "Concreto pavimento rígido - fôrmas deslizantes", "m³", "11800.00"),
    _qe("35.04", CONCRETE_PAVEMENT, "Concreto pavimento rígido compactado com rolo", "m³", "10000.00"),
    _qe("35.05", CONCRETE_PAVEMENT, "Sub-base de concreto compactado com rolo", "m³", "19100.00"),
    _qe("35.06", CONCRETE_PAVEMENT, "Sub-base de concreto adensado", "m³", "7900.00"),
    _elu("38.01", "Corpo BSTC 0,40 m", "m", "0.00014"),
    _elu("38.02", "Corpo BSTC 0,60 m", "m", "0.00020"),
    _elu("38.03", "Corpo BSTC 0,80 m", "m", "0.00028"),
    _elu("38.04", "Corpo BDTC 0,80 m", "m", "0.00056"),
    _elu("38.05", "Corpo BSTC 1,00 m", "m", "0.00037"),
    _elu("38.06", "Corpo BDTC 1,00 m", "m", "0.00075"),
    _elu("38.07", "Corpo BTTC 1,00 m", "m", "0.00113"),
    _elu("38.08", "Corpo BSTC 1,20 m", "m", "0.00045"),
    _elu("38.09", "Corpo BDTC 1,20 m", "m", "0.00095"),
    _elu("38.10", "Corpo BTTC 1,20 m", "m", "0.00144"),
    _elu("38.11", "Corpo BSTC 1,50 m", "m", "0.00059"),
    _elu("38.12", "Corpo BDTC 1,50 m", "m", "0.00122"),
    _elu("38.13", "Corpo BTTC 1,50 m", "m", "0.00185"),
    _elu("39.01", "Boca BSTC 0,40 m", "un", "0.00039"),
    _elu("39.02", "Boca BSTC 0,60 m", "un", "0.00096"),
    _elu("39.03", "Boca BSTC 0,80 m", "un", "0.00171"),
    _elu("39.04", "Boca BDTC 0,80 m", "un", "0.00180"),
    _elu("39.05", "Boca BSTC 1,00 m", "un", "0.00273"),
    _elu("39.06", "Boca BDTC 1,00 m", "un", "0.00356"),
    _elu("39.07", "Boca BTTC 1,00 m", "un", "0.00454"),
    _elu("39.08", "Boca BSTC 1,20 m", "un", "0.00407"),
    _elu("39.09", "Boca BDTC 1,20 m", "un", "0.00533"),
    _elu("39.10", "Boca BTTC 1,20 m", "un", "0.00680"),
    _elu("39.11", "Boca BSTC 1,50 m", "un", "0.00757"),
    _elu("39.12", "Boca BDTC 1,50 m", "un", "0.00986"),
    _elu("39.13", "Boca BTTC 1,50 m", "un", "0.01245"),
    _elu("40.01", "Corpo BSCC 1,50 x 1,50 m", "m", "0.00107"),
    _elu("40.02", "Corpo BDCC 1,50 x 1,50 m", "m", "0.00182"),
    _elu("40.03", "Corpo BTCC 1,50 x 1,50 m", "m", "0.00261"),
    _elu("40.04", "Corpo BSCC 2,00 x 2,00 m", "m", "0.00171"),
    _elu("40.05", "Corpo BDCC 2,00 x 2,00 m", "m", "0.00281"),
    _elu("40.06", "Corpo BTCC 2,00 x 2,00 m", "m", "0.00401"),
    _elu("40.07", "Corpo BSCC 2,50 x 2,50 m", "m", "0.00258"),
    _elu("40.08", "Corpo BDCC 2,50 x 2,50 m", "m", "0.00370"),
    _elu("40.09", "Corpo BTCC 2,50 x 2,50 m", "m", "0.00532"),
    _elu("40.10", "Corpo BSCC 3,00 x 3,00 m", "m", "0.00390"),
    _elu("40.11", "Corpo BDCC 3,00 x 3,00 m", "m", "0.00557"),
    _elu("40.12", "Corpo BTCC 3,00 x 3,00 m", "m", "0.00802"),
    _elu("41.01", "Boca BSCC 1,50 x 1,50 m", "un", "0.00582"),
    _elu("41.02", "Boca BDCC 1,50 x 1,50 m", "un", "0.00704"),
    _elu("41.03", "Boca BTCC 1,50 x 1,50 m", "un", "0.00880"),
    _elu("41.04", "Boca BSCC 2,00 x 2,00 m", "un", "0.00952"),
    _elu("41.05", "Boca BDCC 2,00 x 2,00 m", "un", "0.01170"),
    _elu("41.06", "Boca BTCC 2,00 x 2,00 m", "un", "0.01412"),
    _elu("41.07", "Boca BSCC 2,50 x 2,50 m", "un", "0.01327"),
    _elu("41.08", "Boca BDCC 2,50 x 2,50 m", "un", "0.01583"),
    _elu("41.09", "Boca BTCC 2,50 x 2,50 m", "un", "0.01936"),
    _elu("41.10", "Boca BSCC 3,00 x 3,00 m", "un", "0.01972"),
    _elu("41.11", "Boca BDCC 3,00 x 3,00 m", "un", "0.02380"),
    _elu("41.12", "Boca BTCC 3,00 x 3,00 m", "un", "0.02783"),
    _qe("43.01", CONCRETE_OTHER, "Concreto confeccionado em betoneira para dispositivos de drenagem e OACs", "m³", "1100.00"),
    _qe("43.02", CONCRETE_OTHER, "Concreto de centrais dosadoras de 30 m³/h, de 40 m³/h e comerciais para OACs", "m³", "1000.00"),
    _qe("43.03", CONCRETE_OTHER, "Concreto de central dosadora e misturadora de 150 m³/h", "m³", "1000.00"),
    Family(FORESTRY_FAMILY, FORESTRY, "Desmatamento e destocamento de árvores", ""),
)
FAMILY_BY_KEY = {family.key: family for family in FAMILIES}
