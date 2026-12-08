"""Outbound contract tests: live adapters against recorded-style GA / CORE payloads (requests-mock)."""

import logging
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import pytest
import requests
import requests_mock

from app.errors import (
    AcademicAccessDenied,
    CourseNotFound,
    PublishError,
    StudentDirectoryUnavailable,
    UpstreamError,
)
from app.integrations.academic_live import AcademicLive
from app.integrations.core_events_live import CoreEventsLive
from app.integrations.http import HttpClient
from app.integrations.outbound_auth import ServiceTokenAuth, StaticBearer
from app.integrations.student_directory_live import StudentDirectoryLive
from app.integrations.token_provider import TokenProvider

GA = "https://gw.test/api/v1/academic"
CORE = "https://core.test"

PERIODO = {
    "id": 8,
    "anio": 2026,
    "numero": 2,
    "fechaInicio": "2026-08-01",
    "fechaFin": "2026-11-30",
    "inscripcionDesde": "2026-07-01",
    "inscripcionHasta": "2026-07-31",
}
CURSO_42 = {
    "curso": {
        "id": 42,
        "codigo": "DDA2-A",
        "estado": "EN_CURSO",
        "modalidad": "PRESENCIAL",
        "sedeId": 2,
        "cupoMaximo": 45,
        "fechaInicio": "2026-08-10",
        "fechaFin": "2026-11-30",
        "asignatura": {"id": 15, "codigo": "DDA2", "nombre": "Desarrollo de Aplicaciones II"},
        "periodo": PERIODO,
    },
    "docentes": [{"id": 3, "docenteId": "5f0a8e21-4c7b-4d19-9a3e-61b2c8d7f034", "rol": "TITULAR"}],
    "inscripciones": [
        {
            "id": 71,
            "alumnoId": "ba310c57-a684-4dbf-a4a4-905fcfbefa08",
            "fechaInscripcion": "2026-07-15",
            "estado": "CURSANDO",
        },
        {
            "id": 74,
            "alumnoId": "00000000-0000-4000-8000-000000000999",
            "fechaInscripcion": "2026-07-15",
            "estado": "BAJA",
            "notaFinal": 7,
        },
    ],
    "horarios": [
        {"id": 9, "aulaId": 4, "diaSemana": "MONDAY", "horaInicio": "18:00:00", "horaFin": "20:00:00"}
    ],
}


def ga(auth=None, **kw):
    return AcademicLive(HttpClient("academic", GA, auth or StaticBearer("tok"), max_retries=0), **kw)


def test_get_course_normalises_spanish_payload_and_caches():
    with requests_mock.Mocker() as m:
        m.get(f"{GA}/planificacion/cursos/42", json=CURSO_42)
        a = ga()
        d = a.get_course(42)
        assert (d.course.code, d.subject.name, d.period.label) == (
            "DDA2-A",
            "Desarrollo de Aplicaciones II",
            "2° Cuatrimestre 2026",
        )
        assert (
            d.teachers[0].teacher_id == "5f0a8e21-4c7b-4d19-9a3e-61b2c8d7f034"
            and d.schedule[0].weekday == "MONDAY"
        )
        assert [e.status for e in d.enrollments] == ["CURSANDO", "BAJA"] and d.course.active_enrolled == 1
        a.get_course(42)
        assert m.call_count == 1  # TTL cache
        a.get_course(42, fresh=True)
        assert m.call_count == 2
        assert m.request_history[0].headers["Authorization"] == "Bearer tok"


def test_course_not_found_and_server_errors():
    with requests_mock.Mocker() as m:
        m.get(f"{GA}/planificacion/cursos/1", status_code=404)
        m.get(f"{GA}/planificacion/cursos/2", status_code=503)
        m.get(f"{GA}/planificacion/cursos/3", status_code=400)
        m.get(f"{GA}/planificacion/cursos/4", exc=requests.exceptions.ConnectTimeout)
        a = ga()
        with pytest.raises(CourseNotFound):
            a.get_course(1)
        with pytest.raises(UpstreamError) as e:
            a.get_course(2)
        assert e.value.status == 502 and e.value.code == "UPSTREAM_ERROR"
        with pytest.raises(UpstreamError) as e:
            a.get_course(3)
        assert e.value.code == "UPSTREAM_REJECTED"
        with pytest.raises(UpstreamError) as e:
            a.get_course(4)
        assert e.value.status == 504 and e.value.code == "UPSTREAM_TIMEOUT"


