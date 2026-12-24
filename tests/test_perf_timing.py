from django.db import connection
from django.http import HttpResponse
from django.test import RequestFactory, TestCase

from config.perf_timing import PerfTimingMiddleware, parse_server_timing


class PerfTimingMiddlewareTests(TestCase):
    """Medição plug and play (PERF_ENABLED): banco e Python no Server-Timing."""

    def test_devolve_banco_python_e_consultas(self):
        def view(request):
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.execute("SELECT 2")
            return HttpResponse("ok")

        response = PerfTimingMiddleware(view)(RequestFactory().get("/x"))

        values = parse_server_timing(response["Server-Timing"])
        self.assertEqual(values["deep-queries"], 2)
        self.assertIn('db;dur=', response["Server-Timing"])
        self.assertIn('desc="2 consultas"', response["Server-Timing"])
        self.assertGreaterEqual(values["total"], values["db"])
