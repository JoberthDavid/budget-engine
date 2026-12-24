from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory, TestCase

from config.perf_timing import PerfTimingMiddleware, parse_server_timing


def view(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.execute("SELECT 2")
    return HttpResponse("ok")


class PerfTimingMiddlewareTests(TestCase):
    """Medição plug and play: só mede o que o manifold marca (X-Perf: 1)."""

    def test_marcada_devolve_banco_python_e_consultas(self):
        response = PerfTimingMiddleware(view)(RequestFactory().get("/x", HTTP_X_PERF="1"))

        values = parse_server_timing(response["Server-Timing"])
        self.assertEqual(values["deep-queries"], 2)
        self.assertIn('desc="2 consultas"', response["Server-Timing"])
        self.assertGreaterEqual(values["total"], values["db"])

    def test_sem_marca_so_passa(self):
        response = PerfTimingMiddleware(view)(RequestFactory().get("/x"))
        self.assertFalse(response.has_header("Server-Timing"))