def test_periods_turns_prereqs():
    with requests_mock.Mocker() as m:
        m.get(f"{GA}/planificacion/periodos", json=[PERIODO])
        m.get(
            f"{GA}/planificacion/turnos-examen",
            json=[
                {
                    "id": 7,
                    "nombre": "Turno final",
                    "fechaInicio": "2026-12-01",
                    "fechaFin": "2026-12-15",
                    "inscripcionDesde": "2026-11-10",
                    "inscripcionHasta": "2026-11-25",
                }
            ],
        )
        m.get(
            f"{GA}/academica/asignaturas/15/correlatividades",
            json=[{"id": 5, "asignaturaRequeridaId": 12, "tipo": "APROBADA"}],
        )
        a = ga()
        assert a.list_periods()[0].id == 8
        assert a.list_exam_turns()[0].name == "Turno final"
        p = a.list_prerequisites(15)[0]
        assert (p.subject_id, p.prerequisite_id, p.kind) == (15, 12, "APROBADA")


def test_m9_grouped_prerequisites_and_flat_schedule():
    """Forma real de M9: correlatividades agrupadas (I-18) y horario plano en `curso` (I-20)."""
    flat = {
        **CURSO_42,
        "curso": {
            **CURSO_42["curso"],
            "diaSemana": "LUNES",
            "horaInicio": "18:00",
            "horaFin": "21:00",
            "aulaId": 7,
        },
    }
    del flat["horarios"]
    with requests_mock.Mocker() as m:
        m.get(
            f"{GA}/academica/asignaturas/15/correlatividades",
            json={
                "asignaturaId": 15,
                "condiciones": [
                    {"tipo": "APROBADA", "materiasCorrelativas": [{"asignaturaId": 12, "nombre": "DDA I"}]},
                    {"tipo": "REGULAR", "materiasCorrelativas": [{"asignaturaId": 13}, {"asignaturaId": 14}]},
                ],
            },
        )
        m.get(f"{GA}/academica/asignaturas/16/correlatividades", json={"asignaturaId": 16, "condiciones": []})
        m.get(f"{GA}/planificacion/cursos/42", json=flat)
        a = ga()
        got = [(p.subject_id, p.prerequisite_id, p.kind) for p in a.list_prerequisites(15)]
        assert got == [(15, 12, "APROBADA"), (15, 13, "REGULAR"), (15, 14, "REGULAR")]
        assert a.list_prerequisites(16) == []
        s = a.get_course(42).schedule
        assert len(s) == 1 and (s[0].weekday, s[0].room_id) == ("LUNES", 7)
        assert (s[0].start.hour, s[0].end.hour) == (18, 21)


def test_list_courses_for_teacher_fanout_filters_by_docente():
    other = {
        **CURSO_42,
        "curso": {**CURSO_42["curso"], "id": 43},
        "docentes": [{"id": 4, "docenteId": "7c2f1a90-3d55-4e21-9b8c-0a1f4d6e2b34"}],
    }
    with requests_mock.Mocker() as m:
        m.get(f"{GA}/planificacion/docentes/5f0a8e21-4c7b-4d19-9a3e-61b2c8d7f034/cursos", status_code=404)
        m.get(
            f"{GA}/planificacion/cursos",
            json=[
                {"id": 42, "asignaturaId": 15, "periodoId": 8},
                {"id": 43, "asignaturaId": 15, "periodoId": 8},
            ],
        )
        m.get(f"{GA}/planificacion/cursos/42", json=CURSO_42)
        m.get(f"{GA}/planificacion/cursos/43", json=other)
        mine = ga().list_courses_for_teacher({"5f0a8e21-4c7b-4d19-9a3e-61b2c8d7f034"}, period_id=8)
        assert [d.course.id for d in mine] == [42]
        assert m.request_history[1].qs == {"periodoid": ["8"]}


DOCENTE = "5f0a8e21-4c7b-4d19-9a3e-61b2c8d7f034"


@contextmanager
def _captured(caplog, name="app.integrations.academic_live"):
    """La app reemplaza los handlers del root y el fileConfig de alembic deshabilita loggers existentes:
    se cuelga el handler de caplog directo del logger del adaptador."""
    logger = logging.getLogger(name)
    disabled, logger.disabled = logger.disabled, False
    logger.addHandler(caplog.handler)
    try:
        yield
    finally:
        logger.removeHandler(caplog.handler)
        logger.disabled = disabled


