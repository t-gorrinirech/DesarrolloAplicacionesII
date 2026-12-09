import dataclasses
import datetime as dt
import threading

from sqlalchemy import select

from app.integrations.base import Subject
from app.models import Acta, OutboxEvent
from tests.conftest import make_app
from tests.helpers import as_service, as_teacher, exam_body

EX = "/api/v1/courses/42/exams"
H = as_teacher()


def exam_id(client, tipo, course=42, headers=H):
    return next(
        e["id"]
        for e in client.get(f"/api/v1/courses/{course}/exams", headers=headers).get_json()
        if e["type"] == tipo
    )


def approve_cursada(client, grades, course=42, headers=H):
    """Carga P1 = P2 = max(nota del final, 4) a cada alumno: cursada aprobada con la MISMA nota que el
    final, así la nota final de la materia ((cursada + final) / 2) coincide con la del examen."""

    def parcial(g):
        return max(float(g.get("grade") or 8), 4)

    for tipo in ("PARCIAL_1", "PARCIAL_2"):
        entries = [{"studentId": g["studentId"], "grade": parcial(g)} for g in grades]
        r = client.put(
            f"/api/v1/courses/{course}/exams/{exam_id(client, tipo, course, headers)}/grades",
            headers=headers,
            json={"entries": entries},
        )
        assert r.status_code == 200, r.get_data(as_text=True)


def grade_final(client, grades=None):
    eid = exam_id(client, "FINAL")
    grades = grades or [
        {"studentId": "ba310c57-a684-4dbf-a4a4-905fcfbefa08", "grade": 8},
        {"studentId": "c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57", "grade": 3},
        {"studentId": "d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58", "absent": True},
    ]
    approve_cursada(client, grades)  # el final solo se carga con la cursada aprobada
    r = client.put(f"{EX}/{eid}/grades", headers=H, json={"entries": grades})
    assert r.status_code == 200, r.get_data(as_text=True)
    return eid


def gen_final(client, eid, **extra):
    return client.post(
        "/api/v1/actas", headers=H, json={"courseId": 42, "type": "FINAL", "examId": eid, **extra}
    )


def rows(body):
    return {r["studentId"]: (r["grade"], r["result"]) for r in body["rows"]}


def test_final_happy_path(client, seeded, integ):
    eid = grade_final(client)
    r = gen_final(client, eid, notes="Acta final")
    assert r.status_code == 201, r.get_data(as_text=True)
    a = r.get_json()
    assert r.headers["Location"] == f"/api/v1/actas/{a['id']}"
    assert (
        a["number"] == "2026-001"
        and a["type"] == "FINAL"
        and a["status"] == "GENERADA"
        and a["date"] == "2026-10-19"
    )
    assert rows(a) == {
        "ba310c57-a684-4dbf-a4a4-905fcfbefa08": (8.0, "APROBADO"),
        "c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57": (3.0, "DESAPROBADO"),
        "d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58": (None, "AUSENTE"),
    }
    assert [x["order"] for x in a["rows"]] == [1, 2, 3]
    assert a["subject"] == "Desarrollo de Aplicaciones II" and a["commission"] == "DDA2-A"
    assert (
        a["period"] == "2° Cuatrimestre 2026"
        and a["teacherName"] == "María Gómez"
        and a["teacherId"] == "5f0a8e21-4c7b-4d19-9a3e-61b2c8d7f034"
    )
    assert a["counts"] == {"approved": 1, "failed": 1, "absent": 1, "regular": 0, "free": 0}
    assert a["sync"]["ok"] == 2 and a["sync"]["error"] == 0 and a["warnings"] == []
    sent = {
        (u["student_id"], u["status"], u["final_grade"] and float(u["final_grade"]))
        for u in integ.academic.updates
    }
    assert sent == {
        ("ba310c57-a684-4dbf-a4a4-905fcfbefa08", "APROBADO", 8.0),
        ("c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57", "DESAPROBADO", 3.0),
    }  # AUSENTE never sent


