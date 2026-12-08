"""Comedor (I-23, ronda 3): reservas reales del docente por la ruta interna de M4 con el token de SERVICIO."""

import contextlib
import datetime as dt
import logging

import pytest
import requests_mock

from app.errors import UpstreamError
from app.integrations.campus_dining_live import DiningLive, NoDining
from app.integrations.campus_mock import CampusMock
from app.integrations.campus_store_live import StoreLive
from app.integrations.http import HttpClient
from app.integrations.outbound_auth import StaticBearer
from tests.conftest import make_app

BASE = "https://dining.test"
URL = f"{BASE}/internal/v1/reservations"
START, END = dt.date(2026, 10, 1), dt.date(2026, 10, 31)


LOGGER = "app.integrations.campus_dining_live"


@contextlib.contextmanager
def _captured(caplog):
    """La app reemplaza los handlers del root y el fileConfig de alembic deshabilita loggers existentes:
    se cuelga el handler de caplog directo del logger del adaptador."""
    logger = logging.getLogger(LOGGER)
    disabled, logger.disabled = logger.disabled, False
    logger.addHandler(caplog.handler)
    try:
        yield
    finally:
        logger.removeHandler(caplog.handler)
        logger.disabled = disabled


def _client() -> DiningLive:
    return DiningLive(HttpClient("dining", BASE, StaticBearer("svc"), max_retries=0), rest=CampusMock())


def test_reservations_are_mapped_filtered_legacy_shape(app):
    rows = [
        {
            "id": "r1",
            "siteId": "s1",
            "siteName": "Sede Monserrat",
            "slotAt": "2026-10-15T15:00:00.000Z",
            "amount": "1500.00",
            "currency": "ARS",
            "status": "RESERVED",
        },
        {
            "reservationId": "r2",
            "site": {"id": "s2", "name": "Sede Belgrano"},
            "slotAt": "2026-10-02T15:00:00Z",
            "amount": 1500,
            "status": "CANCELLED",
        },
        {
            "id": "r3",
            "siteId": "s1",
            "slotAt": "2026-12-01T15:00:00Z",
            "status": "ATTENDED",
        },  # fuera de rango
    ]
    with requests_mock.Mocker() as m, app.test_request_context(headers={"Authorization": "Bearer docente"}):
        m.get(URL, json={"items": rows})
        got = _client().list_dining_reservations("u1", START, END)
    assert [(r.reservation_id, r.site_name, r.status, r.amount) for r in got] == [
        ("r2", "Sede Belgrano", "CANCELLED", "1500.00"),
        ("r1", "Sede Monserrat", "CONFIRMED", "1500.00"),  # RESERVED de M4 = CONFIRMED
    ]


def test_unexpected_shape_or_rejection_degrades(app):
    with requests_mock.Mocker() as m, app.test_request_context():
        m.get(URL, json=[{"id": "x"}])  # sin slotAt
        with pytest.raises(UpstreamError):
            _client().list_dining_reservations("u1", START, END)
        m.get(URL, status_code=403)
        with pytest.raises(UpstreamError):
            _client().list_dining_reservations("u1", START, END)
        m.get(URL, status_code=404)
        assert _client().list_dining_reservations("u1", START, END) == []


def test_dining_modes_are_wired_by_config(database_url):
    live = make_app(
        database_url,
        DINING_MODE="live",
        DINING_BASE_URL=BASE,
        STORE_MODE="live",
        STORE_BASE_URL="https://store.test",
    )
    integ = live.extensions["integrations"]
    assert isinstance(integ.campus, StoreLive) and isinstance(integ.campus._rest, DiningLive)
    assert integ.modes["campus"] == "store:live,dining:live"
    off = make_app(database_url, DINING_MODE="off").extensions["integrations"].campus
    assert isinstance(off, NoDining) and off.list_dining_reservations("u1", START, END) == []
    assert (
        "DINING_BASE_URL"
        in make_app(database_url, DINING_MODE="live").extensions["settings"].unconfigured_integrations()
    )


def test_new_reservation_shape_slot_and_cost(app):
    """AC-13/AC-14: forma nueva de M4 (`slot.startAt`, `cost.amount`, `cost.currency`); la vieja sigue andando."""
    row = {
        "id": "r9",
        "siteId": "s1",
        "slot": {"startAt": "2026-12-03T12:30:00Z"},
        "cost": {"amount": 1500, "currency": "ARS"},
        "status": "RESERVED",
    }
    with requests_mock.Mocker() as m, app.test_request_context(headers={"Authorization": "Bearer docente"}):
        m.get(URL, json=[row])
        (got,) = _client().list_dining_reservations("u1", dt.date(2026, 12, 1), dt.date(2026, 12, 31))
    assert got.slot_at == dt.datetime(2026, 12, 3, 12, 30, tzinfo=dt.UTC)
    assert (got.amount, got.currency, got.status) == ("1500.00", "ARS", "CONFIRMED")


