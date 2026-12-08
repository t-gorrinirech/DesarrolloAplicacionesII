"""Gestión Académica y Backoffice simulados: exigen token de servicio y devuelven el JSON que espera el adaptador live."""

from __future__ import annotations

from .conftest import JUAN, MARIA, STUDENT_CLIENT, bearer, service_token, user_token

GA = "/ga"
BO = "/backoffice"


def test_neighbors_require_a_service_token(client):
    assert client.get(f"{GA}/planificacion/periodos").status_code == 401
    user = bearer(user_token(client, "maria.gomez@uade.edu.ar"))
    assert client.get(f"{GA}/planificacion/periodos", headers=user).status_code == 403
    assert client.get(f"{BO}/internal/v1/users/{JUAN}", headers=user).status_code == 403


def test_academic_catalog_and_course_detail(client):
    h = bearer(service_token(client))
    periods = client.get(f"{GA}/planificacion/periodos", headers=h).get_json()
    assert {"id", "anio", "numero", "fechaInicio", "fechaFin"} <= set(periods[0])
    turns = client.get(f"{GA}/planificacion/turnos-examen", headers=h).get_json()
    assert {"id", "nombre", "fechaInicio", "inscripcionDesde", "inscripcionHasta"} <= set(turns[0])
    summaries = client.get(f"{GA}/planificacion/cursos?periodoId=8", headers=h).get_json()
    assert 42 in [c["id"] for c in summaries]
    detail = client.get(f"{GA}/planificacion/cursos/42", headers=h).get_json()
    assert detail["curso"]["asignatura"]["codigo"] == "DDA2"
    assert MARIA in [d["docenteId"] for d in detail["docentes"]]
    assert JUAN in [i["alumnoId"] for i in detail["inscripciones"]]
    assert client.get(f"{GA}/planificacion/cursos/9999", headers=h).get_json()["code"] == "COURSE_NOT_FOUND"
    assert detail["curso"]["diaSemana"] and "horarios" not in detail  # horario plano, como M9
    pre = client.get(f"{GA}/academica/asignaturas/15/correlatividades", headers=h).get_json()
    assert pre["asignaturaId"] == 15 and {c["tipo"] for c in pre["condiciones"]} == {"APROBADA", "REGULAR"}


def test_enrollment_result_is_persisted_in_memory(client):
    h = bearer(service_token(client))
    body = {"estado": "APROBADO", "notaFinal": 8.0, "fechaResultado": "2026-12-01"}
    assert (
        client.put(f"{GA}/planificacion/cursos/42/inscripciones/{JUAN}", json=body, headers=h).status_code
        == 200
    )
    enr = {
        i["alumnoId"]: i
        for i in client.get(f"{GA}/planificacion/cursos/42", headers=h).get_json()["inscripciones"]
    }[JUAN]
    assert enr["estado"] == "APROBADO" and enr["notaFinal"] == 8.0 and enr["fechaResultado"] == "2026-12-01"
    no_grade = {"estado": "DESAPROBADO", "notaFinal": None, "fechaResultado": "2026-12-01"}
    rejected = client.put(f"{GA}/planificacion/cursos/42/inscripciones/{JUAN}", json=no_grade, headers=h)
    assert rejected.status_code == 400 and rejected.get_json()["code"] == "BUSINESS_RULE_VIOLATION"
    missing = client.put(f"{GA}/planificacion/cursos/42/inscripciones/nadie", json=body, headers=h)
    assert missing.status_code == 404
    assert (
        client.put(f"{GA}/planificacion/cursos/42/inscripciones/{JUAN}", json={}, headers=h).status_code
        == 400
    )


def test_backoffice_user_directory(client):
    h = bearer(service_token(client))
    p = client.get(f"{BO}/internal/v1/users/{MARIA}", headers=h).get_json()
    assert p["userId"] == MARIA and p["firstName"] == "María" and p["fileNumber"] == "D-1001"
    assert client.get(f"{BO}/internal/v1/users/no-existe", headers=h).status_code == 404


def test_neighbors_can_run_open_for_a_real_core(tmp_path):
    """Con CORE real los tokens de servicio los firma OTRO JWKS: el mock no puede validarlos -> NEIGHBORS_AUTH=none."""
    from app import create_app, keys
    from app.config import Settings

    keys.reset_cache()
    cfg = Settings(
        database_url=f"sqlite:///{tmp_path / 'open.db'}", mock_dataset="base", neighbors_auth="none"
    )
    c = create_app(cfg).test_client()
    assert c.get(f"{GA}/planificacion/periodos").status_code == 200
    assert c.get(f"{BO}/internal/v1/users/{JUAN}").status_code == 200
    assert c.get("/api/v1/wallets/me").status_code == 401  # CORE sigue protegido


def test_ga_teacher_courses_route(client):
    """G9: GET /planificacion/docentes/{docenteId}/cursos (periodoId opcional); [] si no dicta nada."""
    h = bearer(service_token(client))
    url = f"{GA}/planificacion/docentes/{MARIA}/cursos"
    mine = client.get(url, headers=h).get_json()
    assert 42 in [r["curso"]["id"] for r in mine]
    # forma de G9 (04/12): {docenteId, rol, curso} con horario, asignatura y período dentro de `curso`
    row = next(r for r in mine if r["curso"]["id"] == 42)
    assert row["docenteId"] == MARIA and row["rol"]
    for field in ("diaSemana", "horaInicio", "horaFin", "modalidad", "estado", "cupoMaximo", "inscriptosActivos"):
        assert field in row["curso"]
    assert row["curso"]["asignatura"]["nombre"] and row["curso"]["periodo"]["fechaInicio"]
    assert [r["curso"]["id"] for r in client.get(f"{url}?periodoId=8", headers=h).get_json()] == [
        r["curso"]["id"] for r in mine if r["curso"]["periodoId"] == 8
    ]
    assert client.get(f"{url}?periodoId=9999", headers=h).get_json() == []
    nobody = client.get(f"{GA}/planificacion/docentes/{JUAN}/cursos", headers=h)
    assert nobody.status_code == 200 and nobody.get_json() == []


def test_ga_auth_codes_like_g9(client):
    """Como G9: sin token o inválido → 401 UNAUTHORIZED; servicio de otro módulo → 403 FORBIDDEN."""
    url = f"{GA}/planificacion/periodos"
    for headers in ({}, bearer("no-es-un-jwt")):
        r = client.get(url, headers=headers)
        assert r.status_code == 401 and r.get_json()["code"] == "UNAUTHORIZED"
    other = client.get(url, headers=bearer(service_token(client, STUDENT_CLIENT)))
    assert other.status_code == 403 and other.get_json()["code"] == "FORBIDDEN"


def test_dining_internal_reservations(client):
    """Comedor (M4) ruta interna: token de servicio, filtro from/to, forma {items, nextCursor}."""
    url = "/dining/internal/v1/reservations"
    assert client.get(f"{url}?userId={MARIA}").status_code == 401
    h = bearer(service_token(client))
    body = client.get(f"{url}?userId={MARIA}&from=2026-12-01&to=2026-12-31", headers=h).get_json()
    assert body["nextCursor"] is None and len(body["items"]) == 1
    (e,) = body["items"]
    assert e["type"] == "DINING_RESERVATION" and e["status"] == "RESERVED" and e["endAt"] > e["startAt"]
    assert client.get(f"{url}?userId={JUAN}", headers=h).get_json()["items"] == []
    assert client.get(url, headers=h).status_code == 400