def test_attendance_gate_libre(client, seeded):
    eid = grade_final(
        client,
        [
            {"studentId": "ba310c57-a684-4dbf-a4a4-905fcfbefa08", "grade": 8},
            {"studentId": "c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57", "grade": 8},
            {"studentId": "d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58", "grade": 3},
        ],
    )
    a = gen_final(client, eid).get_json()
    # 457 has 50% attendance (LIBRE): passed the exam but the course is NOT approved
    assert rows(a)["c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57"] == (8.0, "LIBRE")
    assert rows(a)["ba310c57-a684-4dbf-a4a4-905fcfbefa08"] == (8.0, "APROBADO") and rows(a)[
        "d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58"
    ] == (3.0, "DESAPROBADO")
    assert a["counts"]["free"] == 1


def test_boundary_4_and_399(client, seeded):
    eid = grade_final(
        client,
        [
            {"studentId": "ba310c57-a684-4dbf-a4a4-905fcfbefa08", "grade": 4},
            {"studentId": "d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58", "grade": 3.99},
        ],
    )
    a = gen_final(client, eid).get_json()
    assert rows(a)["ba310c57-a684-4dbf-a4a4-905fcfbefa08"] == (4.0, "APROBADO") and rows(a)[
        "d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58"
    ] == (3.99, "DESAPROBADO")
    assert rows(a)["c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57"] == (None, "AUSENTE")  # enrolled with no grade row


def test_final_requires_regular_off(database_url, seeded):
    app = make_app(database_url, FINAL_REQUIRES_REGULAR="false")
    c = app.test_client()
    eid = grade_final(c, [{"studentId": "c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57", "grade": 8}])
    assert rows(gen_final(c, eid).get_json())["c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57"] == (8.0, "APROBADO")


def test_no_attendance_rows_means_libre_for_final(client, seeded):
    h = as_teacher("7c2f1a90-3d55-4e21-9b8c-0a1f4d6e2b34")
    for tipo in ("PARCIAL_1", "PARCIAL_2"):
        assert (
            client.post("/api/v1/courses/43/exams", headers=h, json=exam_body(type=tipo)).status_code == 201
        )
    entry = {"studentId": "00000000-0000-4000-a000-000000000101", "grade": 8}
    approve_cursada(client, [entry], course=43, headers=h)
    r = client.post("/api/v1/courses/43/exams", headers=h, json=exam_body(type="FINAL", date="2026-12-03"))
    assert r.status_code == 201
    eid = r.get_json()["id"]
    r = client.put(f"/api/v1/courses/43/exams/{eid}/grades", headers=h, json={"entries": [entry]})
    assert r.status_code == 200, r.get_data(as_text=True)
    a = client.post(
        "/api/v1/actas", headers=h, json={"courseId": 43, "type": "FINAL", "examId": eid}
    ).get_json()
    assert rows(a)["00000000-0000-4000-a000-000000000101"] == (8.0, "LIBRE")


def test_precondition_errors(client, seeded):
    p1 = exam_id(client, "PARCIAL_1")
    final = exam_id(client, "FINAL")
    p2 = exam_id(client, "PARCIAL_2")
    post = lambda body, h=H: client.post("/api/v1/actas", headers=h, json=body)  # noqa: E731
    assert post({"courseId": 42, "type": "FINAL"}).status_code == 400
    assert post({"courseId": 42, "type": "CURSADA", "examId": final}).status_code == 400
    r = post({"courseId": 42, "type": "FINAL", "examId": final})
    assert r.status_code == 409 and r.get_json()["code"] == "NO_GRADES"
    r = post({"courseId": 42, "type": "FINAL", "examId": p1})
    assert r.status_code == 409 and r.get_json()["code"] == "EXAM_NOT_FINAL_TYPE"
    assert post({"courseId": 42, "type": "FINAL", "examId": 99999}).get_json()["code"] == "EXAM_NOT_FOUND"
    client.post(f"{EX}/{p2}/cancellation", headers=H, json={})
    assert post({"courseId": 42, "type": "FINAL", "examId": p2}).get_json()["code"] == "EXAM_CANCELLED"
    assert post({"courseId": 43, "type": "CURSADA"}).status_code == 403
    assert post({"courseId": 44, "type": "CURSADA"}).get_json()["code"] == "COURSE_CANCELLED"
    r = post({"courseId": 43, "type": "CURSADA"}, as_teacher("7c2f1a90-3d55-4e21-9b8c-0a1f4d6e2b34"))
    assert r.status_code == 409 and r.get_json()["code"] == "NO_ATTENDANCE_RECORDED"
    assert post({"courseId": 9999, "type": "CURSADA"}).get_json()["code"] == "COURSE_NOT_FOUND"


