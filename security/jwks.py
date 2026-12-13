"""
Chaves públicas do manifold-api (JWKS), com cache.

A busca do JWKS passa pelo próprio manifold, que pode estar no meio da
cadeia que trouxe o token (eng-app → manifold → budget-engine).
Por isso a busca é rara e nunca derruba quem já tem chaves:

- as chaves valem 24 h (CACHE_TTL_SECONDS);
- token com kid desconhecido (chave nova gerada no admin do manifold) força
  uma nova busca, no máximo uma a cada REFRESH_MIN_INTERVAL_SECONDS (um kid
  inventado não vira uma busca por request);
- se a busca falhar e já houver chaves, elas continuam valendo e a próxima
  tentativa fica para daqui a RETRY_SECONDS; sem chaves, 503;
- vencido o prazo, uma thread busca e as outras seguem com as chaves atuais;
- `warm_up_in_background()` (chamado pelo wsgi) busca ao iniciar o processo, fora de
  qualquer request.
"""

from __future__ import annotations

import logging
import threading
import time

import requests
from django.conf import settings

logger = logging.getLogger(__name__)


class JWKSUnavailableError(Exception):
    """O serviço JWKS não está disponível ou retornou dados inválidos."""


def _valid_keys(data) -> list[dict]:
    keys = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(keys, list) or not keys:
        raise JWKSUnavailableError("O JWKS do Manifold não contém uma lista válida de chaves.")
    valid = [
        key
        for key in keys
        if isinstance(key, dict)
        and key.get("kty") == "OKP"
        and key.get("crv") == "Ed25519"
        and key.get("alg") == "EdDSA"
        and isinstance(key.get("kid"), str)
    ]
    if not valid:
        raise JWKSUnavailableError("O JWKS não contém chaves Ed25519 compatíveis.")
    return valid


class JWKSClient:
    CACHE_TTL_SECONDS = 24 * 60 * 60
    REFRESH_MIN_INTERVAL_SECONDS = 30
    RETRY_SECONDS = 60
    REQUEST_TIMEOUT_SECONDS = 5

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._keys: list[dict] | None = None
        self._expires_at = 0.0
        self._last_forced: float | None = None
        self._lock = threading.Lock()

    def get_keys(self) -> list[dict]:
        keys = self._keys
        if keys is not None and self._clock() < self._expires_at:
            return keys
        return self._refresh(force=False)

    def get_key(self, kid: str) -> dict:
        for key in self.get_keys():
            if key.get("kid") == kid:
                return key
        # Chave nova no manifold: busca de novo (com limite de frequência).
        for key in self._refresh(force=True):
            if key.get("kid") == kid:
                return key
        raise KeyError(f"Chave JWKS não encontrada para kid={kid}.")

    def warm_up(self) -> None:
        """Busca as chaves agora; sem manifold no ar, fica para o primeiro token."""
        if not getattr(settings, "MANIFOLD_JWKS_URL", ""):
            return
        try:
            self._refresh(force=False)
        except JWKSUnavailableError as exc:
            logger.warning("JWKS não carregado ao iniciar (%s); nova tentativa no primeiro token.", exc)

    def clear_cache(self) -> None:
        with self._lock:
            self._keys = None
            self._expires_at = 0.0
            self._last_forced = None

    def _refresh(self, *, force: bool) -> list[dict]:
        # Sem chaves, ou atrás de um kid novo, espera a busca em andamento;
        # com chaves só vencidas, quem chega durante a busca usa as atuais.
        if self._keys is None or force:
            acquired = self._lock.acquire(timeout=self.REQUEST_TIMEOUT_SECONDS + 1)
        else:
            acquired = self._lock.acquire(blocking=False)
        if not acquired:
            if self._keys is None:
                raise JWKSUnavailableError("Busca do JWKS em andamento demorou demais.")
            return self._keys
        try:
            now = self._clock()
            if self._keys is not None:
                if not force and now < self._expires_at:
                    return self._keys  # outra thread acabou de buscar
                recent = self._last_forced is not None and now - self._last_forced < self.REFRESH_MIN_INTERVAL_SECONDS
                if force and recent:
                    return self._keys
            if force:
                self._last_forced = now
            try:
                keys = _valid_keys(self._download())
            except JWKSUnavailableError as exc:
                if self._keys is None:
                    raise
                logger.warning("JWKS indisponível (%s); seguindo com as chaves em cache.", exc)
                self._expires_at = now + self.RETRY_SECONDS
                return self._keys
            self._keys = keys
            self._expires_at = now + self.CACHE_TTL_SECONDS
            return keys
        finally:
            self._lock.release()

    def _download(self):
        url = getattr(settings, "MANIFOLD_JWKS_URL", "")
        if not url:
            raise JWKSUnavailableError("MANIFOLD_JWKS_URL não foi configurada.")
        try:
            response = requests.get(url, timeout=self.REQUEST_TIMEOUT_SECONDS)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            raise JWKSUnavailableError("Não foi possível consultar o JWKS do Manifold.") from exc


jwks_client = JWKSClient()


def warm_up_in_background() -> None:
    """Busca as chaves numa thread, sem atrasar o início do worker."""
    threading.Thread(target=jwks_client.warm_up, name="jwks-warm-up", daemon=True).start()
