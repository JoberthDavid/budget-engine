"""Materiais asfálticos (UC-11): preço posto na obra por origem.

O cálculo é por produto da ANP (descrição da ANP); o material do SICRO
vale o preço do produto vinculado a ele no orçamento (app anp). Segue a
Portaria DNIT nº 1977/2017 (binômio "aquisição + transporte"):

Aquisição (art. 2º):
    preço ANP (R$/t, UF da origem; sem ela, a região, último mês ≤ data-base)
      × reajuste pelo índice setorial do produto (CAP, ADP ou emulsão,
        IS DNIT 04/2012) até a data-base                     = preço reajustado
    preço reajustado ÷ (1 − ICMS − PIS − COFINS)              = aquisição
    aquisição × fator do BDI diferenciado                     = aquisição com BDI

Transporte (art. 3º), equações tarifárias de julho/2014, por tonelada:
    26,939 + 0,253 × D(pavimentada) + 0,299 × D(revestimento primário)
           + 0,412 × D(leito natural)                         = frete 07/2014
    frete 07/2014 × reajuste pelo índice de Pavimentação + pedágio = frete
    frete ÷ (1 − ICMS)                                         = transporte
    transporte × fator do BDI diferenciado                     = transporte com BDI

    aquisição com BDI + transporte com BDI                     = posto na obra

A parcela fixa (26,939) entra uma vez, com as distâncias de cada natureza
somadas; ferrovia não tem equação na portaria. Origens (art. 4º): CAP e
asfalto diluído saem das refinarias ou das capitais com preço da ANP;
emulsões e asfaltos modificados, das bases de industrialização
(distribuidoras), não das refinarias. Por produto, a origem adotada é a de
menor preço posto na obra (art. 5º), num estudo com pelo menos 3 origens.
Cálculo puro, sem Django.
"""

from __future__ import annotations

import math
import unicodedata

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

VIAS = ("LN", "RP", "PV", "FO")
VIA_NAMES = {
    "LN": "leito natural",
    "RP": "revestimento primário",
    "PV": "rodovia pavimentada",
    "FO": "ferrovia",
}
ZERO = Decimal("0")
HUNDRED = Decimal("100")
PRICE = Decimal("0.0001")

# Portaria DNIT 1977/2017, art. 3º: equações tarifárias (R$/t), julho/2014.
PORTARIA = "Portaria DNIT 1977/2017"
FREIGHT_FIXED = Decimal("26.939")
FREIGHT_COEFFICIENTS = {"PV": Decimal("0.253"), "RP": Decimal("0.299"), "LN": Decimal("0.412")}
FREIGHT_BASE_MONTH = date(2014, 7, 1)
# Art. 5º: estudo comparativo com pelo menos 3 origens.
MIN_ORIGINS = 3

# Famílias do reajuste (art. 2º, § 2º) e os nomes das séries do DNIT.
CAP, ADP, EMULSION = "CAP", "ADP", "EMULSAO"
FAMILY_NAMES = {CAP: "Cimento asfáltico de petróleo (CAP)", ADP: "Asfalto diluído de petróleo (ADP)",
                EMULSION: "Emulsão asfáltica"}
FAMILY_SERIES = {CAP: "CIMENTO ASFALTICO DE PETROLEO (CAP)", ADP: "ASFALTO DILUIDO DE PETROLEO (ADP)",
                 EMULSION: "EMULSAO ASFALTICA"}
TRANSPORT_SERIES = "PAVIMENTACAO"

REFINERY = "refinaria"
CAPITALS = {
    "AC": "RIO BRANCO", "AL": "MACEIO", "AM": "MANAUS", "AP": "MACAPA", "BA": "SALVADOR", "CE": "FORTALEZA",
    "DF": "BRASILIA", "ES": "VITORIA", "GO": "GOIANIA", "MA": "SAO LUIS", "MG": "BELO HORIZONTE",
    "MS": "CAMPO GRANDE", "MT": "CUIABA", "PA": "BELEM", "PB": "JOAO PESSOA", "PE": "RECIFE", "PI": "TERESINA",
    "PR": "CURITIBA", "RJ": "RIO DE JANEIRO", "RN": "NATAL", "RO": "PORTO VELHO", "RR": "BOA VISTA",
    "RS": "PORTO ALEGRE", "SC": "FLORIANOPOLIS", "SE": "ARACAJU", "SP": "SAO PAULO", "TO": "PALMAS",
}


def plain(text: str) -> str:
    """Maiúsculas, sem acentos."""
    normalized = unicodedata.normalize("NFKD", text or "")
    return "".join(char for char in normalized if not unicodedata.combining(char)).upper().strip()


