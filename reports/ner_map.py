"""Mapas em PNG para o relatório: o do cálculo do NER (aba "NER") e o do
canteiro de obras (abas "Asfálticos" e "Canteiro"), com o fundo do
OpenStreetMap (reports.osm_tiles) ou, sem ele, como esquema.

Desenha o centro (local do NER ou canteiro), os pontos e a linha de cada
ponto ligado até o centro com a distância, com marcas de latitude e
longitude, escala gráfica e norte. O fundo é baixado na hora de gerar a
planilha; sem rede, o mapa sai como esquema sobre uma grade. O arquivo traz
um link para abrir o local no OpenStreetMap.
"""

from __future__ import annotations

import math
import unicodedata
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO

WIDTH = 1200
HEIGHT = 800
MARGIN = 70
BACKGROUND = "#FFFFFF"
GRID = "#E2E8F0"
AXIS_TEXT = "#64748B"
INK = "#17365D"
LOCATION = "#123B63"
# Cores das telas (app-budget-site-map).
STATION = "#35623E"
REFINERY = "#C2620A"
DISTRIBUTOR = "#1F6FB2"
OTHER_ORIGIN = "#667085"
LINE = "#94A3B8"
HALO = "#FFFFFF"


FONTS = {
    False: (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "DejaVuSans.ttf",
    ),
    True: (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "DejaVuSans-Bold.ttf",
    ),
}


class _Fonts:
    """Fonte do sistema com acentos; sem ela, a embutida do Pillow, que não
    tem acentos (o texto sai sem eles, em vez de quadradinhos)."""

    def __init__(self):
        from PIL import ImageFont

        self.accents = True
        self._cache = {}
        self._paths = {}
        for bold, paths in FONTS.items():
            for path in paths:
                try:
                    ImageFont.truetype(path, 12)
                except OSError:
                    continue
                self._paths[bold] = path
                break
        if False not in self._paths:
            self.accents = False

    def get(self, size: int, bold: bool = False):
        from PIL import ImageFont

        key = (size, bold)
        if key not in self._cache:
            path = self._paths.get(bold) or self._paths.get(False)
            if path:
                self._cache[key] = ImageFont.truetype(path, size)
            else:
                self._cache[key] = ImageFont.load_default(size=size)
        return self._cache[key]

    def text(self, value: str) -> str:
        if self.accents:
            return value
        normalized = unicodedata.normalize("NFKD", value)
        return "".join(ch for ch in normalized if ord(ch) < 128 or ch in "°·×")


def _nice_step(span: float, target: int = 5) -> float:
    raw = max(span, 1e-9) / target
    power = 10 ** math.floor(math.log10(raw))
    for factor in (1, 2, 2.5, 5, 10):
        if raw <= factor * power:
            return factor * power
    return 10 * power


def _degrees(value: float, positive: str, negative: str) -> str:
    hemisphere = positive if value >= 0 else negative
    text = f"{abs(value):.4f}".rstrip("0").rstrip(".")
    return f"{text.replace('.', ',')}° {hemisphere}"


def _km(value) -> str:
    return f"{Decimal(str(value)):,.2f} km".replace(",", "X").replace(".", ",").replace("X", ".")


def _floor_step(value: float) -> float:
    """Maior 1, 2 ou 5 × 10ⁿ que não passa de `value`."""
    power = 10 ** math.floor(math.log10(max(value, 1e-9)))
    for factor in (5, 2, 1):
        if factor * power <= value:
            return factor * power
    return power


