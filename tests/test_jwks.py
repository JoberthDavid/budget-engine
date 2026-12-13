"""Cache do JWKS: prazo longo, chave nova, falha do manifold e busca ao iniciar."""

import pytest
import requests

from security import jwks

URL = "http://manifold.test/.well-known/jwks.json"


def jwk(kid):
    return {"kty": "OKP", "crv": "Ed25519", "alg": "EdDSA", "kid": kid, "x": "AAAA"}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def manifold(settings, monkeypatch):
    """O JWKS publicado (lista de kids) e as buscas feitas."""
    settings.MANIFOLD_JWKS_URL = URL
    state = {"kids": ["k1"], "calls": 0, "down": False}

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {"keys": [jwk(kid) for kid in state["kids"]]}

    def get(url, timeout):
        state["calls"] += 1
        if state["down"]:
            raise requests.ConnectionError("fora do ar")
        return Response()

    monkeypatch.setattr(jwks.requests, "get", get)
    return state


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def client(clock):
    return jwks.JWKSClient(clock=clock)


def test_keys_are_kept_for_24_hours(manifold, client, clock):
    client.get_keys()
    clock.now += 23 * 3600
    client.get_keys()
    assert manifold["calls"] == 1

    clock.now += 2 * 3600
    client.get_keys()
    assert manifold["calls"] == 2


def test_new_key_on_the_manifold_is_fetched_on_first_use(manifold, client, clock):
    assert client.get_key("k1")["kid"] == "k1"
    manifold["kids"] = ["k1", "k2"]  # chave gerada no admin do manifold

    assert client.get_key("k2")["kid"] == "k2"
    assert manifold["calls"] == 2


def test_unknown_kids_do_not_turn_into_a_fetch_per_request(manifold, client, clock):
    client.get_keys()
    clock.now += 60
    for kid in ("x1", "x2", "x3"):
        with pytest.raises(KeyError):
            client.get_key(kid)
    assert manifold["calls"] == 2  # uma busca forçada para os três

    clock.now += client.REFRESH_MIN_INTERVAL_SECONDS
    with pytest.raises(KeyError):
        client.get_key("x4")
    assert manifold["calls"] == 3


def test_manifold_down_keeps_the_cached_keys(manifold, client, clock):
    client.get_keys()
    manifold["down"] = True
    clock.now += client.CACHE_TTL_SECONDS + 1

    assert client.get_key("k1")["kid"] == "k1"
    assert manifold["calls"] == 2

    # Nova tentativa só depois de RETRY_SECONDS.
    client.get_keys()
    assert manifold["calls"] == 2
    clock.now += client.RETRY_SECONDS
    manifold["down"] = False
    client.get_keys()
    assert manifold["calls"] == 3


def test_manifold_down_without_keys_is_unavailable(manifold, client):
    manifold["down"] = True
    with pytest.raises(jwks.JWKSUnavailableError):
        client.get_keys()


def test_expired_keys_are_served_while_another_thread_fetches(manifold, client, clock):
    client.get_keys()
    clock.now += client.CACHE_TTL_SECONDS + 1
    client._lock.acquire()  # outra thread buscando
    try:
        assert client.get_keys()[0]["kid"] == "k1"
    finally:
        client._lock.release()
    assert manifold["calls"] == 1


def test_warm_up(manifold, client, settings):
    client.warm_up()
    assert manifold["calls"] == 1

    other = jwks.JWKSClient()
    manifold["down"] = True
    other.warm_up()  # sem exceção: tenta de novo no primeiro token
    assert manifold["calls"] == 2

    settings.MANIFOLD_JWKS_URL = ""
    jwks.JWKSClient().warm_up()
    assert manifold["calls"] == 2