def product_family(name: str) -> str:
    """Família do índice de reajuste do produto da ANP, pelo nome."""
    text = plain(name)
    if "EMULS" in text:
        return EMULSION
    if "DILUIDO" in text or text.startswith(("CR ", "CM ", "CR-", "CM-")) or " ADP" in text:
        return ADP
    return CAP


def is_modified(name: str) -> bool:
    """Emulsões e asfaltos modificados (polímero, borracha): saem das bases
    de industrialização (art. 4º)."""
    text = plain(name)
    return "EMULS" in text or "POLIMERO" in text or "BORRACHA" in text or "MODIFICAD" in text


@dataclass(frozen=True)
class Material:
    code: str
    description: str
    unit: str


@dataclass(frozen=True)
class Product:
    """Produto asfáltico da ANP (id do pricebook-engine), sempre em t."""

    id: int
    name: str
    unit: str = "t"

    @property
    def family(self) -> str:
        return product_family(self.name)

    @property
    def modified(self) -> bool:
        return is_modified(self.name)


@dataclass(frozen=True)
class OriginRecord:
    """Refinaria ou distribuidora cadastrada no pricebook-engine."""

    id: int
    name: str
    municipality: str
    uf: str
    # Códigos SICRO que a origem fornece; vazio = todos.
    material_codes: tuple[str, ...]
    active: bool
    kind: str = ""
    latitude: Decimal | None = None
    longitude: Decimal | None = None


@dataclass(frozen=True)
class Origin:
    id: int
    name: str
    municipality: str
    uf: str
    # Códigos SICRO que a origem fornece; vazio = todos.
    material_codes: tuple[str, ...]
    km: dict[str, Decimal]
    kind: str = ""
    latitude: Decimal | None = None
    longitude: Decimal | None = None
    # Pedágio (R$/t) na rota até a obra.
    toll: Decimal = ZERO

    def supplies(self, code: str) -> bool:
        return not self.material_codes or code in self.material_codes

    def supplies_any(self, codes) -> bool:
        """Fornece o produto da ANP: sem lista, todos; com lista, se um dos
        materiais do SICRO vinculados ao produto está nela."""
        return not self.material_codes or any(code in self.material_codes for code in codes)

    def has_km(self) -> bool:
        return any((self.km.get(via) or ZERO) > 0 for via in VIAS)


def portaria_origin_error(origin: Origin, product: Product) -> str | None:
    """Art. 4º: a origem não serve para o produto (ou None)."""
    kind = (origin.kind or "").lower()
    if not kind:
        return None
    if product.modified:
        if kind == REFINERY:
            return (f"{PORTARIA}, art. 4º: emulsões e asfaltos modificados saem das bases de industrialização "
                    "(distribuidoras), não da refinaria.")
        return None
    if kind == REFINERY or plain(origin.municipality) == CAPITALS.get(origin.uf.upper()):
        return None
    return (f"{PORTARIA}, art. 4º: CAP e asfalto diluído saem das refinarias ou das capitais com preço da ANP; "
            f"{origin.municipality or 'a origem'} não é capital.")


@dataclass(frozen=True)
class AnpPrice:
    month: date
    # Na unidade do SICRO (R$/t).
    price: Decimal
    # UF, ou "região X" quando a ANP não publica a UF.
    locality: str = ""


@dataclass(frozen=True)
class Taxes:
    """Alíquotas (%) da aquisição: ICMS da UF da origem, PIS e COFINS."""

    icms: Decimal
    pis: Decimal
    cofins: Decimal

    @property
    def acquisition(self) -> Decimal:
        return self.icms + self.pis + self.cofins


@dataclass(frozen=True)
class FreightLine:
    """Parcela variável da equação tarifária de uma natureza de via."""

    via: str
    km: Decimal
    coefficient: Decimal
    cost: Decimal


@dataclass
class OriginResult:
    origin: Origin
    # Alíquota de ICMS da hipótese escolhida e a aresta do grafo usada; na
    # obra (consumidor final), a interestadual e o DIFAL que a completam.
    icms: Decimal | None = None
    icms_route: str | None = None
    icms_interstate: Decimal | None = None
    icms_difal: Decimal | None = None
    tax_rate: Decimal | None = None
    anp_month: date | None = None
    anp_locality: str | None = None
    anp_price: Decimal | None = None
    adjustment_factor: Decimal | None = None
    adjusted_price: Decimal | None = None
    # Aquisição sem BDI (preço nas composições) e com BDI.
    acquisition_price: Decimal | None = None
    price_with_taxes: Decimal | None = None
    freight_lines: list[FreightLine] = field(default_factory=list)
    # Equação tarifária em 07/2014, reajuste, pedágio e frete na data-base.
    freight_base: Decimal | None = None
    freight_factor: Decimal | None = None
    toll: Decimal = ZERO
    freight: Decimal | None = None
    # Transporte com ICMS, sem BDI (preço nas composições) e com BDI.
    freight_price: Decimal | None = None
    freight_with_taxes: Decimal | None = None
    delivered_price: Decimal | None = None
    # Art. 4º: a origem não serve para o produto.
    eligible: bool = True
    adopted: bool = False
    error: str | None = None