def test_exam_of_another_course_is_404(client, seeded):
    final = exam_id(client, "FINAL")
    r = client.post("/api/v1/actas", headers=H, json={"courseId": 30, "type": "FINAL", "examId": final})
    assert r.status_code == 404 and r.get_json()["code"] == "EXAM_NOT_FOUND"


def test_cursada_needs_attendance_and_both_parciales(client, seeded, integ):
    # Cursada aprobada = asistencia >= 75 % Y P1/P2 efectivos >= 4 (no un promedio).
    # Lucas: 50 % de asistencia -> LIBRE aunque tenga 9. Ana: P1 = 3 y P2 = 9 (promedio 6) sin recuperar
    # -> DESAPROBADO.
    for tipo, (juan, lucas, ana) in (("PARCIAL_1", (8, 9, 3)), ("PARCIAL_2", (7, 9, 9))):
        r = client.put(
            f"{EX}/{exam_id(client, tipo)}/grades",
            headers=H,
            json={
                "entries": [
                    {"studentId": "ba310c57-a684-4dbf-a4a4-905fcfbefa08", "grade": juan},
                    {"studentId": "c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57", "grade": lucas},
                    {"studentId": "d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58", "grade": ana},
                ]
            },
        )
        assert r.status_code == 200, r.get_data(as_text=True)
    r = client.post("/api/v1/actas", headers=H, json={"courseId": 42, "type": "CURSADA"})
    assert r.status_code == 201, r.get_data(as_text=True)
    a = r.get_json()
    assert rows(a) == {
        "ba310c57-a684-4dbf-a4a4-905fcfbefa08": (None, "REGULAR"),
        "c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57": (None, "LIBRE"),
        "d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58": (None, "DESAPROBADO"),
    }
    assert a["counts"] == {"approved": 0, "failed": 1, "absent": 0, "regular": 1, "free": 1}
    assert {(u["student_id"], u["status"], u["final_grade"]) for u in integ.academic.updates} == {
        ("ba310c57-a684-4dbf-a4a4-905fcfbefa08", "REGULAR", None),
        ("c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57", "LIBRE", None),
        ("d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58", "LIBRE", None),  # cursada desaprobada -> LIBRE en GA
    }
    assert a["sync"]["ok"] == 3


def test_duplicate_then_annul_then_next_number(client, seeded):
    eid = grade_final(client)
    first = gen_final(client, eid).get_json()
    r = gen_final(client, eid)
    assert r.status_code == 409 and r.get_json()["code"] == "ACTA_ALREADY_EXISTS"
    assert r.get_json()["existingActaId"] == first["id"]
    r = client.post(
        f"/api/v1/actas/{first['id']}/annulment", headers=H, json={"reason": "Error en una nota."}
    )
    assert r.status_code == 200 and r.get_json()["status"] == "ANULADA" and r.get_json()["annulmentReason"]
    client.put(
        f"{EX}/{eid}/grades",
        headers=H,
        json={"entries": [{"studentId": "c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57", "grade": 5}]},
    )
    second = gen_final(client, eid).get_json()
    assert second["number"] == "2026-002"  # the annulled number is never reused


def test_annulment_rules(client, seeded):
    eid = grade_final(client)
    a = gen_final(client, eid).get_json()
    url = f"/api/v1/actas/{a['id']}/annulment"
    assert client.post(url, headers=H, json={"reason": "corto"}).status_code == 400
    assert client.post(url, headers=H, json={"reason": "   corto   "}).status_code == 400
    assert client.post(url, headers=H, json={"reason": "Motivo suficiente"}).status_code == 200
    r = client.post(url, headers=H, json={"reason": "Motivo suficiente"})
    assert r.status_code == 409 and r.get_json()["code"] == "ACTA_ALREADY_ANNULLED"
    r = client.post(f"/api/v1/actas/{a['id']}/sync", headers=H)
    assert r.status_code == 409 and r.get_json()["code"] == "ACTA_ANNULLED"