def test_cost_amount_zero_wins_over_flat_amount(app):
    """T12: `cost.amount == 0` es un valor real (comida gratis), no "faltante": no cae al `amount` plano."""
    row = {
        "id": "r10",
        "siteId": "s1",
        "slot": {"startAt": "2026-12-03T12:30:00Z"},
        "cost": {"amount": 0, "currency": "ARS"},
        "amount": 999,
        "status": "RESERVED",
    }
    with requests_mock.Mocker() as m, app.test_request_context(headers={"Authorization": "Bearer docente"}):
        m.get(URL, json=[row])
        (got,) = _client().list_dining_reservations("u1", dt.date(2026, 12, 1), dt.date(2026, 12, 31))
    assert (got.amount, got.currency) == ("0.00", "ARS")


def _one(app, row):
    with requests_mock.Mocker() as m, app.test_request_context(headers={"Authorization": "Bearer docente"}):
        m.get(URL, json=[row])
        (got,) = _client().list_dining_reservations("u1", dt.date(2026, 12, 1), dt.date(2026, 12, 31))
    return got


def test_missing_currency_defaults_to_ars(app, caplog):
    """T12: sin `cost.currency` ni `currency` plano se asume ARS (default explícito, TODO(Comedor)) y se loguea."""
    row = {"id": "r11", "siteId": "s1", "slot": {"startAt": "2026-12-03T12:30:00Z"}, "cost": {"amount": 1500}}
    with _captured(caplog):
        got = _one(app, row)
    assert (got.amount, got.currency) == ("1500.00", "ARS")
    warn = [r for r in caplog.records if r.message == "dining_currency_missing"]
    assert warn and warn[0].reservationId == "r11"


def test_empty_strings_count_as_missing(app, caplog):
    """`slot.startAt` y `cost.currency` vacíos caen a los campos planos / al default con warning."""
    row = {
        "id": "r12",
        "siteId": "s1",
        "slot": {"startAt": ""},
        "slotAt": "2026-12-04T12:30:00Z",
        "cost": {"amount": 800, "currency": ""},
        "currency": "USD",
    }
    got = _one(app, row)
    assert got.slot_at == dt.datetime(2026, 12, 4, 12, 30, tzinfo=dt.UTC)
    assert (got.amount, got.currency) == ("800.00", "USD")
    row = {
        "id": "r13",
        "siteId": "s1",
        "slot": {"startAt": "2026-12-04T12:30:00Z"},
        "cost": {"amount": 800, "currency": ""},
    }
    with _captured(caplog):
        got = _one(app, row)
    assert got.currency == "ARS"
    assert any(r.message == "dining_currency_missing" for r in caplog.records)


@pytest.mark.parametrize(
    "amount", ["abc", "NaN", "Infinity", "-Infinity", "-5", -5, "1E+999999999", "1000000000000.01"]
)
def test_malformed_amount_is_upstream_error(app, amount):
    """Monto no numérico, no finito (NaN/Infinity), negativo o desmesurado (> 1e12) de M4 es formato inesperado (502), no un 500 nuestro."""
    row = {
        "id": "r14",
        "siteId": "s1",
        "slot": {"startAt": "2026-12-03T12:30:00Z"},
        "cost": {"amount": amount},
    }
    with pytest.raises(UpstreamError) as e:
        _one(app, row)
    assert e.value.status == 502 and e.value.code == "UPSTREAM_REJECTED"


def test_whitespace_only_strings_count_as_missing(app, caplog):
    """Strings con solo espacios valen como faltantes: caen al campo plano; sin monto no hay warning."""
    row = {
        "id": "r16",
        "siteId": "s1",
        "slot": {"startAt": " "},
        "slotAt": "2026-12-05T12:30:00Z",
        "cost": {"amount": "  ", "currency": "  "},
        "amount": "  ",
    }
    with _captured(caplog):
        got = _one(app, row)
    assert got.slot_at == dt.datetime(2026, 12, 5, 12, 30, tzinfo=dt.UTC)
    assert (got.amount, got.currency) == (None, None)  # sin monto no se mira la moneda (AC-3)
    assert not caplog.records


def test_empty_cost_amount_falls_back_to_flat_amount(app):
    row = {
        "id": "r17",
        "siteId": "s1",
        "slot": {"startAt": "2026-12-03T12:30:00Z"},
        "cost": {"amount": "", "currency": "ARS"},
        "amount": 700,
    }
    assert _one(app, row).amount == "700.00"