@dataclass
class ProductResult:
    """Preço posto na obra de um produto da ANP em cada origem."""

    product: Product
    origins: list[OriginResult]
    # Materiais do SICRO vinculados ao produto no orçamento.
    sicro_codes: tuple[str, ...] = ()
    # Série do índice setorial usada no reajuste da aquisição.
    index_name: str | None = None

    @property
    def adopted(self) -> OriginResult | None:
        return next((item for item in self.origins if item.adopted), None)

    @property
    def compared(self) -> int:
        """Origens com preço posto na obra no estudo comparativo (art. 5º)."""
        return sum(1 for item in self.origins if item.eligible and item.delivered_price is not None)


@dataclass
class LinkedMaterial:
    """Material asfáltico do SICRO e o produto da ANP vinculado (app anp)."""

    material: Material
    product: Product
    result: ProductResult


def grossed(value: Decimal, rate: Decimal) -> Decimal:
    """Tributos "por dentro": valor ÷ (1 − alíquota)."""
    return (value / (1 - rate / HUNDRED)).quantize(PRICE)


def taxed(value: Decimal, icms: Decimal, bdi_factor: Decimal) -> Decimal:
    """ICMS "por dentro" e BDI: valor ÷ (1 − ICMS) × PV/CD."""
    return (value / (1 - icms / HUNDRED) * bdi_factor).quantize(PRICE)


def freight_equation(km: dict[str, Decimal]) -> tuple[Decimal, list[FreightLine]]:
    """Equação tarifária da portaria (R$/t, 07/2014): parcela fixa uma vez e
    a variável de cada natureza de via."""
    lines = []
    total = FREIGHT_FIXED
    for via in ("PV", "RP", "LN"):
        distance = km.get(via) or ZERO
        if distance <= 0:
            continue
        cost = (distance * FREIGHT_COEFFICIENTS[via]).quantize(PRICE)
        total += cost
        lines.append(FreightLine(via, distance, FREIGHT_COEFFICIENTS[via], cost))
    return total.quantize(PRICE), lines


# Hipóteses de ICMS do comprador (aquisição e frete):
# - OBRA: a construtora compra para a obra como consumidora final, não
#   contribuinte; o remetente destaca a interestadual e recolhe o DIFAL ao
#   destino (EC 87/2015, LC 190/2022): a carga é a alíquota interna da UF da obra.
# - USINA: contribuinte do ICMS (usina de mistura, fábrica de emulsão) que
#   usa o material como insumo: só a interestadual (7% ou 12%) da origem para
#   o destino; na mesma UF, a interna.
# - ORIGEM: prática dos editais do DNIT (Portaria 1977/2017, art. 2º): a
#   alíquota interna da UF da origem (da refinaria ou distribuidora).
ICMS_REGIMES = {
    "OBRA": (
        "Obra — consumidor final",
        "Construtora não contribuinte: interestadual + DIFAL = alíquota interna da UF da obra.",
    ),
    "USINA": (
        "Usina — contribuinte",
        "Usina ou fábrica contribuinte do ICMS: alíquota interestadual da origem para a UF da obra "
        "(7% ou 12%); na mesma UF, a interna. O crédito do ICMS não é abatido aqui.",
    ),
    "ORIGEM": (
        "Interna da origem (DNIT)",
        "Portaria DNIT 1977/2017, art. 2º, como nos editais: a alíquota interna da UF da refinaria ou distribuidora.",
    ),
}


@dataclass(frozen=True)
class IcmsChoice:
    rate: Decimal | None
    route: str
    interstate: Decimal | None = None
    difal: Decimal | None = None


def icms_choice(
    regime: str, origin_uf: str, destination_uf: str, graph: dict[tuple[str, str], Decimal | None]
) -> IcmsChoice:
    """Alíquota de ICMS da hipótese, lida no grafo (origem, destino) do pricebook-engine."""
    if regime == "ORIGEM":
        return IcmsChoice(graph.get((origin_uf, origin_uf)), f"{origin_uf} → {origin_uf}")
    if regime == "USINA":
        return IcmsChoice(graph.get((origin_uf, destination_uf)), f"{origin_uf} → {destination_uf}")
    # OBRA: a interna do destino; fora da UF, interestadual + DIFAL.
    rate = graph.get((destination_uf, destination_uf))
    if origin_uf == destination_uf:
        return IcmsChoice(rate, f"{origin_uf} → {destination_uf}")
    interstate = graph.get((origin_uf, destination_uf))
    difal = rate - interstate if rate is not None and interstate is not None else None
    return IcmsChoice(rate, f"{origin_uf} → {destination_uf} + DIFAL", interstate, difal)