def test_teacher_courses_single_call_with_service_token():
    """AC-1/AC-2: "mis cursos" = 1 GET a /docentes/{D}/cursos + detalle de cada curso; nunca el listado global."""
    with requests_mock.Mocker() as m:
        m.post(f"{CORE}/internal/v1/service-auth/token", json={"accessToken": "svc", "expiresIn": 900})
        mine_route = m.get(
            f"{GA}/planificacion/docentes/{DOCENTE}/cursos", json=[{"id": 42, "codigo": "DDA2-A"}]
        )
        listing = m.get(f"{GA}/planificacion/cursos", json=[])
        m.get(f"{GA}/planificacion/cursos/42", json=CURSO_42)
        a = ga(ServiceTokenAuth(TokenProvider(CORE, "teacher-service", "secret")))
        got = a.list_courses_for_teacher({DOCENTE}, period_id=8)
        assert [d.course.id for d in got] == [42]
        assert mine_route.call_count == 1 and listing.call_count == 0
        assert mine_route.last_request.qs == {"periodoid": ["8"]}
        for r in [r for r in m.request_history if r.url.startswith(GA)]:
            assert r.headers["Authorization"] == "Bearer svc"
            assert r.headers["X-Service-Name"] == "teacher" and r.headers["X-Correlation-Id"]


def test_teacher_courses_real_g9_shape():
    """Forma real de G9 (Trello I-14, 03/12): lista de {docenteId, rol, curso: {id, ...}}; el id va en curso.id."""
    g9_rows = [
        {
            "docenteId": DOCENTE,
            "rol": "TITULAR",
            "curso": {
                "id": 42,
                "codigo": "DDA2-001",
                "asignatura": {"id": 15, "codigo": "DDA-002", "nombre": "Desarrollo de Aplicaciones II"},
                "periodo": {"id": 8, "anio": 2026, "numero": 2},
                "sedeId": 2,
                "aulaId": None,
                "aulaNombre": None,
            },
        }
    ]
    with requests_mock.Mocker() as m:
        m.get(f"{GA}/planificacion/docentes/{DOCENTE}/cursos", json=g9_rows)
        m.get(f"{GA}/planificacion/cursos/42", json=CURSO_42)
        got = ga().list_courses_for_teacher({DOCENTE}, period_id=8)
        assert [d.course.id for d in got] == [42]


def test_teacher_courses_tolerant_parser_and_local_filter(caplog):
    """D4/D14: acepta {items} y cursoId; sin período no manda periodoId; filtra por docenteId == sub."""
    other = {**CURSO_42, "curso": {**CURSO_42["curso"], "id": 43}, "docentes": []}
    with requests_mock.Mocker() as m:
        route = m.get(
            f"{GA}/planificacion/docentes/{DOCENTE}/cursos", json={"items": [{"cursoId": 42}, {"id": 43}]}
        )
        m.get(f"{GA}/planificacion/cursos/42", json=CURSO_42)
        m.get(f"{GA}/planificacion/cursos/43", json=other)
        with _captured(caplog):
            got = ga().list_courses_for_teacher({DOCENTE})
        assert [d.course.id for d in got] == [42]
        assert route.last_request.qs == {}
        assert any(r.message == "ga_teacher_course_mismatch" for r in caplog.records)
        m.get(f"{GA}/planificacion/docentes/{DOCENTE}/cursos", json={"raro": True})
        with pytest.raises(UpstreamError) as e:
            ga().list_courses_for_teacher({DOCENTE})
        assert e.value.status == 502
        m.get(f"{GA}/planificacion/docentes/{DOCENTE}/cursos", text="<html>")  # 200 que no es JSON
        with pytest.raises(UpstreamError) as e:
            ga().list_courses_for_teacher({DOCENTE})
        assert e.value.status == 502 and e.value.code == "UPSTREAM_REJECTED"


def test_teacher_courses_route_404_falls_back(caplog):
    """AC-2b: si G9 todavía no publicó /docentes/{D}/cursos, warning + fan-out de antes."""
    with requests_mock.Mocker() as m:
        m.get(f"{GA}/planificacion/docentes/{DOCENTE}/cursos", status_code=404)
        listing = m.get(f"{GA}/planificacion/cursos", json=[{"id": 42}])
        m.get(f"{GA}/planificacion/cursos/42", json=CURSO_42)
        with _captured(caplog):
            got = ga().list_courses_for_teacher({DOCENTE}, period_id=8)
        assert [d.course.id for d in got] == [42] and listing.call_count == 1
        assert any(r.message == "ga_teacher_courses_route_missing" for r in caplog.records)


@pytest.mark.parametrize("status", [403, 404])
def test_teacher_courses_skips_403_and_404_details(status):
    """AC-3: un curso cuyo detalle da 403 o 404 se saltea; no corta el listado."""
    with requests_mock.Mocker() as m:
        m.get(f"{GA}/planificacion/docentes/{DOCENTE}/cursos", json=[{"id": 42}, {"id": 43}])
        m.get(f"{GA}/planificacion/cursos/42", json=CURSO_42)
        m.get(f"{GA}/planificacion/cursos/43", status_code=status)
        assert [d.course.id for d in ga().list_courses_for_teacher({DOCENTE})] == [42]