def test_results_view_reverts_to_previous_valid_acta(client, seeded):
    approve_cursada(client, [{"studentId": "ba310c57-a684-4dbf-a4a4-905fcfbefa08", "grade": 8}])
    cursada = client.post("/api/v1/actas", headers=H, json={"courseId": 42, "type": "CURSADA"}).get_json()
    eid = grade_final(client)
    final = gen_final(client, eid).get_json()
    res = client.get(
        "/api/v1/students/ba310c57-a684-4dbf-a4a4-905fcfbefa08/results", headers=as_service()
    ).get_json()
    assert res[0]["actaType"] == "FINAL" and res[0]["result"] == "APROBADO" and res[0]["grade"] == 8.0
    client.post(f"/api/v1/actas/{final['id']}/annulment", headers=H, json={"reason": "Motivo suficiente"})
    res = client.get(
        "/api/v1/students/ba310c57-a684-4dbf-a4a4-905fcfbefa08/results", headers=as_service()
    ).get_json()
    assert (
        res[0]["actaType"] == "CURSADA"
        and res[0]["result"] == "REGULAR"
        and res[0]["actaNumber"] == cursada["number"]
    )
    assert res[0]["resultDate"] == "2026-10-19" and res[0]["commission"] == "DDA2-A"
    client.post(f"/api/v1/actas/{cursada['id']}/annulment", headers=H, json={"reason": "Motivo suficiente"})
    assert (
        client.get(
            "/api/v1/students/ba310c57-a684-4dbf-a4a4-905fcfbefa08/results", headers=as_service()
        ).get_json()
        == []
    )


def test_sync_failure_keeps_acta_and_retry(client, seeded, integ, db_session):
    eid = grade_final(client)
    integ.academic.fail_for = {"c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57"}
    r = gen_final(client, eid)
    assert r.status_code == 201
    a = r.get_json()
    assert a["sync"]["ok"] == 1 and a["sync"]["error"] == 1
    integ.academic.fail_for = set()
    r = client.post(f"/api/v1/actas/{a['id']}/sync", headers=H)
    assert r.status_code == 200 and r.get_json()["sync"]["ok"] == 2 and r.get_json()["sync"]["error"] == 0
    assert client.get(f"/api/v1/actas/{a['id']}", headers=H).get_json()["sync"]["error"] == 0


def test_ga_business_rule_rejection_is_marked_and_not_resent(client, seeded, integ, db_session, monkeypatch):
    """AC-7 (plan D13): un 400 BUSINESS_RULE_VIOLATION de G9 queda en la fila y el resync no repite ese PUT."""
    from app.errors import UpstreamError
    from app.models import ActaDetalle

    lucas = "c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57"
    real = integ.academic.update_enrollment_result
    sent: list[str] = []

    def update(course_id, student_id, **kw):
        sent.append(student_id)
        if student_id == lucas:
            raise UpstreamError("academic", upstream_status=400, upstream_code="BUSINESS_RULE_VIOLATION")
        return real(course_id, student_id, **kw)

    monkeypatch.setattr(integ.academic, "update_enrollment_result", update)
    eid = grade_final(client)
    a = gen_final(client, eid).get_json()
    assert (a["sync"]["ok"], a["sync"]["error"]) == (1, 1)
    row = db_session.scalars(select(ActaDetalle).where(ActaDetalle.alumno_id == lucas)).one()
    assert row.sync_rechazo == "BUSINESS_RULE_VIOLATION"

    sent.clear()
    r = client.post(f"/api/v1/actas/{a['id']}/sync", headers=H)
    assert r.status_code == 200 and lucas not in sent and sent  # Juan se reenvía, Lucas no
    assert (r.get_json()["sync"]["ok"], r.get_json()["sync"]["error"]) == (1, 1)  # sigue contando como error
    assert client.get(f"/api/v1/actas/{a['id']}", headers=H).get_json()["sync"]["error"] == 1


