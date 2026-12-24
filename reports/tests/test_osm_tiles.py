import tempfile
from io import BytesIO
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from PIL import Image

from reports import osm_tiles
from reports.ner_map import MapLegend, MapPoint, render_map

GREEN = (40, 160, 60)


def tile_png() -> bytes:
    output = BytesIO()
    Image.new("RGB", (256, 256), GREEN).save(output, format="PNG")
    return output.getvalue()


class FakeResponse:
    def __init__(self, content):
        self.content = content

    def read(self):
        return self.content

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


POINTS = [MapPoint(-15.70, -47.90, "ST1", "station", line=True), MapPoint(-16.10, -48.20, "Origem", "refinaria")]
LEGEND = [MapLegend("station", "Estação", "#35623E"), MapLegend("refinaria", "Refinaria", "#C2620A")]


def corner_pixel(png: bytes):
    # Ponto dentro do quadro do mapa, longe dos rótulos (canto superior esquerdo).
    return Image.open(BytesIO(png)).convert("RGB").getpixel((90, 90))


class OsmTilesTests(SimpleTestCase):
    def setUp(self):
        self.cache = tempfile.mkdtemp()

    def test_projecao_ida_e_volta(self):
        x, y = osm_tiles.to_pixel(-15.78, -47.93, 10)
        latitude, longitude = osm_tiles.to_lat_lon(x, y, 10)
        self.assertAlmostEqual(latitude, -15.78, places=6)
        self.assertAlmostEqual(longitude, -47.93, places=6)
        projection = osm_tiles.fit([-15.78, -15.70], [-47.93, -47.90], 1060, 620, 0.12, (600, 380))
        self.assertGreaterEqual(projection.zoom, osm_tiles.MIN_ZOOM)
        self.assertLessEqual(projection.zoom, osm_tiles.MAX_ZOOM)
        self.assertTrue(1 <= projection.scale < 2)
        self.assertGreater(projection.km_per_pixel(), 0)

    def test_fundo_com_os_tiles_e_cache(self):
        with override_settings(REPORT_MAP_TILES=True, REPORT_MAP_TILE_CACHE=self.cache), patch(
            "reports.osm_tiles.urllib.request.urlopen", side_effect=lambda *a, **k: FakeResponse(tile_png())
        ) as urlopen:
            png = render_map((-15.78, -47.93), "Canteiro de obras", POINTS, LEGEND)
            calls = urlopen.call_count
            self.assertGreater(calls, 0)
            request = urlopen.call_args[0][0]
            self.assertIn("tile.openstreetmap.org", request.full_url)
            self.assertIn("OrcamentoInfra", request.get_header("User-agent"))
            # Segunda vez: tudo do cache em disco.
            render_map((-15.78, -47.93), "Canteiro de obras", POINTS, LEGEND)
            self.assertEqual(urlopen.call_count, calls)
        red, green, blue = corner_pixel(png)
        # Fundo verde (com o véu branco de 25 %).
        self.assertGreater(green, red + 40)

    def test_sem_rede_sai_o_esquema(self):
        with override_settings(REPORT_MAP_TILES=True, REPORT_MAP_TILE_CACHE=self.cache), patch(
            "reports.osm_tiles.urllib.request.urlopen", side_effect=OSError("sem rede")
        ):
            png = render_map((-15.78, -47.93), "Canteiro de obras", POINTS, LEGEND)
        self.assertEqual(corner_pixel(png), (255, 255, 255))

    def test_desligado_nao_baixa(self):
        with override_settings(REPORT_MAP_TILES=False), patch("reports.osm_tiles.urllib.request.urlopen") as urlopen:
            render_map((-15.78, -47.93), "Canteiro de obras", POINTS, LEGEND)
        urlopen.assert_not_called()