def test_teacher_courses_all_details_403_is_access_denied():
    """T5: si GA da 403 en el detalle de TODOS los cursos listados es nuestro token, no un curso suelto."""
    with requests_mock.Mocker() as m:
        m.get(f"{GA}/planificacion/docentes/{DOCENTE}/cursos", json=[{"id": 42}, {"id": 43}])
        m.get(f"{GA}/planificacion/cursos/42", status_code=403)
        m.get(f"{GA}/planificacion/cursos/43", status_code=403)
        with pytest.raises(AcademicAccessDenied):
            ga().list_courses_for_teacher({DOCENTE})
        # plan B (fan-out) aplica la misma regla
        m.get(f"{GA}/planificacion/docentes/{DOCENTE}/cursos", status_code=404)
        m.get(f"{GA}/planificacion/cursos", json=[{"id": 42}, {"id": 43}])
        with pytest.raises(AcademicAccessDenied):
            ga().list_courses_for_teacher({DOCENTE}, period_id=8)
        # 404 en todos los detalles no es un problema de acceso: lista vacía
        m.get(f"{GA}/planificacion/docentes/{DOCENTE}/cursos", json=[{"id": 42}, {"id": 43}])
        m.get(f"{GA}/planificacion/cursos/42", status_code=404)
        m.get(f"{GA}/planificacion/cursos/43", status_code=404)
        assert ga().list_courses_for_teacher({DOCENTE}) == []


def test_teacher_courses_cached_per_docente_period(caplog):
    """D3: docente→cursos se cachea por (docenteId, periodId); cuida el cupo del gateway."""
    with requests_mock.Mocker() as m:
        route = m.get(f"{GA}/planificacion/docentes/{DOCENTE}/cursos", json=[{"id": 42}])
        detail = m.get(f"{GA}/planificacion/cursos/42", json=CURSO_42)
        a = ga()
        a.list_courses_for_teacher({DOCENTE}, period_id=8)
        assert detail.call_count == 1
        a.list_courses_for_teacher({DOCENTE}, period_id=8)
        assert route.call_count == 1 and detail.call_count == 1  # hit: detalle desde self._cache
        a.list_courses_for_teacher({DOCENTE}, period_id=9)
        assert route.call_count == 2
        # el PUT de un resultado invalida el detalle: el próximo listado lo vuelve a pedir
        m.put(f"{GA}/planificacion/cursos/42/inscripciones/a", json={})
        a.update_enrollment_result(
            42, "a", status="APROBADO", final_grade=Decimal("8"), result_date=date(2026, 12, 3)
        )
        detail = m.get(f"{GA}/planificacion/cursos/42", json={**CURSO_42, "docentes": []})
        with _captured(caplog):
            got = a.list_courses_for_teacher({DOCENTE}, period_id=8)
        # el PUT también vacía el cache docente→cursos (los parciales traen inscriptos); el detalle fresco
        # ya no lista al docente: se descarta (D4)
        assert route.call_count == 3 and detail.call_count == 1 and got == []
        assert any(r.message == "ga_teacher_course_mismatch" for r in caplog.records)


def test_update_enrollment_result_put_body_and_url_encoding():
    with requests_mock.Mocker() as m:
        m.put(requests_mock.ANY, status_code=200, json={})
        ga().update_enrollment_result(
            42, "alumno/45 6", status="APROBADO", final_grade=Decimal("8.5"), result_date=date(2026, 12, 3)
        )
        req = m.request_history[0]
        assert req.method == "PUT" and req.url.endswith(
            "/planificacion/cursos/42/inscripciones/alumno%2F45%206"
        )
        assert req.json() == {"estado": "APROBADO", "notaFinal": 8.5, "fechaResultado": "2026-12-03"}
        ga().update_enrollment_result(
            42,
            "ba310c57-a684-4dbf-a4a4-905fcfbefa08",
            status="REGULAR",
            final_grade=None,
            result_date=date(2026, 12, 3),
        )
        assert m.request_history[1].json()["notaFinal"] is None


def test_update_enrollment_result_errors():
    with requests_mock.Mocker() as m:
        m.put(f"{GA}/planificacion/cursos/42/inscripciones/a", status_code=422)
        m.put(f"{GA}/planificacion/cursos/42/inscripciones/b", status_code=500)
        with pytest.raises(UpstreamError) as e:
            ga().update_enrollment_result(
                42, "a", status="APROBADO", final_grade=Decimal(8), result_date=date.today()
            )
        assert e.value.code == "UPSTREAM_REJECTED"
        with pytest.raises(UpstreamError):
            ga().update_enrollment_result(
                42, "b", status="APROBADO", final_grade=Decimal(8), result_date=date.today()
            )


