"""Medição de tempo por requisição — plug and play.

Liga com a variável de ambiente PERF_ENABLED=True; desligada, nada daqui
roda. Para cada requisição mede:

- total: do primeiro ao último byte dentro do serviço;
- db: tempo e número de consultas ao banco;
- ext: chamadas HTTP de saída (requests), em tempo de relógio;
- app: o resto, ou seja, o código Python.

Os números vão no cabeçalho Server-Timing. Quando o serviço chamado também
mede, os números dele somam nos campos deep-*: a cadeia inteira (manifold →
budget-engine → composition-engine → ...) fica dividida em banco (deep-db),
Python (deep-app), rede entre os serviços (deep-net) e chamadas a serviços
que não medem (deep-other).

deep-queries é a contagem de consultas da cadeia (não é tempo).

Quem liga: o botão do admin do manifold (Desempenho). Com ele ligado, o
manifold marca as chamadas que faz com o cabeçalho X-Perf: 1, e cada
serviço mede só as requisições marcadas, repassando a marca para os que
chamar. PERF_ENABLED=True no ambiente força a medição de tudo (emergência).

Para remover: tirar o middleware do settings e apagar este arquivo. O
arquivo é igual em todos os serviços Python; o Django usa
PerfTimingMiddleware e o FastAPI, PerfTimingASGIMiddleware.
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import os
import re
import threading
import time

ENABLED = os.environ.get("PERF_ENABLED", "False").strip().lower() in ("1", "true", "yes", "on")

_current: contextvars.ContextVar["Collector | None"] = contextvars.ContextVar("perf_collector", default=None)

HEADER = "X-Perf"


def requested(value) -> bool:
    """A requisição veio marcada para medir (X-Perf: 1)?"""
    return str(value or "").strip() == "1"


FIELDS = ("total", "app", "db", "ext", "deep-db", "deep-app", "deep-net", "deep-other", "deep-queries")


class Collector:
    """Números de uma requisição; aceita chamadas de várias threads."""

    def __init__(self) -> None:
        self.started = time.perf_counter()
        self.db_ms = 0.0
        self.db_queries = 0
        self.calls: list[tuple[float, float]] = []
        self.down_total = 0.0  # total informado pelos serviços que medem
        self.down_db = 0.0
        self.down_app = 0.0
        self.down_net = 0.0
        self.down_other = 0.0  # deep-other informado por eles
        self.down_queries = 0.0
        self.unmeasured = 0.0  # chamadas a serviços que não medem
        self._lock = threading.Lock()

    def add_query(self, elapsed_ms: float) -> None:
        with self._lock:
            self.db_ms += elapsed_ms
            self.db_queries += 1

    def add_call(self, started: float, ended: float, timing: dict | None) -> None:
        with self._lock:
            self.calls.append((started, ended))
            if timing and "total" in timing:
                self.down_total += timing["total"]
                self.down_db += timing.get("deep-db", timing.get("db", 0.0))
                self.down_app += timing.get("deep-app", timing.get("app", 0.0))
                self.down_net += timing.get("deep-net", 0.0)
                self.down_other += timing.get("deep-other", 0.0)
                self.down_queries += timing.get("deep-queries", 0.0)
            else:
                # Serviço que não mede: não dá para separar rede de processamento.
                self.unmeasured += (ended - started) * 1000

    def ext_ms(self) -> float:
        """Tempo de relógio das chamadas de saída (paralelas contam uma vez)."""
        with self._lock:
            calls = sorted(self.calls)
        total = 0.0
        current_start = current_end = None
        for begin, end in calls:
            if current_end is None or begin > current_end:
                if current_end is not None:
                    total += current_end - current_start
                current_start, current_end = begin, end
            else:
                current_end = max(current_end, end)
        if current_end is not None:
            total += current_end - current_start
        return total * 1000

    def finish(self) -> dict:
        total = (time.perf_counter() - self.started) * 1000
        ext = self.ext_ms()
        app = max(total - self.db_ms - ext, 0.0)
        # Rede até os serviços chamados: o que a chamada levou menos o que o
        # serviço disse que gastou lá dentro. Com chamadas paralelas é aproximado.
        net = max(ext - self.down_total - self.unmeasured, 0.0)
        return {
            "total": total,
            "app": app,
            "db": self.db_ms,
            "db_queries": self.db_queries,
            "ext": ext,
            "ext_calls": len(self.calls),
            "deep-db": self.db_ms + self.down_db,
            "deep-app": app + self.down_app,
            "deep-net": net + self.down_net,
            "deep-other": self.unmeasured + self.down_other,
            # Contagem (não é tempo): vai no Server-Timing como dur.
            "deep-queries": self.db_queries + self.down_queries,
        }


def current() -> Collector | None:
    return _current.get()


def start() -> contextvars.Token:
    return _current.set(Collector())


def stop(token: contextvars.Token) -> None:
    _current.reset(token)


def parse_server_timing(header: str | None) -> dict:
    """'total;dur=12.5, db;dur=3;desc="2"' → {'total': 12.5, 'db': 3.0}."""
    values = {}
    for part in (header or "").split(","):
        name, _, rest = part.strip().partition(";")
        match = re.search(r"dur=([0-9.]+)", rest)
        if name and match:
            values[name.strip()] = float(match.group(1))
    return values


def server_timing_header(values: dict) -> str:
    parts = []
    for name in FIELDS:
        if name not in values:
            continue
        item = f"{name};dur={values[name]:.0f}" if name == "deep-queries" else f"{name};dur={values[name]:.1f}"
        if name == "db":
            item += f';desc="{values.get("db_queries", 0)} consultas"'
        elif name == "ext":
            item += f';desc="{values.get("ext_calls", 0)} chamadas"'
        parts.append(item)
    return ", ".join(parts)


_installed = False
_install_lock = threading.Lock()


def install() -> None:
    """Mede as chamadas do requests e leva a medição para as threads."""
    global _installed
    with _install_lock:
        if _installed:
            return
        _installed = True

    try:
        import requests
    except ImportError:  # pragma: no cover
        requests = None

    if requests is not None:
        original_send = requests.sessions.Session.send

        def send(self, request, **kwargs):
            collector = _current.get()
            if collector is None:
                return original_send(self, request, **kwargs)
            # Quem é chamado também mede e devolve os números.
            request.headers[HEADER] = "1"
            began = time.perf_counter()
            try:
                response = original_send(self, request, **kwargs)
            except Exception:
                collector.add_call(began, time.perf_counter(), None)
                raise
            collector.add_call(began, time.perf_counter(), parse_server_timing(response.headers.get("Server-Timing")))
            return response

        requests.sessions.Session.send = send

    original_submit = concurrent.futures.ThreadPoolExecutor.submit

    def submit(self, fn, /, *args, **kwargs):
        if _current.get() is None:
            return original_submit(self, fn, *args, **kwargs)
        context = contextvars.copy_context()
        return original_submit(self, context.run, fn, *args, **kwargs)

    concurrent.futures.ThreadPoolExecutor.submit = submit


class PerfTimingMiddleware:
    """Middleware Django: o primeiro da lista, para medir todos os outros."""

    def __init__(self, get_response):
        install()
        self.get_response = get_response

    def active(self, request) -> bool:
        """Mede com PERF_ENABLED ou quando a requisição vem marcada."""
        return ENABLED or requested(request.headers.get(HEADER))

    def __call__(self, request):
        if not self.active(request):
            return self.get_response(request)

        from contextlib import ExitStack

        from django.db import connections

        token = start()
        collector = _current.get()

        def measure_query(execute, sql, params, many, context):
            began = time.perf_counter()
            try:
                return execute(sql, params, many, context)
            finally:
                collector.add_query((time.perf_counter() - began) * 1000)

        try:
            with ExitStack() as stack:
                for connection in connections.all():
                    stack.enter_context(connection.execute_wrapper(measure_query))
                response = self.get_response(request)
            values = collector.finish()
        finally:
            stop(token)

        response["Server-Timing"] = server_timing_header(values)
        self.record(request, response, values)
        return response

    def record(self, request, response, values: dict) -> None:
        """Gancho para guardar a medição (o manifold usa)."""


class PerfTimingASGIMiddleware:
    """Middleware ASGI (FastAPI): app.add_middleware(PerfTimingASGIMiddleware)."""

    def __init__(self, app):
        install()
        self.app = app

    async def __call__(self, scope, receive, send):
        marked = any(name == b"x-perf" and requested(value.decode("latin-1")) for name, value in scope.get("headers", []))
        if scope["type"] != "http" or not (ENABLED or marked):
            await self.app(scope, receive, send)
            return

        token = start()
        collector = _current.get()

        async def send_with_timing(message):
            if message["type"] == "http.response.start":
                header = server_timing_header(collector.finish()).encode()
                message = {**message, "headers": [*message.get("headers", []), (b"server-timing", header)]}
            await send(message)

        try:
            await self.app(scope, receive, send_with_timing)
        finally:
            stop(token)
