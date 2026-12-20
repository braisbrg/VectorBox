"""Cliente de Streaming Availability (MovieOfTheNight) — vía DIRECTA.

Base `https://api.movieofthenight.com/v4` y cabecera `X-Api-Key`. **No es la de RapidAPI**,
que usa otra URL (`streaming-availability.p.rapidapi.com`, sin `/v4`) y otra cabecera
(`X-RapidAPI-Key`). La clave del proyecto se sacó del panel de MovieOfTheNight, así que es
la directa; por eso la variable se llama `MOVIEOFTHENIGHT_API_KEY` y no `RAPIDAPI_KEY`,
que nombraría al mercado y no al proveedor.

**La cuota es de 1000 peticiones al MES**, así que este cliente no se llama nunca desde el
camino de un request de usuario: sólo desde la pasada diaria del orquestador. Cada respuesta
trae `X-Quota-Granted/Used/Reset`, o sea que el consumo se MIDE y no se estima — se registra
en cada llamada para que agotar la cuota sea visible antes de que pase, no después.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Dict, Iterator, List, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)

BASE_URL = "https://api.movieofthenight.com/v4"

# Servicios de la API ↔ IDs de proveedor de TMDB, que es lo que guarda `StreamingProvider`.
# Mapa explícito y corto a propósito: la API devuelve sus propios ids (`netflix`, `prime`)
# y nosotros guardamos números de TMDB, así que sin esto no se puede cruzar con lo que el
# usuario ha elegido. Los 11 disponibles en ES, verificados contra /countries/es el
# 2026-08-11. Si aparece uno nuevo, el que falte simplemente no se cruza — no rompe nada.
SERVICE_TO_TMDB_PROVIDER: Dict[str, int] = {
    "netflix": 8,
    "prime": 119,
    "disney": 337,
    "hbo": 1899,        # HBO Max
    "apple": 350,       # Apple TV+
    "mubi": 11,
    "skyshowtime": 1773,
    "crunchyroll": 283,
    "plutotv": 300,
    "curiosity": 190,
    "zee5": 232,
}

# Para pintar el nombre en la ficha. Sólo los que `.title()` escribe mal — los otros
# cuatro (netflix, mubi, crunchyroll, curiosity) salen bien solos y no hace falta
# repetirlos aquí para que luego se desincronicen.
SERVICE_DISPLAY_NAME: Dict[str, str] = {
    "prime": "Prime Video",
    "disney": "Disney+",
    "hbo": "HBO Max",
    "apple": "Apple TV+",
    "skyshowtime": "SkyShowtime",
    "plutotv": "Pluto TV",
    "zee5": "ZEE5",
}


def nombre_servicio(service_id: Optional[str]) -> str:
    return SERVICE_DISPLAY_NAME.get(service_id or "", (service_id or "").title())


# Sólo la suscripción cuenta como "está en tus servicios": que una película se pueda
# ALQUILAR en Prime no es que la tengas incluida, y mezclarlo llenaría las filas de
# títulos que en realidad hay que pagar aparte.
SUBSCRIPTION_TYPES = {"subscription", "addon"}


class StreamingAvailabilityClient:
    """Lector de `/changes`. Sin escrituras, sin caché propia: el resultado va a Postgres."""

    def __init__(self, api_key: Optional[str] = None, timeout: float = 30.0):
        self.api_key = api_key or os.getenv("MOVIEOFTHENIGHT_API_KEY")
        self.enabled = bool(self.api_key)
        self._client = httpx.AsyncClient(
            base_url=BASE_URL,
            headers={"X-Api-Key": self.api_key or "", "User-Agent": "VectorBox/1.0"},
            timeout=timeout,
        )
        self.quota_granted: Optional[int] = None
        self.quota_used: Optional[int] = None
        self.requests_made = 0
        # "0 cambios" y "la API no contestó" salen idénticos si sólo se cuenta lo
        # devuelto — y ésa es exactamente la forma en que la Señal C estuvo muerta
        # semanas sin que nada fallara. El contador separa las dos.
        self.errors = 0

    async def aclose(self) -> None:
        await self._client.aclose()

    def _registrar_cuota(self, headers) -> None:
        try:
            raw_granted = headers.get("X-Quota-Granted")
            if raw_granted is not None:
                self.quota_granted = int(raw_granted) or self.quota_granted
            raw_used = headers.get("X-Quota-Used")
            if raw_used is not None:
                self.quota_used = int(raw_used)
        except (TypeError, ValueError):
            pass

    async def _get_json(self, path: str, *, log_label: str, params: Optional[dict] = None) -> Optional[dict]:
        """Shared HTTP GET with quota header recording and error accounting (off-request only)."""
        if not self.enabled:
            logger.info("[streaming] MOVIEOFTHENIGHT_API_KEY no configurada — nada que hacer")
            return None
        try:
            r = await self._client.get(path, params=params)
            self.requests_made += 1
            self._registrar_cuota(r.headers)
            r.raise_for_status()
            return r.json()
        except httpx.HTTPStatusError as e:
            logger.error(f"[streaming] {log_label}: HTTP {e.response.status_code}")
            self.errors += 1
            return None
        except Exception as e:
            logger.error(f"[streaming] {log_label}: {type(e).__name__} {e}")
            self.errors += 1
            return None

    async def fetch_changes(
        self,
        country: str,
        change_type: str,
        catalogs: List[str],
        max_pages: int = 4,
    ) -> List[dict]:
        """Devuelve [{tmdb_id, service, change_type, option_type, effective_at, link}]."""
        if not self.enabled:
            logger.info("[streaming] MOVIEOFTHENIGHT_API_KEY no configurada — nada que hacer")
            return []

        salida: List[dict] = []
        cursor: Optional[str] = None
        for _ in range(max_pages):
            params = {
                "country": country,
                "change_type": change_type,
                "item_type": "show",
                "show_type": "movie",
                "catalogs": ",".join(catalogs),
                "order_direction": "desc",
            }
            if cursor:
                params["cursor"] = cursor
            data = await self._get_json("/changes", log_label=f"{change_type} {country}", params=params)
            if not data:
                break

            shows = data.get("shows") or {}
            for c in data.get("changes") or []:
                show = shows.get(str(c.get("showId"))) or {}
                tmdb_id = _tmdb_id_de(show.get("tmdbId"))
                if tmdb_id is None:
                    continue
                salida.append({
                    "tmdb_id": tmdb_id,
                    "service": (c.get("service") or {}).get("id"),
                    "change_type": c.get("changeType"),
                    "option_type": c.get("streamingOptionType"),
                    "effective_at": _fecha_de(c.get("timestamp")),
                    "link": c.get("link"),
                })
            if not data.get("hasMore"):
                break
            cursor = data.get("nextCursor")
            if not cursor:
                break
        return salida

    async def fetch_top_shows(
        self,
        country: str,
        service: str,
        show_type: str = "movie",
    ) -> List[dict]:
        """Fetch service Top-10 chart via GET /shows/top (strictly off-request batch use)."""
        data = await self._get_json(
            "/shows/top",
            log_label=f"top_shows {country}/{service}",
            params={"country": country.lower(), "service": service.lower(), "show_type": show_type},
        )
        if not data:
            return []
        raw_items = data if isinstance(data, list) else (data.get("shows") or data.get("results") or [])
        out: List[dict] = []
        for idx, show in enumerate(raw_items, 1):
            if not isinstance(show, dict):
                continue
            tmdb_id = _tmdb_id_de(show.get("tmdbId"))
            if tmdb_id is None:
                continue
            out.append({
                "tmdb_id": tmdb_id,
                "service": service.lower(),
                "rank": idx,
                "title": show.get("title") or "",
                "year": show.get("releaseYear"),
            })
        return out

    async def fetch_country_services(self, country: str) -> Dict[str, dict]:
        """Fetch available streaming services for a country via GET /countries/{country}."""
        cc = country.lower()
        data = await self._get_json(f"/countries/{cc}", log_label=f"country {cc}")
        if not data:
            return {}
        services_raw = data.get("services") or {}
        entries = services_raw.values() if isinstance(services_raw, dict) else services_raw
        out: Dict[str, dict] = {}
        for svc in entries:
            if not isinstance(svc, dict) or not svc.get("id"):
                continue
            sid = str(svc["id"]).lower()
            out[sid] = {
                "id": sid,
                "name": svc.get("name") or nombre_servicio(sid),
                "home_page": svc.get("homePage"),
                "tmdb_provider_id": SERVICE_TO_TMDB_PROVIDER.get(sid),
            }
        return out


def _tmdb_id_de(valor: Optional[str]) -> Optional[int]:
    """`"movie/823464"` → `823464`. Las series vienen como `tv/...` y se descartan."""
    if not valor or not isinstance(valor, str):
        return None
    tipo, _, num = valor.partition("/")
    if tipo != "movie" or not num.isdigit():
        return None
    return int(num)


def _fecha_de(ts) -> Optional[datetime]:
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None