def test_ga_rejections_accumulate_across_attempts(client, seeded, integ, db_session, monkeypatch):
    """Plan D13: sync.ok cuenta solo el intento actual; sync.error suma los fallos del intento y los
    rechazos BUSINESS_RULE_VIOLATION de cualquier intento, que nunca se reenvían."""
    from app.errors import UpstreamError
    from app.models import ActaDetalle

    juan, lucas = "ba310c57-a684-4dbf-a4a4-905fcfbefa08", "c3a1e0d2-5b6f-4c7a-8d9e-0f1a2b3c4d57"
    rejected = {lucas}
    sent: list[str] = []

    def update(course_id, student_id, **kw):
        sent.append(student_id)
        if student_id in rejected:
            raise UpstreamError("academic", upstream_status=400, upstream_code="BUSINESS_RULE_VIOLATION")
        raise UpstreamError("academic", status=504)

    monkeypatch.setattr(integ.academic, "update_enrollment_result", update)
    eid = grade_final(client)
    a = gen_final(client, eid).get_json()
    assert sorted(sent) == sorted([juan, lucas])
    assert (a["sync"]["ok"], a["sync"]["error"]) == (0, 2)  # Lucas rechazado, Juan timeout

    rejected.add(juan)  # en el resync G9 también rechaza a Juan
    sent.clear()
    r = client.post(f"/api/v1/actas/{a['id']}/sync", headers=H)
    assert r.status_code == 200 and sent == [juan]  # Lucas ya estaba rechazado: no se reenvía
    assert (r.get_json()["sync"]["ok"], r.get_json()["sync"]["error"]) == (0, 2)
    for sid in (juan, lucas):
        row = db_session.scalars(select(ActaDetalle).where(ActaDetalle.alumno_id == sid)).one()
        assert row.sync_rechazo == "BUSINESS_RULE_VIOLATION"

    sent.clear()
    r = client.post(f"/api/v1/actas/{a['id']}/sync", headers=H)
    assert r.status_code == 200 and sent == []  # ninguno se reenvía
    assert (r.get_json()["sync"]["ok"], r.get_json()["sync"]["error"]) == (0, 2)


def test_ga_down_during_sync_still_creates_acta(client, seeded, integ, monkeypatch):
    eid = grade_final(client)
    from app.errors import UpstreamError

    def boom(*a, **k):
        raise UpstreamError("academic", status=504)

    monkeypatch.setattr(integ.academic, "update_enrollment_result", boom)
    a = gen_final(client, eid).get_json()
    assert a["sync"] == {"ok": 0, "error": 2, "lastAttemptAt": a["sync"]["lastAttemptAt"]}


def test_directory_down_aborts_without_acta(client, seeded, integ, db_session):
    eid = grade_final(client)
    integ.directory.down = True
    r = gen_final(client, eid)
    assert r.status_code == 502 and r.get_json()["code"] == "STUDENT_DIRECTORY_UNAVAILABLE"
    assert db_session.scalars(select(Acta)).all() == []
    assert [e for e in db_session.scalars(select(OutboxEvent)).all() if "acta" in e.event_type] == []


def test_missing_profile_uses_placeholder_and_warns(client, seeded, integ):
    eid = grade_final(client)
    del integ.directory.profiles["d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58"]
    a = gen_final(client, eid).get_json()
    assert a["warnings"] == ["PROFILE_MISSING:d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58"]
    row = next(r for r in a["rows"] if r["studentId"] == "d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58")
    assert row["studentName"] == "d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58" and row["studentFileNumber"] == "S/D"


def test_backoffice_400_is_profile_missing_not_an_error(client, seeded, integ, monkeypatch):
    """AC-11/AC-12: Backoffice responde 400 a un id del padrón que no reconoce: el acta sale igual,
    con todas las filas, y ese alumno figura como "no encontrado" (mismo trato que un 404)."""
    import requests_mock

    from app.integrations.http import HttpClient
    from app.integrations.outbound_auth import StaticBearer
    from app.integrations.student_directory_live import StudentDirectoryLive

    base = "https://backoffice.test"
    rejected = "d4b2f1e3-6c7a-4d8b-9eaf-102b3c4d5e58"
    eid = grade_final(client)
    profiles = dict(integ.directory.profiles)
    monkeypatch.setattr(
        integ,
        "directory",
        StudentDirectoryLive(HttpClient("student-directory", base, StaticBearer("t"), max_retries=0)),
    )
    with requests_mock.Mocker() as m:
        for sid, p in profiles.items():
            m.get(
                f"{base}/internal/v1/users/{sid}",
                json={
                    "userId": sid,
                    "firstName": p.first_name,
                    "lastName": p.last_name,
                    "documentId": p.document,
                    "fileNumber": p.file_number,
                    "email": p.email,
                },
            )
        m.get(f"{base}/internal/v1/users/{rejected}", status_code=400, json={"code": "VALIDATION_ERROR"})
        r = gen_final(client, eid)
    assert r.status_code == 201, r.get_json()
    a = r.get_json()
    assert len(a["rows"]) == 3 and a["warnings"] == [f"PROFILE_MISSING:{rejected}"]
    row = next(x for x in a["rows"] if x["studentId"] == rejected)
    assert row["studentFileNumber"] == "S/D"