def test_ga_403_is_academic_access_denied():
    """Plan D8: 403 de G9 a nuestro token de servicio → 502 ACADEMIC_ACCESS_DENIED (lecturas y PUT)."""
    with requests_mock.Mocker() as m:
        m.get(f"{GA}/planificacion/periodos", status_code=403, json={"code": "FORBIDDEN"})
        m.put(f"{GA}/planificacion/cursos/42/inscripciones/a", status_code=403)
        with pytest.raises(AcademicAccessDenied) as e:
            ga().list_periods()
        assert e.value.status == 502 and e.value.code == "ACADEMIC_ACCESS_DENIED"
        assert e.value.upstream_status == 403 and e.value.upstream_code == "FORBIDDEN"
        with pytest.raises(AcademicAccessDenied):
            ga().update_enrollment_result(
                42, "a", status="APROBADO", final_grade=Decimal(8), result_date=date(2026, 12, 3)
            )


def test_put_400_business_rule_single_call():
    with requests_mock.Mocker() as m:
        put = m.put(
            f"{GA}/planificacion/cursos/42/inscripciones/a",
            status_code=400,
            json={"code": "BUSINESS_RULE_VIOLATION", "detail": "no"},
        )
        with pytest.raises(UpstreamError) as e:
            ga().update_enrollment_result(
                42, "a", status="APROBADO", final_grade=Decimal(8), result_date=date(2026, 12, 3)
            )
        assert e.value.upstream_status == 400 and e.value.upstream_code == "BUSINESS_RULE_VIOLATION"
        assert put.call_count == 1


def test_401_invalidates_service_token_and_retries_once():
    with requests_mock.Mocker() as m:
        m.post(
            f"{CORE}/internal/v1/service-auth/token",
            [
                {"json": {"accessToken": "t1", "expiresIn": 900}},
                {"json": {"accessToken": "t2", "expiresIn": 900}},
            ],
        )
        m.get(
            f"{GA}/planificacion/periodos",
            [{"status_code": 401, "json": {"code": "UNAUTHORIZED"}}, {"json": [PERIODO]}],
        )
        provider = TokenProvider(CORE, "cid", "secret")
        a = ga(ServiceTokenAuth(provider))
        assert a.list_periods()[0].id == 8
        auths = [r.headers["Authorization"] for r in m.request_history if r.url.startswith(GA)]
        assert auths == ["Bearer t1", "Bearer t2"]


def test_invalid_gateway_signature_keeps_token():
    """Plan D5: 401 INVALID_GATEWAY_SIGNATURE es configuración CORE↔G9: ni se renueva el token ni se reintenta."""
    with requests_mock.Mocker() as m:
        tok = m.post(f"{CORE}/internal/v1/service-auth/token", json={"accessToken": "t1", "expiresIn": 900})
        per = m.get(
            f"{GA}/planificacion/periodos", status_code=401, json={"code": "INVALID_GATEWAY_SIGNATURE"}
        )
        a = ga(ServiceTokenAuth(TokenProvider(CORE, "cid", "secret")))
        with pytest.raises(UpstreamError) as e:
            a.list_periods()
        assert e.value.status == 502 and e.value.code == "UPSTREAM_GATEWAY_SIGNATURE_INVALID"
        assert e.value.upstream_status == 401 and e.value.upstream_code == "INVALID_GATEWAY_SIGNATURE"
        assert tok.call_count == 1 and per.call_count == 1


def test_put_401_invalidates_but_not_retried():
    """Plan D6: un 401 en PUT invalida el token pero no repite el PUT."""
    with requests_mock.Mocker() as m:
        tok = m.post(
            f"{CORE}/internal/v1/service-auth/token",
            [
                {"json": {"accessToken": "t1", "expiresIn": 900}},
                {"json": {"accessToken": "t2", "expiresIn": 900}},
            ],
        )
        put = m.put(f"{GA}/x", status_code=401, text="no json")
        http = HttpClient(
            "academic", GA, ServiceTokenAuth(TokenProvider(CORE, "cid", "secret")), max_retries=0
        )
        assert http.request("PUT", "/x", json={}).status_code == 401
        assert put.call_count == 1
        http.auth.headers()  # el próximo pedido usa un token nuevo
        assert tok.call_count == 2


