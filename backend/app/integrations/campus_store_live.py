"""Tienda del Campus (módulo 5), conexión real: historial de compras del docente.

Contrato (swagger https://modulo5daa2-production.up.railway.app/docs):
  GET {STORE_BASE_URL}/orders/me?status=&cursor=&limit=  -> {items: [OrderResponse], nextCursor}
`STORE_BASE_URL` trae el prefijo: por el gateway de CORE (§11) `<CORE>/api/v1/store` (CORE reenvía /api/v1/store/* al
/api/v1/* de la Tienda); directo a la Tienda `<M5>/api/v1`.
  OrderResponse: id, siteId, status (PENDING_PAYMENT | COMPLETED | COMPENSATING | FAILED), createdAt, total (string
  decimal), currency, items[{productId, productName, quantity, unitPrice, ...}].
Es un endpoint "propio" ("/me"): se llama con el access token del DOCENTE logueado (se reenvía tal cual), no con un token
de servicio. Las compras se pagan solo con la billetera de CORE (checkout = débito de wallet): no hay otro medio de pago.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from app.errors import UpstreamError

from .base import AcademicEvent, CampusClient, DiningReservation, Purchase, PurchaseItem
from .http import HttpClient
from .outbound_auth import ForwardUserToken

__all__ = ["ForwardUserToken", "StoreLive"]

PAGE_SIZE = 50
MAX_PAGES = 10


def _money(v: object) -> str:
    return f"{Decimal(str(v)):.2f}"


def _item(d: dict) -> PurchaseItem:
    qty = int(d.get("quantity") or 0)
    unit = Decimal(str(d.get("unitPrice") or "0"))
    return PurchaseItem(
        product_id=str(d.get("productId") or ""),
        product_name=str(d.get("productName") or ""),
        category=str(d.get("category") or ""),  # la Tienda no manda categoría en la orden
        quantity=qty,
        unit_price=_money(unit),
        subtotal=_money(unit * qty),
    )


def _purchase(o: dict) -> Purchase:
    return Purchase(
        purchase_id=str(o["id"]),
        created_at=datetime.fromisoformat(str(o["createdAt"]).replace("Z", "+00:00")),
        total=_money(o.get("total") or "0"),
        currency=str(o.get("currency") or "ARS"),
        status=str(o.get("status") or "COMPLETED"),
        site_id=o.get("siteId"),
        items=[_item(i) for i in o.get("items") or []],
    )


class StoreLive(CampusClient):
    """Compras reales (Tienda). Eventos y Comedor llegan por eventos de CORE y no tienen REST: se delegan en `rest`."""

    def __init__(self, http: HttpClient, rest: CampusClient, path: str = "/orders/me"):
        self.http = http
        self._rest = rest
        self.path = path

    def list_academic_events(self, user_id: str, start: date, end: date) -> list[AcademicEvent]:
        return self._rest.list_academic_events(user_id, start, end)

    def list_dining_reservations(self, user_id: str, start: date, end: date) -> list[DiningReservation]:
        return self._rest.list_dining_reservations(user_id, start, end)

    def list_purchases(self, user_id: str) -> list[Purchase]:
        out: list[Purchase] = []
        cursor: str | None = None
        for _ in range(MAX_PAGES):
            params: dict = {"status": "COMPLETED", "limit": PAGE_SIZE}
            if cursor:
                params["cursor"] = cursor
            resp = self.http.request("GET", self.path, params=params, template=self.path)
            if resp.status_code == 404:
                return out
            if resp.status_code >= 400:
                raise self.http.rejected(resp)
            try:
                body = resp.json() or {}
                out.extend(_purchase(o) for o in body.get("items") or [])
            except (ValueError, KeyError, TypeError) as e:
                raise UpstreamError(
                    "store", "La Tienda respondió con un formato inesperado.", code="UPSTREAM_REJECTED"
                ) from e
            cursor = body.get("nextCursor")
            if not cursor:
                break
        return sorted(out, key=lambda p: p.created_at, reverse=True)