def test_snapshots_survive_course_changes(client, seeded, integ):
    eid = grade_final(client)
    a = gen_final(client, eid).get_json()
    d = integ.academic.courses[42]
    integ.academic.courses[42] = dataclasses.replace(d, subject=Subject(15, "DDA2", "Otro nombre"))
    got = client.get(f"/api/v1/actas/{a['id']}", headers=H).get_json()
    assert got["subject"] == "Desarrollo de Aplicaciones II"


def test_outbox_event_exists_iff_acta_committed(client, seeded, db_session):
    eid = grade_final(client)
    gen_final(client, eid)
    gen_final(client, eid)  # 409: must not add another event
    evs = [
        e
        for e in db_session.scalars(select(OutboxEvent)).all()
        if e.event_type == "teacher.acta-generated.v1"
    ]
    assert len(evs) == 1
    d = evs[0].payload["data"]
    assert d["number"] == "2026-001" and d["counts"]["approved"] == 1 and len(d["results"]) == 3


def test_list_and_visibility(client, seeded_with_acta):
    r = client.get("/api/v1/actas", headers=H)
    body = r.get_json()
    assert body["total"] == 1 and body["limit"] == 50 and body["offset"] == 0
    assert "rows" not in body["items"][0] and body["items"][0]["number"] == "2026-001"
    assert client.get("/api/v1/actas?type=CURSADA", headers=H).get_json()["total"] == 0
    assert client.get("/api/v1/actas?courseId=42&status=GENERADA&limit=1", headers=H).get_json()["total"] == 1
    other = as_teacher("7c2f1a90-3d55-4e21-9b8c-0a1f4d6e2b34")
    assert client.get("/api/v1/actas", headers=other).get_json()["total"] == 0
    aid = body["items"][0]["id"]
    assert client.get(f"/api/v1/actas/{aid}", headers=other).status_code == 404
    assert (
        client.post(
            f"/api/v1/actas/{aid}/annulment", headers=other, json={"reason": "Motivo suficiente"}
        ).status_code
        == 404
    )
    assert client.get("/api/v1/actas/999", headers=H).get_json()["code"] == "ACTA_NOT_FOUND"
    assert client.get("/api/v1/actas?limit=500", headers=H).status_code == 400


def test_seeded_acta_blocks_duplicate_final(client, seeded_with_acta):
    eid = exam_id(client, "FINAL")
    r = gen_final(client, eid)
    assert r.status_code == 409 and r.get_json()["code"] == "ACTA_ALREADY_EXISTS"


def _set_course(integ, cid, **course_fields):
    d = integ.academic.courses[cid]
    integ.academic.courses[cid] = dataclasses.replace(
        d, course=dataclasses.replace(d.course, **course_fields)
    )


def test_planificado_course_blocks_acta(client, seeded, integ):
    """AC-1: un curso PLANIFICADO no puede cerrar acta."""
    _set_course(integ, 42, status="PLANIFICADO")
    r = client.post("/api/v1/actas", headers=H, json={"courseId": 42, "type": "CURSADA"})
    assert r.status_code == 409 and r.get_json()["code"] == "ACTA_COURSE_NOT_STARTED"


def test_future_start_blocks_acta(client, seeded, integ):
    """AC-1: un curso EN_CURSO pero con fecha de inicio futura tampoco puede cerrar acta."""
    _set_course(integ, 42, start=dt.date(2027, 1, 1))
    r = client.post("/api/v1/actas", headers=H, json={"courseId": 42, "type": "CURSADA"})
    assert r.status_code == 409 and r.get_json()["code"] == "ACTA_COURSE_NOT_STARTED"