# ---------------------------------------------------------------- token provider
def test_token_provider_caches_until_refresh_margin():
    with requests_mock.Mocker() as m:
        m.post(f"{CORE}/internal/v1/service-auth/token", json={"accessToken": "t1", "expiresIn": 900})
        p = TokenProvider(CORE, "cid", "secret")
        assert p.get_token() == p.get_token() == "t1"
        assert m.call_count == 1 and m.request_history[0].json() == {
            "clientId": "cid",
            "clientSecret": "secret",
        }
        p.invalidate()
        p.get_token()
        assert m.call_count == 2


def test_token_provider_short_lived_token_refreshes():
    with requests_mock.Mocker() as m:
        m.post(f"{CORE}/internal/v1/service-auth/token", json={"accessToken": "t", "expiresIn": 30})
        p = TokenProvider(CORE, "c", "s")
        p.get_token()
        p.get_token()
        assert m.call_count == 2  # < 60 s to expiry -> refreshed every time


def test_token_provider_failures():
    with requests_mock.Mocker() as m:
        m.post(f"{CORE}/internal/v1/service-auth/token", status_code=401)
        with pytest.raises(UpstreamError):
            TokenProvider(CORE, "c", "s").get_token()
        m.post(f"{CORE}/internal/v1/service-auth/token", exc=requests.exceptions.ConnectTimeout)
        with pytest.raises(UpstreamError) as e:
            TokenProvider(CORE, "c", "s").get_token()
        assert e.value.status == 504


# ---------------------------------------------------------------- CORE events
def events(status=202):
    return CoreEventsLive(HttpClient("core", CORE, StaticBearer("svc"), max_retries=0)), status


@pytest.mark.parametrize(
    "status,retryable", [(500, True), (503, True), (429, True), (400, False), (422, False)]
)
def test_publish_error_classification(status, retryable):
    with requests_mock.Mocker() as m:
        m.post(f"{CORE}/internal/v1/events", status_code=status)
        with pytest.raises(PublishError) as e:
            CoreEventsLive(HttpClient("core", CORE, StaticBearer("svc"), max_retries=0)).publish(
                {"eventId": "x"}
            )
        assert e.value.retryable is retryable


def test_publish_ok_and_network_error_retryable():
    with requests_mock.Mocker() as m:
        m.post(f"{CORE}/internal/v1/events", status_code=202)
        c = CoreEventsLive(HttpClient("core", CORE, StaticBearer("svc"), max_retries=0))
        c.publish({"eventId": "x"})
        assert (
            m.request_history[0].json() == {"eventId": "x"}
            and m.request_history[0].headers["Authorization"] == "Bearer svc"
        )
        # Contrato CORE §9.2: Idempotency-Key = eventId
        assert m.request_history[0].headers["Idempotency-Key"] == "x"
        m.post(f"{CORE}/internal/v1/events", exc=requests.exceptions.ConnectionError)
        with pytest.raises(PublishError) as e:
            c.publish({"eventId": "y"})
        assert e.value.retryable is True


def test_service_token_calls_send_x_service_name_but_user_token_calls_do_not(app):
    """Contrato CORE §2: X-Service-Name (= claim `service` del token) solo en llamadas de servicio."""
    from app.integrations.outbound_auth import ForwardUserToken

    with requests_mock.Mocker() as m:
        m.post(f"{CORE}/internal/v1/service-auth/token", json={"accessToken": "svc", "expiresIn": 900})
        m.post(f"{CORE}/internal/v1/events", status_code=202)
        provider = TokenProvider(CORE, "teacher-service", "secret")
        CoreEventsLive(HttpClient("core", CORE, ServiceTokenAuth(provider), max_retries=0)).publish(
            {"eventId": "e1"}
        )
        sent = m.request_history[-1].headers
        assert sent["X-Service-Name"] == "teacher" and sent["Authorization"] == "Bearer svc"

        with app.test_request_context(headers={"Authorization": "Bearer docente"}):
            headers = ForwardUserToken(ServiceTokenAuth(provider)).headers()
        assert headers == {"Authorization": "Bearer docente"}  # con el token del usuario no va


def test_post_is_never_auto_retried():
    http = HttpClient("core", CORE, max_retries=3)
    adapter = http.session.get_adapter(CORE)
    assert "POST" not in adapter.max_retries.allowed_methods and "GET" in adapter.max_retries.allowed_methods
    assert "PUT" not in adapter.max_retries.allowed_methods  # plan D7: PUT tampoco se reintenta
    assert http.timeout == (3, 8)


def test_correlation_id_sent_outside_request_context():
    """Plan D12: X-Correlation-Id siempre, aunque no haya request (hilos, CLI)."""
    import uuid

    with requests_mock.Mocker() as m:
        m.get(f"{GA}/planificacion/periodos", json=[PERIODO])
        ga().list_periods()
        assert uuid.UUID(m.request_history[-1].headers["X-Correlation-Id"])