def test_missing_amount_is_none_without_warning(app, caplog):
    """AC-3: sin monto (la ruta interna no lo trae) no hay monto ni moneda, y no se loguea un warning."""
    row = {"id": "r15", "siteId": "s1", "startAt": "2026-12-03T12:30:00Z", "currency": "ARS"}
    with _captured(caplog):
        got = _one(app, row)
    assert (got.amount, got.currency) == (None, None)
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


@pytest.mark.parametrize("amount", ["-0", "-0.00", -0.0, "0"])
def test_negative_zero_amount_is_normalized(app, amount):
    """Un cero con signo ("-0", -0.0) es cero: se muestra "0.00", nunca "-0.00"."""
    row = {
        "id": "r18",
        "siteId": "s1",
        "slot": {"startAt": "2026-12-03T12:30:00Z"},
        "cost": {"amount": amount},
    }
    assert _one(app, row).amount == "0.00"


def test_mixed_naive_and_aware_slots_are_sorted_as_utc(app):
    """Un `startAt` sin zona horaria se toma como UTC (M4 manda UTC): se puede ordenar junto a los que traen `Z`."""
    rows = [
        {"id": "r20", "siteId": "s1", "slot": {"startAt": "2026-12-04T12:30:00"}, "cost": {"amount": 1}},
        {"id": "r19", "siteId": "s1", "slot": {"startAt": "2026-12-03T12:30:00Z"}, "cost": {"amount": 1}},
    ]
    with requests_mock.Mocker() as m, app.test_request_context(headers={"Authorization": "Bearer docente"}):
        m.get(URL, json=rows)
        got = _client().list_dining_reservations("u1", dt.date(2026, 12, 1), dt.date(2026, 12, 31))
    assert [r.reservation_id for r in got] == ["r19", "r20"]
    assert all(r.slot_at.tzinfo is not None for r in got)
    assert got[1].slot_at == dt.datetime(2026, 12, 4, 12, 30, tzinfo=dt.UTC)


# ---------------------------------------------------------------- ronda 3: ruta interna de M4
DOCENTE = "5f0a8e21-4c7b-4d19-9a3e-61b2c8d7f034"
CORE = "https://core.test"
ENTRY = {
    "id": "9d7a0c1e-0000-4000-8000-000000000001",
    "type": "DINING_RESERVATION",
    "title": "Comedor - Sede Monserrat",
    "siteId": "s-monserrat",
    "startAt": "2026-12-05T15:00:00.000Z",
    "endAt": "2026-12-05T15:45:00.000Z",
    "status": "RESERVED",
}
DEC = (dt.date(2026, 12, 1), dt.date(2026, 12, 31))


def test_internal_route_with_service_token_never_the_teachers(app):
    """AC-1: GET /internal/v1/reservations?userId&from&to con el token de servicio de CORE."""
    from app.integrations.outbound_auth import ServiceTokenAuth
    from app.integrations.token_provider import TokenProvider

    client = DiningLive(
        HttpClient(
            "dining", BASE, ServiceTokenAuth(TokenProvider(CORE, "teacher-service", "s")), max_retries=0
        ),
        rest=CampusMock(),
    )
    with requests_mock.Mocker() as m, app.test_request_context(headers={"Authorization": "Bearer docente"}):
        m.post(f"{CORE}/internal/v1/service-auth/token", json={"accessToken": "svc", "expiresIn": 900})
        route = m.get(URL, json={"items": [ENTRY], "nextCursor": None})
        client.list_dining_reservations(DOCENTE, *DEC)
    assert route.call_count == 1
    # un día de margen a cada lado: M4 filtra en UTC y el calendario es local
    assert route.last_request.qs == {"userid": [DOCENTE], "from": ["2026-11-30"], "to": ["2027-01-01"]}
    assert route.last_request.headers["Authorization"] == "Bearer svc"


def test_wired_with_service_token(database_url):
    from app.integrations.outbound_auth import ServiceTokenAuth

    live = make_app(database_url, DINING_MODE="live", DINING_BASE_URL=BASE)
    assert isinstance(live.extensions["integrations"].campus.http.auth, ServiceTokenAuth)


