"""Comedor (módulo 4), conexión real: reservas del docente para su calendario.

Ruta interna de M4 (swagger /docs, tag Integracion), con el token de SERVICIO de CORE (nunca el del docente):
  GET {DINING_BASE_URL}/internal/v1/reservations?userId=&from=YYYY-MM-DD&to=YYYY-MM-DD[&cursor=]
  -> {items: [{id, type: DINING_RESERVATION, title, siteId, startAt, endAt, status}], nextCursor}
Fechas en UTC. Las canceladas no se listan. Estados: RESERVED | ATTENDED (RESERVED = CONFIRMED en nuestro calendario).
La ruta interna no trae monto: la reserva queda sin monto (no se muestra). El parser sigue entendiendo la forma de
`/reservations/me` (`slot.startAt`, `cost.amount`, `cost.currency` o los campos planos) por si M4 vuelve a mandarla.
"""

from __future__ import annotations

import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.errors import UpstreamError
from app.time import to_local

from .base import AcademicEvent, CampusClient, DiningReservation, Purchase
from .http import HttpClient

log = logging.getLogger("app.integrations.campus_dining_live")

# Si viene monto sin moneda (forma vieja de M4) se asumen pesos y se loguea.
DEFAULT_CURRENCY = "ARS"

MAX_PAGES = 10  # tope de páginas de `cursor` (igual que Tienda)

# Tope de magnitud: un monto mayor es formato inesperado (evita exponentes enormes como "1E+999999999").
MAX_AMOUNT = Decimal("1e12")

STATUS = {"RESERVED": "CONFIRMED", "CONFIRMED": "CONFIRMED", "ATTENDED": "ATTENDED", "CANCELLED": "CANCELLED"}


def _pick(d: dict, *keys: str, default: Any = None) -> Any:
    for k in keys:
        if d.get(k) is not None:
            return d[k]
    return default


def _filled(v: Any) -> bool:
    """Un string vacío o solo con espacios cuenta como faltante; 0 no (es un valor real)."""
    return v is not None and not (isinstance(v, str) and not v.strip())


def _money(amount: Any) -> str:
    """Monto como string decimal "1500.00". NaN/Infinity, negativo o > 1e12 es formato inesperado (ValueError -> 502).
    El cero con signo ("-0", -0.0) se normaliza a "0.00"."""
    value = Decimal(str(amount).strip())
    if not value.is_finite() or value < 0 or value.copy_abs() > MAX_AMOUNT:
        raise ValueError(f"monto inválido: {amount!r}")
    if value == 0:
        value = Decimal(0)
    return f"{value:.2f}"


def _slot_at(raw: str) -> datetime:
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    # M4 manda UTC: si viene sin zona horaria se asume UTC, así todas son comparables al ordenar.
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _reservation(d: dict) -> DiningReservation:
    raw_site = d.get("site")
    site: dict = raw_site if isinstance(raw_site, dict) else {}
    raw_slot, raw_cost = d.get("slot"), d.get("cost")
    slot_obj: dict = raw_slot if isinstance(raw_slot, dict) else {}
    cost: dict = raw_cost if isinstance(raw_cost, dict) else {}
    # `_filled` y no `or`: un `cost.amount` en 0 es un valor real, no "faltante"; "" sí es faltante.
    start_at = _pick(d, "startAt") or slot_obj.get("startAt")
    slot = str(start_at if _filled(start_at) else _pick(d, "slotAt", "slot_at", "date", "fecha"))
    end_at = _pick(d, "endAt") or slot_obj.get("endAt")
    reservation_id = str(_pick(d, "reservationId", "id"))
    cost_amt = cost.get("amount")
    amount = cost_amt if _filled(cost_amt) else _pick(d, "amount", "price")
    currency = None
    if _filled(amount):
        cost_cur = cost.get("currency")
        currency = cost_cur if _filled(cost_cur) else _pick(d, "currency")
        if not _filled(currency):
            log.warning("dining_currency_missing", extra={"reservationId": reservation_id})
            currency = DEFAULT_CURRENCY
    title = _pick(d, "title")
    site_name = _pick(d, "siteName", default=site.get("name"))
    return DiningReservation(
        reservation_id=reservation_id,
        site_id=str(_pick(d, "siteId", default=site.get("id", ""))),
        site_name=str(site_name) if _filled(site_name) else None,
        slot_at=_slot_at(slot),
        # La ruta interna no manda monto (AC-3): None, sin warning.
        amount=_money(amount) if _filled(amount) else None,
        currency=str(currency) if currency is not None else None,
        status=STATUS.get(str(_pick(d, "status", default="RESERVED")).upper(), "CONFIRMED"),
        end_at=_slot_at(str(end_at)) if _filled(end_at) else None,
        title=str(title) if _filled(title) else None,
    )


