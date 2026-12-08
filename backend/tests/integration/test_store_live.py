"""Tienda del Campus (conexión real): historial de compras con el token del docente."""

import pytest
import requests_mock

from app.errors import UpstreamError
from app.integrations.base import CampusClient
from app.integrations.campus_mock import CampusMock
from app.integrations.campus_store_live import ForwardUserToken, StoreLive
from app.integrations.http import HttpClient
from tests.conftest import make_app

# AC-17: STORE_BASE_URL por el gateway de CORE (§11): <CORE>/api/v1/store → /api/v1/* de la Tienda
BASE = "https://core.test/api/v1/store"
ORDER = {
    "id": "0b3c5b3e-2f61-4a8e-9c2d-6f1f0a7b1111",
    "siteId": "3e9b0a12-55cc-4d77-9a01-6b2f8c4e1d90",
    "status": "COMPLETED",
    "createdAt": "2026-11-20T15:30:00.000Z",
    "completedAt": "2026-11-20T15:30:02.000Z",
    "total": "17000.00",
    "currency": "ARS",
    "balanceAfter": "8000.00",
    "failureCode": None,
    "items": [
        {
            "productId": "p-1",
            "productName": "Mochila UADE",
            "quantity": 2,
            "unitPrice": "8500.00",
            "image": "x",
        }
    ],
}


def _client(app) -> StoreLive:
    return StoreLive(HttpClient("store", BASE, ForwardUserToken(), max_retries=0), rest=CampusMock())


def test_orders_are_mapped_and_follow_the_users_token(app):
    c = _client(app)
    with requests_mock.Mocker() as m, app.test_request_context(headers={"Authorization": "Bearer user-jwt"}):
        m.get(
            f"{BASE}/orders/me",
            [{"json": {"items": [ORDER], "nextCursor": "c2"}}, {"json": {"items": [], "nextCursor": None}}],
        )
        purchases = c.list_purchases("ignored")
    assert (
        m.request_history[0].headers["Authorization"] == "Bearer user-jwt"
    )  # token del docente, no de servicio
    assert m.request_history[0].url.startswith("https://core.test/api/v1/store/orders/me?")
    assert m.request_history[0].qs == {"status": ["completed"], "limit": ["50"]}
    assert m.request_history[1].qs["cursor"] == ["c2"]
    p = purchases[0]
    assert p.purchase_id == ORDER["id"] and p.total == "17000.00" and p.currency == "ARS"
    assert (p.items[0].product_name, p.items[0].quantity, p.items[0].unit_price, p.items[0].subtotal) == (
        "Mochila UADE",
        2,
        "8500.00",
        "17000.00",
    )


def test_store_errors_become_upstream_errors(app):
    c = _client(app)
    with requests_mock.Mocker() as m, app.test_request_context(headers={"Authorization": "Bearer x"}):
        m.get(f"{BASE}/orders/me", status_code=403, json={})
        with pytest.raises(UpstreamError) as e:
            c.list_purchases("u")
        assert e.value.code == "UPSTREAM_REJECTED"
        m.get(f"{BASE}/orders/me", status_code=503)
        with pytest.raises(UpstreamError):
            c.list_purchases("u")
        m.get(f"{BASE}/orders/me", json={"items": [{"nope": 1}]})
        with pytest.raises(UpstreamError):
            c.list_purchases("u")
        m.get(f"{BASE}/orders/me", status_code=404)
        assert c.list_purchases("u") == []


def test_events_and_dining_stay_simulated(app):
    c = _client(app)
    assert isinstance(c, CampusClient)
    import datetime as dt

    assert c.list_academic_events("u", dt.date(2026, 1, 1), dt.date(2026, 12, 31)) is not None


def test_store_live_is_wired_by_config(database_url):
    live = make_app(database_url, STORE_MODE="live", STORE_BASE_URL=BASE)
    integ = live.extensions["integrations"]
    assert isinstance(integ.campus, StoreLive) and integ.modes["campus"] == "store:live"
    # sin STORE_BASE_URL el servicio arranca igual; solo "Mis compras" responde 503
    no_url = make_app(database_url, STORE_MODE="live")
    with no_url.app_context(), pytest.raises(UpstreamError) as e:
        no_url.extensions["integrations"].campus.list_purchases("u1")
    assert e.value.status == 503 and e.value.code == "UPSTREAM_NOT_CONFIGURED"


def test_service_boots_and_answers_with_neighbors_not_configured(database_url):
    """Sin variables de los otros módulos: /health ok, /health/ready lo informa y los endpoints que dependen de
    un vecino devuelven problem+json 503 (no 500 ni caída del proceso)."""
    from tests.helpers import as_teacher

    app = make_app(database_url, INTEGRATIONS_MODE="live", STORE_MODE="live")
    c = app.test_client()
    assert c.get("/api/v1/health").status_code == 200
    ready = c.get("/api/v1/health/ready").get_json()
    assert ready["integrations"]["missing:ACADEMIC_BASE_URL"] == "sin configurar"
    r = c.get("/api/v1/courses", headers=as_teacher())
    assert r.status_code == 503 and r.mimetype == "application/problem+json"
    assert r.get_json()["code"] == "UPSTREAM_NOT_CONFIGURED"


def test_directory_path_prefix_supports_backoffice_direct_and_gateway(database_url):
    base = {"STUDENT_DIRECTORY_MODE": "live", "STUDENT_DIRECTORY_BASE_URL": "https://bo.test"}
    direct = make_app(database_url, **base).extensions["integrations"].directory
    assert direct.path_prefix == "/internal/v1"  # la única ruta de Backoffice que acepta tokens de servicio
    gw = make_app(database_url, STUDENT_DIRECTORY_PATH_PREFIX="", **base).extensions["integrations"].directory
    assert gw.path_prefix == ""
    with requests_mock.Mocker() as m:
        m.get(
            "https://bo.test/users/u1",
            json={"userId": "u1", "firstName": "Ana", "lastName": "Gómez", "fileNumber": "D-1"},
        )
        assert gw.get_profiles(["u1"])["u1"].full_name == "Ana Gómez"