@dataclass(frozen=True)
class _Equirectangular:
    """Projeção do esquema sem fundo: equirretangular na latitude média."""

    scale_x: float
    pixels: float
    center_x: float
    center_y: float
    screen_x: float
    screen_y: float

    @classmethod
    def fit(cls, latitudes, longitudes, width, height, pad, screen):
        scale_x = math.cos(math.radians(sum(latitudes) / len(latitudes)))
        xs = [lon * scale_x for lon in longitudes]
        span_x = max(max(xs) - min(xs), 0.02)
        span_y = max(max(latitudes) - min(latitudes), 0.02)
        pixels = min(width / (span_x * (1 + 2 * pad)), height / (span_y * (1 + 2 * pad)))
        return cls(scale_x, pixels, (max(xs) + min(xs)) / 2, (max(latitudes) + min(latitudes)) / 2, *screen)

    def point(self, latitude: float, longitude: float) -> tuple[float, float]:
        return (
            self.screen_x + (longitude * self.scale_x - self.center_x) * self.pixels,
            self.screen_y - (latitude - self.center_y) * self.pixels,
        )

    def inverse(self, x: float, y: float) -> tuple[float, float]:
        return (
            self.center_y - (y - self.screen_y) / self.pixels,
            ((x - self.screen_x) / self.pixels + self.center_x) / self.scale_x,
        )

    def km_per_pixel(self) -> float:
        return 111.32 / self.pixels


@dataclass(frozen=True)
class MapPoint:
    """Ponto do mapa; `line` liga o ponto ao centro, com a distância."""

    latitude: float
    longitude: float
    label: str
    kind: str
    line: bool = False
    distance_km: Decimal | float | None = None


@dataclass(frozen=True)
class MapLegend:
    kind: str
    label: str
    color: str


def straight_km(lat1, lon1, lat2, lon2) -> float:
    """Distância em linha reta (haversine, raio de 6.371 km)."""
    phi1, phi2 = math.radians(float(lat1)), math.radians(float(lat2))
    dphi, dlambda = phi2 - phi1, math.radians(float(lon2) - float(lon1))
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def render(calculation: dict) -> bytes:
    """PNG do mapa do NER. `calculation` é o cálculo do NER como a API devolve."""
    location = calculation["location"]
    points = [
        MapPoint(
            float(item["latitude"]),
            float(item["longitude"]),
            f"{item.get('station_code', '')} · NERE {str(item.get('nere', '')).replace('.', ',')}",
            "station",
            line=True,
            distance_km=item.get("distance_km"),
        )
        for item in calculation.get("stations") or []
    ]
    name = location.get("name") or "Local do orçamento"
    return render_map(
        (float(location["latitude"]), float(location["longitude"])),
        f"{name} · NER {calculation.get('ner')}",
        points,
        [MapLegend("station", "Estação pluviométrica usada", STATION)],
        center_legend="Local do orçamento",
    )


