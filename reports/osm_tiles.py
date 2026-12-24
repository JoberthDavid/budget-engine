"""Fundo do OpenStreetMap para os mapas do relatório XLSX.

Na hora de gerar a planilha, o servidor baixa os tiles da região (como o
navegador faz no app), monta a imagem e o mapa desenha os pontos por cima.
Política de uso dos tiles do OpenStreetMap
(https://operations.osmfoundation.org/policies/tiles/): identificação no
User-Agent, poucos tiles por mapa, cache em disco (os tiles já baixados não
são pedidos de novo por 30 dias) e o crédito "© OpenStreetMap contributors"
na imagem. Qualquer falha (sem rede, tile que não veio, tempo esgotado)
devolve None e o mapa sai como esquema, sem fundo.

Settings: REPORT_MAP_TILES (liga/desliga; desligado nos testes),
REPORT_MAP_TILE_URL e REPORT_MAP_TILE_CACHE (pasta do cache).
"""

from __future__ import annotations

import logging
import math
import os
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

logger = logging.getLogger(__name__)

TILE = 256
DEFAULT_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
USER_AGENT = "OrcamentoInfra-relatorios/1.0 (mapas do relatorio XLSX)"
ATTRIBUTION = "© OpenStreetMap contributors"
CACHE_DAYS = 30
TILE_TIMEOUT = 6  # s por tile
DEADLINE = 25  # s para todos os tiles de um mapa
MAX_TILES = 48
MIN_ZOOM, MAX_ZOOM = 3, 14


def enabled() -> bool:
    from django.conf import settings

    return bool(getattr(settings, "REPORT_MAP_TILES", False))


def _setting(name: str, default: str) -> str:
    from django.conf import settings

    return getattr(settings, name, "") or default


def _world(zoom: int) -> float:
    return TILE * 2**zoom


def to_pixel(latitude: float, longitude: float, zoom: float) -> tuple[float, float]:
    """Pixel global na projeção Web Mercator (a dos tiles) no zoom dado."""
    lat = max(min(latitude, 85.0511), -85.0511)
    world = TILE * 2**zoom
    x = (longitude + 180) / 360 * world
    phi = math.radians(lat)
    y = (1 - math.log(math.tan(phi) + 1 / math.cos(phi)) / math.pi) / 2 * world
    return x, y


def to_lat_lon(x: float, y: float, zoom: float) -> tuple[float, float]:
    world = TILE * 2**zoom
    longitude = x / world * 360 - 180
    latitude = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / world))))
    return latitude, longitude


@dataclass(frozen=True)
class Mercator:
    """Projeção do mapa com fundo: zoom inteiro dos tiles e escala
    fracionária `scale` (para o quadro enquadrar os pontos sem sobrar)."""

    zoom: int
    scale: float
    center_x: float  # pixel global do centro do quadro, no zoom dos tiles
    center_y: float
    screen_x: float  # centro do quadro na imagem
    screen_y: float

    def point(self, latitude: float, longitude: float) -> tuple[float, float]:
        x, y = to_pixel(latitude, longitude, self.zoom)
        return (self.screen_x + (x - self.center_x) * self.scale, self.screen_y + (y - self.center_y) * self.scale)

    def inverse(self, x: float, y: float) -> tuple[float, float]:
        return to_lat_lon(
            self.center_x + (x - self.screen_x) / self.scale, self.center_y + (y - self.screen_y) / self.scale,
            self.zoom,
        )

    def km_per_pixel(self) -> float:
        latitude, _ = self.inverse(self.screen_x, self.screen_y)
        return 40075.016686 * math.cos(math.radians(latitude)) / _world(self.zoom) / self.scale