class DiningLive(CampusClient):
    """Reservas reales de Comedor. Eventos y compras se delegan en `rest` (otro adaptador)."""

    def __init__(self, http: HttpClient, rest: CampusClient, path: str = "/internal/v1/reservations"):
        self.http = http
        self._rest = rest
        self.path = path

    def list_academic_events(self, user_id: str, start: date, end: date) -> list[AcademicEvent]:
        return self._rest.list_academic_events(user_id, start, end)

    def list_purchases(self, user_id: str) -> list[Purchase]:
        return self._rest.list_purchases(user_id)

    def list_dining_reservations(self, user_id: str, start: date, end: date) -> list[DiningReservation]:
        out: list[DiningReservation] = []
        cursor: str | None = None
        for _ in range(MAX_PAGES):
            # M4 filtra por fecha UTC; el rango del calendario es local: se pide un día de margen a cada lado.
            params = {
                "userId": user_id,
                "from": (start - timedelta(days=1)).isoformat(),
                "to": (end + timedelta(days=1)).isoformat(),
            }
            if cursor:
                params["cursor"] = cursor
            resp = self.http.request("GET", self.path, params=params, template=self.path)
            if resp.status_code == 404:
                return out
            if resp.status_code >= 400:
                err = self.http.rejected(resp)
                # 401/403: token de servicio sin permiso en M4; el `code` de G4 ayuda a diagnosticarlo.
                log.warning(
                    "dining_rejected",
                    extra={"upstreamStatus": resp.status_code, "upstreamCode": err.upstream_code},
                )
                raise err
            try:
                body = resp.json()
                rows = body.get("items", []) if isinstance(body, dict) else body or []
                out.extend(_reservation(r) for r in rows)
                cursor = body.get("nextCursor") if isinstance(body, dict) else None
            except (ValueError, KeyError, TypeError, AttributeError, InvalidOperation) as e:
                raise UpstreamError(
                    "dining", "Comedor respondió con un formato inesperado.", code="UPSTREAM_REJECTED"
                ) from e
            if not cursor:
                break
        else:
            # Calendario incompleto en silencio no: se marca "dining" como degradado.
            log.warning("dining_pages_truncated", extra={"maxPages": MAX_PAGES})
            raise UpstreamError(
                "dining", "Comedor devolvió más reservas de las que se pueden leer.", code="UPSTREAM_REJECTED"
            )
        # M4 ya filtra por from/to; se vuelve a filtrar acá (defensa barata, plan D3).
        return sorted((r for r in out if start <= to_local(r.slot_at).date() <= end), key=lambda r: r.slot_at)


class NoDining(CampusClient):
    """DINING_MODE=off: sin datos de Comedor (nunca datos de ejemplo en un entorno real)."""

    def __init__(self, rest: CampusClient):
        self._rest = rest

    def list_academic_events(self, user_id: str, start: date, end: date) -> list[AcademicEvent]:
        return self._rest.list_academic_events(user_id, start, end)

    def list_purchases(self, user_id: str) -> list[Purchase]:
        return self._rest.list_purchases(user_id)

    def list_dining_reservations(self, user_id: str, start: date, end: date) -> list[DiningReservation]:
        return []