def render_map(
    center: tuple[float, float],
    center_label: str,
    points: list[MapPoint],
    legend: list[MapLegend],
    *,
    center_legend: str = "Canteiro de obras",
) -> bytes:
    """PNG de um mapa esquemático: o centro, os pontos e as linhas dos
    pontos ligados até o centro com a distância. O quadro enquadra o centro e
    os pontos ligados (ou todos, sem ligados); os de fora do quadro ficam de
    fora do desenho."""
    from PIL import Image, ImageDraw

    colors = {item.kind: item.color for item in legend}
    linked = [item for item in points if item.line]
    framed = linked or points
    latitudes = [center[0]] + [item.latitude for item in framed]
    longitudes = [center[1]] + [item.longitude for item in framed]
    pad = 0.12
    usable_w = WIDTH - 2 * MARGIN
    usable_h = HEIGHT - 2 * MARGIN - 40
    top, bottom = MARGIN, MARGIN + usable_h
    left, right = MARGIN, WIDTH - MARGIN
    screen = (WIDTH / 2, MARGIN + usable_h / 2)

    # Com o fundo do OpenStreetMap: projeção dos tiles (Web Mercator). Sem
    # ele (sem rede, desligado): equirretangular na latitude média, com as
    # distâncias na tela proporcionais às do terreno.
    from reports import osm_tiles

    projection, background = None, None
    if osm_tiles.enabled():
        projection = osm_tiles.fit(latitudes, longitudes, usable_w, usable_h, pad, screen)
        background = osm_tiles.basemap(projection, (left, top, right, bottom))
    if background is None:
        projection = _Equirectangular.fit(latitudes, longitudes, usable_w, usable_h, pad, screen)
    point = projection.point

    image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
    if background is not None:
        image.paste(background, (left, top))
    draw = ImageDraw.Draw(image)
    fonts = _Fonts()
    small, normal, bold = fonts.get(14), fonts.get(16), fonts.get(18, bold=True)

    def write(xy, text, font, fill=INK, anchor="la", halo=False):
        extra = {"stroke_width": 3, "stroke_fill": HALO} if halo else {}
        draw.text(xy, fonts.text(text), font=font, fill=fill, anchor=anchor, **extra)

    def inside(xy) -> bool:
        return left + 8 <= xy[0] <= right - 8 and top + 8 <= xy[1] <= bottom - 8

    # Grade de latitude e longitude (sobre o fundo, só as marcas na borda).
    lat_max, lon_min = projection.inverse(left, top)
    lat_min, lon_max = projection.inverse(right, bottom)
    step_lat = _nice_step(lat_max - lat_min)
    step_lon = _nice_step(lon_max - lon_min)
    value = math.ceil(lat_min / step_lat) * step_lat
    while value <= lat_max:
        y = point(value, lon_min)[1]
        if background is None:
            draw.line([(left, y), (right, y)], fill=GRID, width=1)
        else:
            draw.line([(left - 5, y), (left, y)], fill=AXIS_TEXT, width=1)
        write((left - 6, y), _degrees(value, "N", "S"), small, fill=AXIS_TEXT, anchor="rm")
        value += step_lat
    value = math.ceil(lon_min / step_lon) * step_lon
    while value <= lon_max:
        x = point(lat_min, value)[0]
        if background is None:
            draw.line([(x, top), (x, bottom)], fill=GRID, width=1)
        else:
            draw.line([(x, bottom), (x, bottom + 5)], fill=AXIS_TEXT, width=1)
        write((x, bottom + 8), _degrees(value, "L", "O"), small, fill=AXIS_TEXT, anchor="ma")
        value += step_lon
    draw.rectangle([left, top, right, bottom], outline=GRID if background is None else AXIS_TEXT, width=1)

    # Pontos soltos (sem linha) dentro do quadro, por baixo dos ligados.
    here = point(*center)
    for item in points:
        if item.line:
            continue
        x, y = point(item.latitude, item.longitude)
        if inside((x, y)):
            draw.ellipse([x - 5, y - 5, x + 5, y + 5], fill=colors.get(item.kind, LINE), outline=HALO, width=2)

    # Linhas ponto → centro; a distância vai no meio da linha quando há
    # espaço, senão no rótulo do ponto.
    placed = []
    for item in linked:
        draw.line([here, point(item.latitude, item.longitude)], fill=LINE, width=2)
    for item in linked:
        there = point(item.latitude, item.longitude)
        length = math.dist(here, there)
        distance = item.distance_km
        if distance is None:
            distance = straight_km(center[0], center[1], item.latitude, item.longitude)
        distance = _km(round(Decimal(str(distance)), 2))
        label = item.label
        if length >= 110:
            middle = ((here[0] + there[0]) / 2, (here[1] + there[1]) / 2)
            write(middle, distance, small, fill=AXIS_TEXT, anchor="mm", halo=True)
        else:
            label = f"{label} · {distance}"
        placed.append((there, label, length, colors.get(item.kind, STATION)))

    # Pontos ligados (círculos) e centro (quadrado), com rótulos que não se
    # sobrepõem: cada rótulo tenta acima, abaixo, à direita e à esquerda do
    # ponto, depois mais afastado; o nome do centro vai primeiro.
    x, y = here
    draw.rectangle([x - 10, y - 10, x + 10, y + 10], fill=LOCATION, outline=HALO, width=2)
    for (sx, sy), label, length, color in placed:
        draw.ellipse([sx - 7, sy - 7, sx + 7, sy + 7], fill=color, outline=HALO, width=2)
    occupied = [(x - 12, y - 12, x + 12, y + 12)] + [(sx - 9, sy - 9, sx + 9, sy + 9) for (sx, sy), *_ in placed]

    def box(xy, text, font, anchor):
        left_, top_, right_, bottom_ = draw.textbbox(xy, fonts.text(text), font=font, anchor=anchor)
        return (left_ - 3, top_ - 2, right_ + 3, bottom_ + 2)

    def free(rect) -> bool:
        if rect[0] < left or rect[2] > right or rect[1] < top or rect[3] > bottom + 30:
            return False
        return not any(rect[0] < o[2] and o[0] < rect[2] and rect[1] < o[3] and o[1] < rect[3] for o in occupied)

    def place(sx, sy, text, font, gap=14):
        candidates = [((sx, sy - gap), "md"), ((sx, sy + gap), "ma"), ((sx + gap, sy), "lm"), ((sx - gap, sy), "rm")]
        for step in (1, 2, 3):
            candidates += [((sx, sy - gap - 22 * step), "md"), ((sx, sy + gap + 22 * step), "ma"),
                           ((sx + gap, sy - 22 * step), "lm"), ((sx - gap, sy + 22 * step), "rm")]
        for xy, anchor in candidates:
            rect = box(xy, text, font, anchor)
            if free(rect):
                occupied.append(rect)
                write(xy, text, font, anchor=anchor, halo=True)
                return
        write(candidates[0][0], text, font, anchor=candidates[0][1], halo=True)

    place(x, y, center_label, bold, gap=16)
    for (sx, sy), label, length, color in placed:
        place(sx, sy, label, normal)

    # Norte.
    nx, ny = right - 30, top + 20
    draw.polygon([(nx, ny), (nx - 10, ny + 26), (nx, ny + 20), (nx + 10, ny + 26)], fill=INK)
    write((nx, ny + 30), "N", bold, anchor="ma")

    # Escala gráfica: valor redondo de até 1/4 da largura.
    km_per_pixel = projection.km_per_pixel()
    bar_km = _floor_step(km_per_pixel * usable_w / 4)
    bar_px = bar_km / km_per_pixel
    bx, by = left + 16, bottom - 22
    draw.rectangle([bx, by, bx + bar_px, by + 6], fill=INK)
    draw.line([(bx, by - 4), (bx, by + 6)], fill=INK, width=2)
    draw.line([(bx + bar_px, by - 4), (bx + bar_px, by + 6)], fill=INK, width=2)
    write((bx + bar_px / 2, by - 6), _km(bar_km).replace(",00", ""), small, anchor="md", halo=True)

    # Legenda (só o que aparece no mapa).
    ly = bottom + 34
    lx = left
    draw.rectangle([lx, ly, lx + 16, ly + 16], fill=LOCATION)
    write((lx + 24, ly + 8), center_legend, small, anchor="lm")
    lx += 24 + draw.textlength(fonts.text(center_legend), font=small) + 28
    kinds = {item.kind for item in points}
    for item in legend:
        if item.kind not in kinds:
            continue
        draw.ellipse([lx, ly, lx + 16, ly + 16], fill=item.color)
        write((lx + 24, ly + 8), item.label, small, anchor="lm")
        lx += 24 + draw.textlength(fonts.text(item.label), font=small) + 28
    if linked:
        draw.line([(lx, ly + 8), (lx + 30, ly + 8)], fill=LINE, width=2)
        write((lx + 38, ly + 8), "Distância em linha reta", small, anchor="lm")
    if background is None:
        write((right, ly + 34), "Esquema sem mapa de fundo · graus decimais (WGS 84)", small, fill=AXIS_TEXT,
              anchor="rm")
    else:
        # Crédito exigido pelo OpenStreetMap, dentro do mapa.
        credit = fonts.text(osm_tiles.ATTRIBUTION)
        box = draw.textbbox((right - 6, bottom - 6), credit, font=small, anchor="rd")
        draw.rectangle([box[0] - 4, box[1] - 3, right - 1, bottom - 1], fill=HALO)
        draw.text((right - 6, bottom - 6), credit, font=small, fill=INK, anchor="rd")
        write((right, ly + 34), f"Fundo: {osm_tiles.ATTRIBUTION} · graus decimais (WGS 84)", small,
              fill=AXIS_TEXT, anchor="rm")

    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def openstreetmap_url(latitude, longitude, zoom: int = 11) -> str:
    return f"https://www.openstreetmap.org/?mlat={latitude}&mlon={longitude}#map={zoom}/{latitude}/{longitude}"