def fit(latitudes, longitudes, width: float, height: float, pad: float, screen: tuple[float, float]) -> Mercator:
    """Projeção que enquadra os pontos num quadro width × height (com margem `pad`)."""
    xs, ys = zip(*(to_pixel(lat, lon, 0) for lat, lon in zip(latitudes, longitudes)))
    # Vão mínimo de ~0,02° para um ponto só ou pontos colados.
    minimum = 0.02 / 360 * TILE
    span_x = max(max(xs) - min(xs), minimum)
    span_y = max(max(ys) - min(ys), minimum)
    zoom_float = math.log2(min(width / (span_x * (1 + 2 * pad)), height / (span_y * (1 + 2 * pad))))
    zoom_float = max(min(zoom_float, MAX_ZOOM), MIN_ZOOM)
    zoom = math.floor(zoom_float)
    factor = 2**zoom
    return Mercator(
        zoom=zoom,
        scale=2 ** (zoom_float - zoom),
        center_x=(max(xs) + min(xs)) / 2 * factor,
        center_y=(max(ys) + min(ys)) / 2 * factor,
        screen_x=screen[0],
        screen_y=screen[1],
    )


def _cache_path(zoom: int, x: int, y: int) -> Path:
    root = _setting("REPORT_MAP_TILE_CACHE", os.path.join(tempfile.gettempdir(), "osm-tiles"))
    return Path(root) / str(zoom) / str(x) / f"{y}.png"


def _tile(zoom: int, x: int, y: int, deadline: float):
    from PIL import Image

    path = _cache_path(zoom, x, y)
    try:
        if path.exists() and time.time() - path.stat().st_mtime < CACHE_DAYS * 86400:
            return Image.open(BytesIO(path.read_bytes())).convert("RGB")
    except OSError:
        pass
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("tempo esgotado para baixar os tiles")
    url = _setting("REPORT_MAP_TILE_URL", DEFAULT_URL).format(z=zoom, x=x, y=y)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=min(TILE_TIMEOUT, remaining)) as response:  # noqa: S310 - URL dos settings
        content = response.read()
    image = Image.open(BytesIO(content)).convert("RGB")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_bytes(content)
        temporary.replace(path)
    except OSError:
        logger.warning("Não foi possível gravar o tile %s no cache.", path)
    return image


def basemap(projection: Mercator, box: tuple[int, int, int, int]):
    """Imagem do fundo para o retângulo `box` (esquerda, topo, direita, base)
    da imagem do mapa, ou None se não deu para montar."""
    if not enabled():
        return None
    from PIL import Image

    left, top, right, bottom = box
    x0 = projection.center_x + (left - projection.screen_x) / projection.scale
    x1 = projection.center_x + (right - projection.screen_x) / projection.scale
    y0 = projection.center_y + (top - projection.screen_y) / projection.scale
    y1 = projection.center_y + (bottom - projection.screen_y) / projection.scale
    tx0, tx1 = math.floor(x0 / TILE), math.floor((x1 - 1e-9) / TILE)
    ty0, ty1 = math.floor(y0 / TILE), math.floor((y1 - 1e-9) / TILE)
    if (tx1 - tx0 + 1) * (ty1 - ty0 + 1) > MAX_TILES:
        return None
    count = 2**projection.zoom
    canvas = Image.new("RGB", ((tx1 - tx0 + 1) * TILE, (ty1 - ty0 + 1) * TILE), "#E5E3DF")
    deadline = time.monotonic() + DEADLINE
    try:
        for ty in range(ty0, ty1 + 1):
            if not 0 <= ty < count:
                continue
            for tx in range(tx0, tx1 + 1):
                tile = _tile(projection.zoom, tx % count, ty, deadline)
                canvas.paste(tile, ((tx - tx0) * TILE, (ty - ty0) * TILE))
    except Exception as exc:  # noqa: BLE001 - sem rede ou tile ruim: mapa sem fundo
        logger.warning("Mapa do relatório sem o fundo do OpenStreetMap: %s", exc)
        return None
    crop = canvas.crop((
        round(x0 - tx0 * TILE), round(y0 - ty0 * TILE), round(x1 - tx0 * TILE), round(y1 - ty0 * TILE),
    ))
    image = crop.resize((right - left, bottom - top), Image.Resampling.LANCZOS)
    # Véu branco: os pontos e as linhas do relatório ficam à frente do fundo.
    return Image.blend(image, Image.new("RGB", image.size, "#FFFFFF"), 0.25)