def test_rejected_carries_upstream_code():
    http = HttpClient("academic", GA, max_retries=0)
    with requests_mock.Mocker() as m:
        m.put(
            f"{GA}/x",
            status_code=400,
            json={"code": "BUSINESS_RULE_VIOLATION", "detail": "no"},
            headers={"Content-Type": "application/problem+json"},
        )
        err = http.rejected(http.request("PUT", "/x", json={}))
        assert err.upstream_status == 400 and err.upstream_code == "BUSINESS_RULE_VIOLATION"
        m.put(f"{GA}/x", status_code=400, text="<html>no json</html>")
        assert http.rejected(http.request("PUT", "/x", json={})).upstream_code is None


# ---------------------------------------------------------------- student directory
def test_directory_live(caplog):
    """Backoffice GET /internal/v1/users/{userId} (ruta de servicio de M8; /api/v1 da 403 a tokens de servicio)."""
    base = "https://dir.test"
    juan = "ba310c57-a684-4dbf-a4a4-905fcfbefa08"
    unknown = "00000000-0000-4000-8000-000000000999"
    with requests_mock.Mocker() as m:
        m.get(
            f"{base}/internal/v1/users/{juan}",
            json={
                "userId": juan,
                "email": "jperez@uade.edu.ar",
                "firstName": "Juan",
                "lastName": "Pérez",
                "documentId": "40123456",
                "fileNumber": "1102345",
                "roles": ["STUDENT"],
                "status": "ACTIVE",
                "siteId": "3e9b0a12-55cc-4d77-9a01-6b2f8c4e1d90",
                "careerId": None,
            },
        )
        m.get(f"{base}/internal/v1/users/{unknown}", status_code=404)
        d = StudentDirectoryLive(HttpClient("student-directory", base, StaticBearer("t"), max_retries=0))
        with _captured(caplog, "app.integrations.student_directory_live"):
            got = d.get_profiles([juan, unknown])
        assert any(r.message == "directory_user_not_found" for r in caplog.records)
        assert set(got) == {juan}
        assert got[juan].full_name == "Juan Pérez" and got[juan].file_number == "1102345"
        assert got[juan].document == "40123456"
        assert d.get_profiles([]) == {}
        m.get(f"{base}/internal/v1/users/alumno-1001", status_code=400)  # id que no es UUID (AC-11)
        assert set(d.get_profiles([juan, unknown, "alumno-1001"])) == {juan}
        for failure in (
            {"status_code": 401},
            {"status_code": 403},
            {"status_code": 500},
            {"exc": requests.Timeout},
        ):
            route = m.get(f"{base}/internal/v1/users/{juan}", **failure)
            with pytest.raises(StudentDirectoryUnavailable):
                d.get_profiles([juan])
            if failure.get("status_code") == 401:
                # StaticBearer.on_unauthorized no renueva nada, pero HttpClient reintenta el GET una vez
                assert route.call_count == 2


# ---------------------------------------------------------------- W-62: 429 de un vecino
def test_429_is_fast_503_rate_limited_with_retry_after():
    """AC-14: un 429 con Retry-After: 60 se corta enseguida (503 UPSTREAM_RATE_LIMITED); no espera ni reintenta."""
    import time

    with requests_mock.Mocker() as m:
        route = m.get(f"{GA}/planificacion/periodos", status_code=429, headers={"Retry-After": "60"})
        started = time.perf_counter()
        with pytest.raises(UpstreamError) as e:
            ga().list_periods()
        assert time.perf_counter() - started < 1
        assert route.call_count == 1
    assert (e.value.status, e.value.code, e.value.upstream_status) == (503, "UPSTREAM_RATE_LIMITED", 429)
    assert e.value.headers == {"Retry-After": "60"}
    with requests_mock.Mocker() as m:  # sin Retry-After (o con fecha HTTP): 60 por default
        m.get(f"{GA}/planificacion/periodos", status_code=429, headers={"Retry-After": "Wed, 21 Oct 2026"})
        with pytest.raises(UpstreamError) as e:
            ga().list_periods()
    assert e.value.headers == {"Retry-After": "60"}


def test_retry_ignores_retry_after_header():
    """AC-15: el reintento de un GET ante 503 usa el backoff corto, nunca el Retry-After del vecino."""
    retry = HttpClient("core", CORE, max_retries=2).session.get_adapter(CORE).max_retries
    assert retry.respect_retry_after_header is False
    assert 429 not in retry.status_forcelist and retry.backoff_factor <= 0.5