def test_calendar_entry_shape(app, caplog):
    """AC-2: turno 15:00-15:45 UTC, título de M4, RESERVED → CONFIRMED; ATTENDED se mantiene."""
    attended = {
        **ENTRY,
        "id": "r-att",
        "status": "ATTENDED",
        "startAt": "2026-12-06T15:00:00Z",
        "endAt": None,
    }
    with requests_mock.Mocker() as m, app.test_request_context(), _captured(caplog):
        m.get(URL, json={"items": [ENTRY, attended], "nextCursor": None})
        got, att = _client().list_dining_reservations(DOCENTE, *DEC)
    assert got.slot_at == dt.datetime(2026, 12, 5, 15, 0, tzinfo=dt.UTC)
    assert got.end_at == dt.datetime(2026, 12, 5, 15, 45, tzinfo=dt.UTC)
    assert (got.title, got.status, got.amount, got.currency) == (
        "Comedor - Sede Monserrat",
        "CONFIRMED",
        None,
        None,
    )
    assert (att.status, att.end_at) == ("ATTENDED", None)
    assert not caplog.records  # AC-3: sin monto no hay warning


def test_follows_next_cursor_up_to_10_pages(app, caplog):
    """AC-4: con nextCursor se pide la página siguiente con cursor=<nextCursor>, máximo 10 páginas."""
    pages = [
        {"json": {"items": [{**ENTRY, "id": "a"}], "nextCursor": "c2"}},
        {"json": {"items": [{**ENTRY, "id": "b"}], "nextCursor": None}},
    ]
    with requests_mock.Mocker() as m, app.test_request_context():
        route = m.get(URL, pages)
        got = _client().list_dining_reservations(DOCENTE, *DEC)
        assert [r.reservation_id for r in got] == ["a", "b"]
        assert "cursor" not in route.request_history[0].qs
        assert route.request_history[1].qs["cursor"] == ["c2"]
        route = m.get(URL, json={"items": [ENTRY], "nextCursor": "siempre"})
        with _captured(caplog), pytest.raises(UpstreamError):  # truncado → "dining" degradado
            _client().list_dining_reservations(DOCENTE, *DEC)
        assert route.call_count == 10
        assert any(r.message == "dining_pages_truncated" for r in caplog.records)


@pytest.mark.parametrize("status", [401, 403])
def test_rejection_is_upstream_rejected_and_logs_g4_code(app, caplog, status):
    """AC-5: 401/403 de Comedor → UPSTREAM_REJECTED (como hoy) y se loguea el `code` de G4."""
    with requests_mock.Mocker() as m, app.test_request_context(), _captured(caplog):
        m.get(URL, status_code=status, json={"code": "AUTH_FORBIDDEN", "detail": "x"})
        with pytest.raises(UpstreamError) as e:
            _client().list_dining_reservations(DOCENTE, *DEC)
    assert (e.value.code, e.value.upstream_status) == ("UPSTREAM_REJECTED", status)
    rec = [r for r in caplog.records if r.message == "dining_rejected"]
    assert rec and rec[0].upstreamCode == "AUTH_FORBIDDEN" and rec[0].upstreamStatus == status


def test_calendar_uses_end_title_and_omits_missing_amount(client, integ, monkeypatch):
    """AC-2/AC-3 en GET /calendar: 15:00-15:45 UTC, título de M4, CONFIRMED, sin monto ni moneda."""
    from app.integrations.base import DiningReservation
    from tests.helpers import as_teacher

    r = DiningReservation(
        reservation_id="9d7a",
        site_id="s1",
        site_name=None,
        slot_at=dt.datetime(2026, 12, 5, 15, 0, tzinfo=dt.UTC),
        amount=None,
        currency=None,
        status="CONFIRMED",
        end_at=dt.datetime(2026, 12, 5, 15, 45, tzinfo=dt.UTC),
        title="Comedor - Sede Monserrat",
    )
    monkeypatch.setattr(integ.campus, "list_dining_reservations", lambda *a, **k: [r])
    body = client.get("/api/v1/calendar?from=2026-12-01&to=2026-12-31", headers=as_teacher()).get_json()
    (item,) = [i for i in body["items"] if i["kind"] == "DINING_RESERVATION"]
    assert item["title"] == "Comedor - Sede Monserrat" and item["location"] is None
    assert dt.datetime.fromisoformat(item["start"]) == r.slot_at
    assert dt.datetime.fromisoformat(item["end"]) == r.end_at
    assert item["reference"] == {"reservationId": "9d7a", "status": "CONFIRMED"}


def test_local_evening_reservation_stays_in_its_local_month(app):
    """Una reserva el 30/11 a las 22:00 de Buenos Aires (01/12 01:00 UTC) no aparece en diciembre."""
    with requests_mock.Mocker() as m, app.test_request_context():
        m.get(
            URL,
            json={"items": [{**ENTRY, "startAt": "2026-12-01T01:00:00Z", "endAt": None}], "nextCursor": None},
        )
        assert _client().list_dining_reservations(DOCENTE, *DEC) == []
