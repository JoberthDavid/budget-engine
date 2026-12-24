from app.adapters.composition_engine import CompositionEngineAdapter
from app.adapters.http_session import shared_session
from ner.adapters.pricebook_stations import PricebookStationAdapter
from quotations.adapters.pricebook_prices import PricebookMaterialPriceAdapter


def test_adaptadores_reaproveitam_a_mesma_sessao():
    session = shared_session()
    assert CompositionEngineAdapter(base_url="http://m", token="t").session is session
    assert PricebookMaterialPriceAdapter(base_url="http://m", token="t").session is session
    assert PricebookStationAdapter(base_url="http://m", token="t").session is session


def test_sessao_sem_cookies_e_com_https_no_proxy():
    session = shared_session()
    assert session.headers["X-Forwarded-Proto"] == "https"
    assert session.get_adapter("http://manifold-api:8000").poolmanager.connection_pool_kw["maxsize"] == 32
    # Nenhum domínio aceito: cookie de resposta não é guardado nem reenviado.
    assert session.cookies._policy.allowed_domains() == []