def origin_result(
    *,
    origin: Origin,
    icms: Decimal | None,
    anp: AnpPrice | None,
    adjustment: tuple[Decimal | None, str | None],
    target: date,
    bdi_factor: Decimal | None,
    pis: Decimal = ZERO,
    cofins: Decimal = ZERO,
    freight_adjustment: tuple[Decimal | None, str | None] = (None, None),
    origin_error: str | None = None,
    icms_route: str | None = None,
) -> OriginResult:
    """adjustment: (fator do índice setorial do mês da ANP até a data-base,
    erro); freight_adjustment: (fator do índice de Pavimentação de 07/2014
    até a data-base, erro); origin_error: a origem não serve (art. 4º)."""
    result = OriginResult(origin=origin, icms=icms, toll=origin.toll or ZERO, icms_route=icms_route)
    if origin_error:
        result.eligible = False

    if anp is None:
        result.error = origin_error or f"A ANP não tem preço do produto em {origin.uf} até {target:%m/%Y}."
        return result
    result.anp_month, result.anp_price, result.anp_locality = anp.month, anp.price, anp.locality

    factor, problem = adjustment
    if factor is None:
        result.error = origin_error or problem or "Sem reajuste até a data-base."
        return result
    result.adjustment_factor = factor
    result.adjusted_price = (anp.price * factor).quantize(PRICE)

    if icms is None:
        result.error = origin_error or (
            f"Informe a alíquota de ICMS de {icms_route or origin.uf} no admin do pricebook-engine."
        )
        return result
    taxes = Taxes(icms, pis, cofins)
    result.tax_rate = taxes.acquisition
    result.acquisition_price = grossed(result.adjusted_price, taxes.acquisition)
    if bdi_factor is None:
        result.error = origin_error or "Escolha o BDI dos materiais asfálticos do orçamento."
        return result
    # A aquisição com tributos e BDI não depende do frete: sai mesmo sem rota.
    result.price_with_taxes = (result.acquisition_price * bdi_factor).quantize(PRICE)

    if not origin.has_km():
        result.error = origin_error or "Sem distância: informe os km da origem até a obra."
        return result
    if (origin.km.get("FO") or ZERO) > 0:
        result.error = origin_error or f"A {PORTARIA} não tem equação tarifária para ferrovia: zere os km de ferrovia."
        return result
    result.freight_base, result.freight_lines = freight_equation(origin.km)
    freight_factor, freight_problem = freight_adjustment
    if freight_factor is None:
        result.error = origin_error or freight_problem or "Sem reajuste do transporte até a data-base."
        return result
    result.freight_factor = freight_factor
    result.freight = (result.freight_base * freight_factor + result.toll).quantize(PRICE)
    result.freight_price = grossed(result.freight, icms)
    result.freight_with_taxes = (result.freight_price * bdi_factor).quantize(PRICE)
    result.delivered_price = (result.price_with_taxes + result.freight_with_taxes).quantize(PRICE)
    result.error = origin_error
    return result


def adopt(results: list[OriginResult]) -> None:
    """Marca a origem de menor preço posto na obra (art. 5º), entre as que
    servem para o produto e têm distância."""
    candidates = [
        item for item in results
        if item.eligible and item.delivered_price is not None and item.freight_lines
    ]
    if not candidates:
        return
    best = min(candidates, key=lambda item: (item.delivered_price, item.origin.id))
    best.adopted = True


# ----------------------------------------------------------------------
# Sugestão de km pelas coordenadas
# ----------------------------------------------------------------------

EARTH_RADIUS_KM = 6371.0088


def straight_km(lat1, lon1, lat2, lon2) -> Decimal:
    """Distância em linha reta (círculo máximo, haversine), em km, 1 casa."""
    phi1, phi2 = math.radians(float(lat1)), math.radians(float(lat2))
    dphi = phi2 - phi1
    dlambda = math.radians(float(lon2) - float(lon1))
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    km = 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))
    return Decimal(str(round(km, 1)))


def suggested_km(origin: Origin, destination: tuple | None, factor: Decimal) -> tuple[Decimal | None, Decimal | None]:
    """(linha reta, sugerido = linha reta × fator de sinuosidade); None sem coordenadas."""
    if destination is None or origin.latitude is None or origin.longitude is None:
        return None, None
    straight = straight_km(origin.latitude, origin.longitude, *destination)
    return straight, (straight * factor).quantize(Decimal("0.1"))

