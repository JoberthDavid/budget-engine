"""Mapa esquemático do cálculo do NER, em PNG, para a aba "NER" do relatório.

Desenha o local do orçamento, as estações pluviométricas usadas e a linha de
cada estação até o local com a distância, sobre uma grade de latitude e
longitude, com escala gráfica e norte. Não usa mapa de fundo: o relatório é
gerado sem acesso a serviços de mapas, e o arquivo traz um link para abrir o
local no OpenStreetMap.
"""

from __future__ import annotations

import math
import unicodedata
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
STATION = "#2F75B5"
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


def render(calculation: dict) -> bytes:
    """PNG do mapa. `calculation` é o cálculo do NER como a API devolve."""
    from PIL import Image, ImageDraw

    location = calculation["location"]
    origin = (float(location["latitude"]), float(location["longitude"]))
    stations = [
        (item, float(item["latitude"]), float(item["longitude"]))
        for item in calculation.get("stations") or []
    ]

    latitudes = [origin[0]] + [lat for _, lat, _ in stations]
    longitudes = [origin[1]] + [lon for _, _, lon in stations]
    # Projeção equirretangular na latitude média: as distâncias na tela ficam
    # proporcionais às do terreno numa região do tamanho de um orçamento.
    scale_x = math.cos(math.radians(sum(latitudes) / len(latitudes)))
    xs = [lon * scale_x for lon in longitudes]
    span_x = max(max(xs) - min(xs), 0.02)
    span_y = max(max(latitudes) - min(latitudes), 0.02)
    pad = 0.12
    center_x = (max(xs) + min(xs)) / 2
    center_y = (max(latitudes) + min(latitudes)) / 2
    usable_w = WIDTH - 2 * MARGIN
    usable_h = HEIGHT - 2 * MARGIN - 40
    pixels = min(usable_w / (span_x * (1 + 2 * pad)), usable_h / (span_y * (1 + 2 * pad)))

    def point(lat: float, lon: float) -> tuple[float, float]:
        return (
            WIDTH / 2 + (lon * scale_x - center_x) * pixels,
            MARGIN + usable_h / 2 - (lat - center_y) * pixels,
        )

    image = Image.new("RGB", (WIDTH, HEIGHT), BACKGROUND)
    draw = ImageDraw.Draw(image)
    fonts = _Fonts()
    small, normal, bold = fonts.get(14), fonts.get(16), fonts.get(18, bold=True)

    def write(xy, text, font, fill=INK, anchor="la", halo=False):
        extra = {"stroke_width": 3, "stroke_fill": HALO} if halo else {}
        draw.text(xy, fonts.text(text), font=font, fill=fill, anchor=anchor, **extra)

    top, bottom = MARGIN, MARGIN + usable_h
    left, right = MARGIN, WIDTH - MARGIN

    # Grade de latitude e longitude.
    lat_min = center_y - (usable_h / 2) / pixels
    lat_max = center_y + (usable_h / 2) / pixels
    lon_min = (center_x - (WIDTH / 2 - left) / pixels) / scale_x
    lon_max = (center_x + (right - WIDTH / 2) / pixels) / scale_x
    step_lat = _nice_step(lat_max - lat_min)
    step_lon = _nice_step(lon_max - lon_min)
    value = math.ceil(lat_min / step_lat) * step_lat
    while value <= lat_max:
        y = point(value, lon_min)[1]
        draw.line([(left, y), (right, y)], fill=GRID, width=1)
        write((left - 6, y), _degrees(value, "N", "S"), small, fill=AXIS_TEXT, anchor="rm")
        value += step_lat
    value = math.ceil(lon_min / step_lon) * step_lon
    while value <= lon_max:
        x = point(lat_min, value)[0]
        draw.line([(x, top), (x, bottom)], fill=GRID, width=1)
        write((x, bottom + 8), _degrees(value, "L", "O"), small, fill=AXIS_TEXT, anchor="ma")
        value += step_lon
    draw.rectangle([left, top, right, bottom], outline=GRID, width=1)

    # Linhas estação → local; a distância vai no meio da linha quando há
    # espaço, senão no rótulo da estação.
    here = point(*origin)
    placed = []
    for item, lat, lon in stations:
        draw.line([here, point(lat, lon)], fill=LINE, width=2)
    for item, lat, lon in stations:
        there = point(lat, lon)
        length = math.dist(here, there)
        distance = _km(item["distance_km"])
        label = f"{item.get('station_code', '')} · NERE {str(item.get('nere', '')).replace('.', ',')}"
        if length >= 110:
            middle = ((here[0] + there[0]) / 2, (here[1] + there[1]) / 2)
            write(middle, distance, small, fill=AXIS_TEXT, anchor="mm", halo=True)
        else:
            label = f"{label} · {distance}"
        placed.append((there, label, length))

    # Estações (círculos) e local (quadrado), com rótulos.
    # O local por baixo: uma estação muito próxima continua visível.
    x, y = here
    draw.rectangle([x - 10, y - 10, x + 10, y + 10], fill=LOCATION, outline=HALO, width=2)
    for (sx, sy), label, length in placed:
        draw.ellipse([sx - 7, sy - 7, sx + 7, sy + 7], fill=STATION, outline=HALO, width=2)
    for (sx, sy), label, length in placed:
        if length < 60:
            # Perto do local: rótulo acima, para não cobrir o nome do local.
            write((sx, min(sy, y) - 16), label, normal, anchor="md", halo=True)
        elif sy < top + 40:
            write((sx, sy + 14), label, normal, anchor="ma", halo=True)
        else:
            write((sx, sy - 14), label, normal, anchor="md", halo=True)
    name = location.get("name") or "Local do orçamento"
    write((x, y + 16), f"{name} · NER {calculation.get('ner')}", bold, anchor="ma", halo=True)

    # Norte.
    nx, ny = right - 30, top + 20
    draw.polygon([(nx, ny), (nx - 10, ny + 26), (nx, ny + 20), (nx + 10, ny + 26)], fill=INK)
    write((nx, ny + 30), "N", bold, anchor="ma")

    # Escala gráfica: valor redondo de até 1/4 da largura.
    km_per_pixel = 111.32 / pixels
    bar_km = _floor_step(km_per_pixel * usable_w / 4)
    bar_px = bar_km / km_per_pixel
    bx, by = left + 16, bottom - 22
    draw.rectangle([bx, by, bx + bar_px, by + 6], fill=INK)
    draw.line([(bx, by - 4), (bx, by + 6)], fill=INK, width=2)
    draw.line([(bx + bar_px, by - 4), (bx + bar_px, by + 6)], fill=INK, width=2)
    write((bx + bar_px / 2, by - 6), _km(bar_km).replace(",00", ""), small, anchor="md", halo=True)

    # Legenda.
    ly = bottom + 34
    draw.rectangle([left, ly, left + 16, ly + 16], fill=LOCATION)
    write((left + 24, ly + 8), "Local do orçamento", small, anchor="lm")
    draw.ellipse([left + 200, ly, left + 216, ly + 16], fill=STATION)
    write((left + 224, ly + 8), "Estação pluviométrica usada", small, anchor="lm")
    draw.line([(left + 470, ly + 8), (left + 500, ly + 8)], fill=LINE, width=2)
    write((left + 508, ly + 8), "Distância até o local", small, anchor="lm")
    write((right, ly + 34), "Esquema sem mapa de fundo · graus decimais (WGS 84)", small, fill=AXIS_TEXT, anchor="rm")

    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def openstreetmap_url(latitude, longitude, zoom: int = 11) -> str:
    return f"https://www.openstreetmap.org/?mlat={latitude}&mlon={longitude}#map={zoom}/{latitude}/{longitude}"