def test_directory_rate_limited_is_not_wrapped():
    """El 503 UPSTREAM_RATE_LIMITED del directorio sale tal cual (no STUDENT_DIRECTORY_UNAVAILABLE)."""
    d = StudentDirectoryLive(HttpClient("student-directory", CORE, StaticBearer("s"), max_retries=0))
    with requests_mock.Mocker() as m:
        m.get(requests_mock.ANY, status_code=429, headers={"Retry-After": "5"})
        with pytest.raises(UpstreamError) as e:
            d.get_profiles(["a"])
    assert e.value.code == "UPSTREAM_RATE_LIMITED" and e.value.headers == {"Retry-After": "5"}


# ---------------------------------------------------------------- W-53: "Mis cursos" con 1 pedido
def _g9_row(cid: int, docente: str = DOCENTE) -> dict:
    """Elemento de G9 (CursoDelDocenteRespuestaDto): {docenteId, rol, curso: CursoDto}."""
    return {
        "docenteId": docente,
        "rol": "TITULAR",
        "curso": {
            "id": cid,
            "codigo": f"C-{cid}",
            "diaSemana": "MONDAY",
            "horaInicio": "18:00:00",
            "horaFin": "20:00:00",
            "turno": "NOCHE",
            "fechaInicio": "2026-08-10",
            "fechaFin": "2026-12-05",
            "sedeId": 2,
            "sedeNombre": "Monserrat",
            "aulaId": 4,
            "aulaNombre": "Aula 204",
            "modalidad": "PRESENCIAL",
            "estado": "EN_CURSO",
            "cupoMaximo": 40,
            "inscriptosActivos": 31,
            "asignatura": {"id": 15, "codigo": "DDA2", "nombre": "Desarrollo de Aplicaciones II"},
            "periodo": PERIODO,
        },
    }


def test_teacher_courses_one_request_with_g9_shape():
    """AC-11/AC-12: 8 cursos → 1 solo pedido a G9; cada curso sale de `curso` (sin /planificacion/cursos/{id})."""
    with requests_mock.Mocker() as m:
        detail = m.get(requests_mock.ANY, status_code=500)  # cualquier otro pedido rompe el test
        route = m.get(f"{GA}/planificacion/docentes/{DOCENTE}/cursos", json=[_g9_row(i) for i in range(1, 9)])
        got = ga().list_courses_for_teacher({DOCENTE}, period_id=8)
        assert route.call_count == 1 and detail.call_count == 0 and len(m.request_history) == 1
    assert [d.course.id for d in got] == list(range(1, 9))
    d = got[0]
    assert (d.subject.name, d.period.label) == ("Desarrollo de Aplicaciones II", "2° Cuatrimestre 2026")
    (s,) = d.schedule
    assert (s.weekday, str(s.start), str(s.end), s.room_id, s.room_name) == (
        "MONDAY",
        "18:00:00",
        "20:00:00",
        4,
        "Aula 204",
    )
    c = d.course
    assert (c.campus_id, c.campus_name, c.modality, c.status, c.max_seats, c.active_enrolled) == (
        2,
        "Monserrat",
        "PRESENCIAL",
        "EN_CURSO",
        40,
        31,
    )
    assert [(t.teacher_id, t.role) for t in d.teachers] == [(DOCENTE, "TITULAR")] and d.enrollments == []


def test_partial_courses_never_feed_the_detail_cache():
    """AC-13: abrir un curso sigue pidiendo /planificacion/cursos/{id} (padrón y docentes completos)."""
    with requests_mock.Mocker() as m:
        m.get(f"{GA}/planificacion/docentes/{DOCENTE}/cursos", json=[_g9_row(42)])
        detail = m.get(f"{GA}/planificacion/cursos/42", json=CURSO_42)
        a = ga()
        a.list_courses_for_teacher({DOCENTE})
        a.list_courses_for_teacher({DOCENTE})  # cache docente→cursos: sigue sin pedir el detalle
        assert detail.call_count == 0
        full = a.get_course(42)
        assert detail.call_count == 1 and full.enrollments  # detalle completo, con padrón


def test_g9_rows_filtered_by_docente_and_short_period():
    """D4 sobre la forma de G9 (docenteId ≠ sub se descarta) y período abreviado (D12)."""
    other = _g9_row(43, "7c2f1a90-3d55-4e21-9b8c-0a1f4d6e2b34")
    short = _g9_row(44)
    short["curso"]["periodo"] = {"id": 8, "anio": 2026, "numero": 2}
    with requests_mock.Mocker() as m:
        m.get(f"{GA}/planificacion/docentes/{DOCENTE}/cursos", json={"items": [_g9_row(42), other, short]})
        got = ga().list_courses_for_teacher({DOCENTE})
    assert [d.course.id for d in got] == [42, 44]
    assert (got[1].period.year, got[1].period.number) == (2026, 2)
