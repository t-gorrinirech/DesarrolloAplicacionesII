"""Ventana de anulación de actas y reversión en Gestión Académica (specs/acta-anulacion-ventana)."""

import dataclasses
import datetime as dt

import pytest
from sqlalchemy import update

from app.errors import AcademicAccessDenied, UpstreamError
from app.models import Acta
from tests.helpers import as_teacher
from tests.integration.test_actas import exam_id, gen_final, grade_final

H = as_teacher()
JUAN = "ba310c57-a684-4dbf-a4a4-905fcfbefa08"
LUCAS = "c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57"
ANA = "d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58"
REASON = {"reason": "Error en una nota del acta."}


@pytest.fixture()
def reverts_on(app, monkeypatch):
    settings = app.extensions["settings"]
    monkeypatch.setitem(
        app.extensions, "settings", dataclasses.replace(settings, annul_reverts_academic=True)
    )


def _final_acta(client):
    a = gen_final(client, grade_final(client))
    assert a.status_code == 201, a.get_data(as_text=True)
    return a.get_json()


def _cursada_acta(client):
    for tipo in ("PARCIAL_1", "PARCIAL_2"):
        r = client.put(
            f"/api/v1/courses/42/exams/{exam_id(client, tipo)}/grades",
            headers=H,
            json={"entries": [{"studentId": s, "grade": 8} for s in (JUAN, LUCAS, ANA)]},
        )
        assert r.status_code == 200, r.get_data(as_text=True)
    r = client.post("/api/v1/actas", headers=H, json={"courseId": 42, "type": "CURSADA"})
    assert r.status_code == 201, r.get_data(as_text=True)
    return r.get_json()


def _age(db_session, acta_id, delta):
    """Corre la fecha de generación hacia atrás (el reloj de los tests está congelado)."""
    gen = db_session.get(Acta, acta_id).generada_en
    db_session.execute(update(Acta).where(Acta.id == acta_id).values(generada_en=gen - delta))
    db_session.commit()


def _annul(client, acta_id):
    return client.post(f"/api/v1/actas/{acta_id}/annulment", headers=H, json=REASON)


def test_annul_within_window(client, seeded, db_session):
    """AC-1: dentro de los 3 días se anula; el DTO expone annulableUntil = generatedAt + 3 días."""
    a = _final_acta(client)
    gen = dt.datetime.fromisoformat(a["generatedAt"])
    assert dt.datetime.fromisoformat(a["annulableUntil"]) == gen + dt.timedelta(days=3)
    _age(db_session, a["id"], dt.timedelta(days=2, hours=23))
    r = _annul(client, a["id"])
    assert r.status_code == 200 and r.get_json()["status"] == "ANULADA"
    assert r.get_json()["warnings"] == []


def test_annul_window_expired(client, seeded, db_session):
    """AC-2: pasados 3 días -> 409 ACTA_ANNUL_WINDOW_EXPIRED y el acta sigue GENERADA."""
    a = _final_acta(client)
    _age(db_session, a["id"], dt.timedelta(days=3, minutes=5))
    r = _annul(client, a["id"])
    assert r.status_code == 409 and r.get_json()["code"] == "ACTA_ANNUL_WINDOW_EXPIRED"
    assert "más de 3 días" in r.get_json()["detail"]
    got = client.get(f"/api/v1/actas/{a['id']}", headers=H).get_json()
    assert got["status"] == "GENERADA"
    assert dt.datetime.fromisoformat(got["annulableUntil"]) < dt.datetime.now(dt.UTC)


def test_list_exposes_annulable_until(client, seeded):
    a = _final_acta(client)
    item = client.get("/api/v1/actas?courseId=42", headers=H).get_json()["items"][0]
    assert item["id"] == a["id"] and item["annulableUntil"] == a["annulableUntil"]


def test_revert_final_success(client, seeded, integ, reverts_on):
    """AC-3: FINAL anulada -> PUT REGULAR sin nota por cada alumno que el acta mandó a GA, sin warning."""
    a = _final_acta(client)
    integ.academic.updates.clear()
    r = _annul(client, a["id"])
    assert r.status_code == 200 and r.get_json()["status"] == "ANULADA" and r.get_json()["warnings"] == []
    sent = {(u["student_id"], u["status"], u["final_grade"]) for u in integ.academic.updates}
    assert sent == {(JUAN, "REGULAR", None), (LUCAS, "REGULAR", None)}  # AUSENTE nunca se mandó
    assert {u["result_date"] for u in integ.academic.updates} == {dt.date(2026, 10, 19)}


def test_revert_cursada_success(client, seeded, integ, reverts_on):
    """AC-3: CURSADA anulada -> PUT CURSANDO sin nota por alumno sincronizado."""
    a = _cursada_acta(client)
    integ.academic.updates.clear()
    r = _annul(client, a["id"])
    assert r.status_code == 200 and r.get_json()["warnings"] == []
    sent = {(u["student_id"], u["status"], u["final_grade"]) for u in integ.academic.updates}
    assert sent == {(s, "CURSANDO", None) for s in (JUAN, LUCAS, ANA)}


def test_revert_rejected_is_fail_safe(client, seeded, integ, reverts_on, monkeypatch):
    """AC-4: G9 rechaza (403 a uno, 400 a otro) -> acta ANULADA, 200 y un ACTA_REVERT_FAILED por tipo de falla."""
    a = _final_acta(client)

    def update(course_id, student_id, **kw):
        if student_id == JUAN:
            raise AcademicAccessDenied()
        raise UpstreamError("academic", upstream_status=400, upstream_code="BUSINESS_RULE_VIOLATION")

    monkeypatch.setattr(integ.academic, "update_enrollment_result", update)
    r = _annul(client, a["id"])
    assert r.status_code == 200, r.get_data(as_text=True)
    body = r.get_json()
    assert body["status"] == "ANULADA"
    assert body["warnings"] == [
        "ACTA_REVERT_FAILED: Gestión Académica no aceptó revertir el resultado de 1 alumno(s) "
        "(código 403). La inscripción en Gestión Académica sigue con el resultado del acta.",
        "ACTA_REVERT_FAILED: Gestión Académica no aceptó revertir el resultado de 1 alumno(s) "
        "(código BUSINESS_RULE_VIOLATION). La inscripción en Gestión Académica sigue con el resultado del acta.",
    ]
    assert client.get(f"/api/v1/actas/{a['id']}", headers=H).get_json()["status"] == "ANULADA"


def test_revert_timeouts_grouped(client, seeded, integ, reverts_on, monkeypatch):
    """AC-4: dos 504 se agrupan en un único warning con la cantidad de alumnos."""
    a = _final_acta(client)

    def boom(*_a, **_k):
        raise UpstreamError("academic", status=504)

    monkeypatch.setattr(integ.academic, "update_enrollment_result", boom)
    r = _annul(client, a["id"])
    assert r.status_code == 200 and r.get_json()["status"] == "ANULADA"
    assert r.get_json()["warnings"] == [
        "ACTA_REVERT_FAILED: Gestión Académica no aceptó revertir el resultado de 2 alumno(s) "
        "(código UPSTREAM_TIMEOUT). La inscripción en Gestión Académica sigue con el resultado del acta."
    ]


def test_flag_off_does_not_call_ga(client, seeded, integ):
    """AC-5: ANNUL_REVERTS_ACADEMIC=false (default) -> la anulación no llama a GA."""
    a = _final_acta(client)
    integ.academic.updates.clear()
    r = _annul(client, a["id"])
    assert r.status_code == 200 and r.get_json()["warnings"] == []
    assert integ.academic.updates == []