def test_unknown_status_and_no_start_not_blocked(client, seeded, integ):
    """AC-2: estado no determinable (no PLANIFICADO) + start None => no se bloquea (sin regresión)."""
    _set_course(integ, 42, status="DESCONOCIDO", start=None)
    r = client.post("/api/v1/actas", headers=H, json={"courseId": 42, "type": "CURSADA"})
    assert r.status_code != 409 or r.get_json()["code"] != "ACTA_COURSE_NOT_STARTED"


def test_get_acta_on_not_started_course_warns(client, seeded, integ):
    """AC-3: el GET de un acta cerrada sobre un curso que no empezó devuelve el warning ACTA_FUTURE_COURSE."""
    eid = grade_final(client)
    a = gen_final(client, eid).get_json()
    _set_course(integ, 42, status="PLANIFICADO")
    got = client.get(f"/api/v1/actas/{a['id']}", headers=H).get_json()
    assert any(w.startswith("ACTA_FUTURE_COURSE") for w in got["warnings"])


def test_get_acta_on_started_course_no_future_warning(client, seeded, integ):
    """AC-4: el GET de un acta sobre un curso ya iniciado no trae el warning ACTA_FUTURE_COURSE."""
    eid = grade_final(client)
    a = gen_final(client, eid).get_json()
    got = client.get(f"/api/v1/actas/{a['id']}", headers=H).get_json()
    assert not any(w.startswith("ACTA_FUTURE_COURSE") for w in got["warnings"])


def test_rollback_future_acta_then_retry_is_blocked(client, seeded, integ):
    """Rollback: anular el acta a futuro saca el aviso; reintentar el cierre ya no funciona (409)."""
    eid = grade_final(client)
    a = gen_final(client, eid).get_json()
    _set_course(integ, 42, status="PLANIFICADO")
    r = client.post(
        f"/api/v1/actas/{a['id']}/annulment", headers=H, json={"reason": "Cierre a futuro por error"}
    )
    assert r.status_code == 200 and r.get_json()["status"] == "ANULADA"
    got = client.get(f"/api/v1/actas/{a['id']}", headers=H).get_json()
    assert not any(w.startswith("ACTA_FUTURE_COURSE") for w in got["warnings"])
    retry = client.post("/api/v1/actas", headers=H, json={"courseId": 42, "type": "FINAL", "examId": eid})
    assert retry.status_code == 409 and retry.get_json()["code"] == "ACTA_COURSE_NOT_STARTED"


def test_parallel_generation_one_winner(app, seeded):
    c0 = app.test_client()
    eid = grade_final(c0)
    codes: list[int] = []

    def worker():
        codes.append(
            app.test_client()
            .post("/api/v1/actas", headers=H, json={"courseId": 42, "type": "FINAL", "examId": eid})
            .status_code
        )

    threads = [threading.Thread(target=worker) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [201, 409, 409, 409, 409], codes


def test_parallel_numbering_unique_and_gap_free(app, seeded):
    """CURSADA actas for two different courses generated at the same time get distinct, consecutive numbers."""
    h124 = as_teacher("7c2f1a90-3d55-4e21-9b8c-0a1f4d6e2b34")
    c = app.test_client()
    ids = [f"00000000-0000-4000-a000-{100 + i:012d}" for i in range(1, 21)]
    r = c.put(
        "/api/v1/courses/43/attendances/2026-10-12",
        headers=h124,
        json={"records": [{"studentId": s, "status": "PRESENTE"} for s in ids]},
    )
    assert r.status_code == 201, r.get_data(as_text=True)
    numbers: list[str] = []

    def worker(course, headers):
        r = app.test_client().post(
            "/api/v1/actas", headers=headers, json={"courseId": course, "type": "CURSADA"}
        )
        assert r.status_code == 201, r.get_data(as_text=True)
        numbers.append(r.get_json()["number"])

    threads = [
        threading.Thread(target=worker, args=(42, H)),
        threading.Thread(target=worker, args=(43, h124)),
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(numbers) == ["2026-001", "2026-002"]
