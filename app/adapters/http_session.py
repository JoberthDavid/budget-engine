"""Sessão HTTP compartilhada pelo processo para as chamadas ao manifold.

Reaproveita as conexões (keep-alive) em vez de abrir uma conexão TCP/TLS
nova a cada chamada: um cálculo de orçamento faz centenas delas. Não guarda
cookies, porque serve a todos os usuários. X-Forwarded-Proto: https deixa o
manifold chamado pelo endereço interno (http://manifold-api:8000) aceitar a
chamada sem redirecionar para o HTTPS público; pelo Caddy, ele sobrescreve.
"""

from http.cookiejar import DefaultCookiePolicy

import requests
from requests.adapters import HTTPAdapter

_SESSION: requests.Session | None = None


def shared_session() -> requests.Session:
    global _SESSION
    if _SESSION is None:
        session = requests.Session()
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=32)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        session.headers["X-Forwarded-Proto"] = "https"
        _SESSION = session
    return _SESSION
