"""Vecinos simulados por HTTP: Gestión Académica, Backoffice (directorio de usuarios) y Comedor (ruta interna).

El teacher-service los consume con sus adaptadores *live* (los mismos que usará contra los módulos reales),
así que los problemas de contrato aparecen ahora y no el día de la integración.

  Gestión Académica: /ga/planificacion/...  /ga/academica/...   (ACADEMIC_BASE_URL = <mock-core>/ga)
  Backoffice:        /backoffice/internal/v1/users/{userId}       (STUDENT_DIRECTORY_BASE_URL = <mock-core>/backoffice)
  Comedor (M4):      /dining/internal/v1/reservations?userId&from&to (DINING_BASE_URL = <mock-core>/dining)

Ambos exigen un token de servicio de este CORE simulado (claim `service`). Como G9 real detrás del gateway
de CORE, /ga se llama con el token de servicio del teacher-service (no con el JWT del docente) y responde
como G9: sin token o token inválido → 401 `UNAUTHORIZED`; token de usuario o de otro módulo → 403 `FORBIDDEN`.
"Mis cursos" del docente: GET /ga/planificacion/docentes/{docenteId}/cursos[?periodoId=P] → como G9 (04/12):
[{docenteId, rol, curso: CursoDto}], con el horario plano y asignatura/período dentro de `curso`.
El estado de las inscripciones vive en memoria: un reinicio del mock-core vuelve a los datos de ejemplo.
"""

from __future__ import annotations

import copy
import threading
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import wraps
from types import ModuleType

from flask import Blueprint, current_app, jsonify, request

from .auth import _authenticate, require_service_token
from .ecosystem import fixtures, fixtures_demo
from .ecosystem.base import CourseDetail, Enrollment, Period
from .errors import BadRequest, Forbidden, NotFound, Unauthorized


def neighbors_auth(fn):
    """Token de servicio de este mock-core, salvo NEIGHBORS_AUTH=none (GA/Backoffice abiertos)."""
    guarded = require_service_token(fn)

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if current_app.extensions["settings"].neighbors_auth == "none":
            return fn(*args, **kwargs)
        return guarded(*args, **kwargs)

    return wrapper


def ga_auth(fn):
    """Como G9: solo el token de servicio del teacher-service, con sus códigos (salvo NEIGHBORS_AUTH=none)."""

    @wraps(fn)
    def wrapper(*args, **kwargs):
        if current_app.extensions["settings"].neighbors_auth == "none":
            return fn(*args, **kwargs)
        try:
            principal = _authenticate()
        except Unauthorized as e:
            raise Unauthorized(e.detail, code="UNAUTHORIZED") from e
        if not principal.is_service:
            raise Forbidden("Solo disponible para tokens de servicio.", code="FORBIDDEN")
        if principal.service != "teacher":
            raise Forbidden(
                f"El módulo {principal.service} no tiene acceso a Gestión Académica.", code="FORBIDDEN"
            )
        return fn(*args, **kwargs)

    return wrapper


ga = Blueprint("ga", __name__, url_prefix="/ga")
backoffice = Blueprint("backoffice", __name__, url_prefix="/backoffice")
dining = Blueprint("dining", __name__, url_prefix="/dining")


def dataset(name: str) -> ModuleType:
    return fixtures_demo if name == "demo" else fixtures


class GaState:
    """Cursos de Gestión Académica en memoria (se modifican con PUT .../inscripciones/{alumnoId})."""

    def __init__(self, data: ModuleType):
        self.courses: dict[int, CourseDetail] = {c.course.id: copy.copy(c) for c in data.ALL_COURSES}
        self.periods = list(data.PERIODS)
        self.turns = list(data.EXAM_TURNS)
        self.prerequisites = list(data.PREREQS_15)
        self.profiles = dict(data.PROFILES)
        self.lock = threading.Lock()


def state() -> GaState:
    return current_app.extensions["ga_state"]


# ── serialización: dataclasses internas -> JSON en español de GA ─────────────────────────────
def _d(v: date | None) -> str | None:
    return v.isoformat() if v else None


def period_json(p: Period) -> dict:
    return {
        "id": p.id,
        "anio": p.year,
        "numero": p.number,
        "fechaInicio": _d(p.start),
        "fechaFin": _d(p.end),
        "inscripcionDesde": _d(p.enroll_from),
        "inscripcionHasta": _d(p.enroll_until),
    }


def course_summary_json(d: CourseDetail) -> dict:
    c = d.course
    return {
        "id": c.id,
        "codigo": c.code,
        "asignaturaId": c.subject_id,
        "periodoId": c.period_id,
        "sedeId": c.campus_id,
        "modalidad": c.modality,
        "estado": c.status,
        "cupoMaximo": c.max_seats,
        "fechaInicio": _d(c.start),
        "fechaFin": _d(c.end),
        "inscriptosActivos": sum(1 for e in d.enrollments if e.status != "BAJA"),
    }


def _flat_schedule(d: CourseDetail) -> dict:
    """M9 manda UNA franja plana dentro de `curso` (diaSemana, horaInicio, horaFin, aulaId), sin `horarios[]`."""
    if not d.schedule:
        return {}
    h = d.schedule[0]
    return {
        "diaSemana": h.weekday,
        "horaInicio": h.start.isoformat(timespec="minutes"),
        "horaFin": h.end.isoformat(timespec="minutes"),
        "aulaId": h.room_id,
    }


def course_json(d: CourseDetail) -> dict:
    """`curso` de M9 (CursoDto): resumen + asignatura + período + horario plano."""
    return {
        **course_summary_json(d),
        "asignatura": {"id": d.subject.id, "codigo": d.subject.code, "nombre": d.subject.name},
        "periodo": period_json(d.period),
        **_flat_schedule(d),
    }


def course_detail_json(d: CourseDetail) -> dict:
    return {
        "curso": course_json(d),
        "docentes": [{"id": t.id, "docenteId": t.teacher_id, "rol": t.role} for t in d.teachers],
        "inscripciones": [
            {
                "id": e.id,
                "alumnoId": e.student_id,
                "fechaInscripcion": _d(e.enrolled_on),
                "estado": e.status,
                "notaFinal": float(e.final_grade) if e.final_grade is not None else None,
                "fechaResultado": _d(e.result_date),
            }
            for e in d.enrollments
        ],
    }


# ── Gestión Académica ───────────────────────────────────────────────────────────────────────
@ga.get("/planificacion/periodos")
@ga_auth
def periods():
    return jsonify([period_json(p) for p in state().periods])


@ga.get("/planificacion/turnos-examen")
@ga_auth
def exam_turns():
    return jsonify(
        [
            {
                "id": t.id,
                "nombre": t.name,
                "fechaInicio": _d(t.start),
                "fechaFin": _d(t.end),
                "inscripcionDesde": _d(t.enroll_from),
                "inscripcionHasta": _d(t.enroll_until),
            }
            for t in state().turns
        ]
    )


@ga.get("/planificacion/cursos")
@ga_auth
def courses():
    period = request.args.get("periodoId", type=int)
    teacher = request.args.get("docenteId")
    out = [
        c
        for c in state().courses.values()
        if (period is None or c.course.period_id == period)
        and (teacher is None or any(t.teacher_id == teacher for t in c.teachers))
    ]
    return jsonify([course_summary_json(c) for c in out])


@ga.get("/planificacion/docentes/<string:docente_id>/cursos")
@ga_auth
def teacher_courses(docente_id: str):
    period = request.args.get("periodoId", type=int)
    out = []
    for c in state().courses.values():
        if period is not None and c.course.period_id != period:
            continue
        for t in c.teachers:
            if t.teacher_id == docente_id:
                out.append({"docenteId": docente_id, "rol": t.role, "curso": course_json(c)})
                break
    return jsonify(out)


@ga.get("/planificacion/cursos/<int:course_id>")
@ga_auth
def course(course_id: int):
    c = state().courses.get(course_id)
    if c is None:
        raise NotFound("El curso no existe.", code="COURSE_NOT_FOUND")
    return jsonify(course_detail_json(c))


@ga.get("/academica/asignaturas/<int:subject_id>/correlatividades")
@ga_auth
def prerequisites(subject_id: int):
    """Forma de M9: {asignaturaId, condiciones: [{tipo, materiasCorrelativas: [{asignaturaId}]}]}."""
    by_kind: dict[str, list[dict]] = {}
    for p in state().prerequisites:
        if p.subject_id == subject_id:
            by_kind.setdefault(p.kind, []).append({"asignaturaId": p.prerequisite_id})
    return jsonify(
        {
            "asignaturaId": subject_id,
            "condiciones": [{"tipo": k, "materiasCorrelativas": v} for k, v in by_kind.items()],
        }
    )


@ga.put("/planificacion/cursos/<int:course_id>/inscripciones/<string:student_id>")
@ga_auth
def update_enrollment(course_id: int, student_id: str):
    body = request.get_json(silent=True) or {}
    status = body.get("estado")
    if not isinstance(status, str) or not status.strip():
        raise BadRequest("estado es obligatorio.", code="VALIDATION_ERROR")
    grade = body.get("notaFinal")
    if status in ("APROBADO", "DESAPROBADO") and grade is None:
        # igual que M9 (CursoServicio): APROBADO/DESAPROBADO exigen nota
        raise BadRequest(f"{status} requiere notaFinal.", code="BUSINESS_RULE_VIOLATION")
    try:
        result_date = date.fromisoformat(str(body.get("fechaResultado")))
    except ValueError:
        raise BadRequest("fechaResultado debe ser YYYY-MM-DD.", code="VALIDATION_ERROR") from None
    st = state()
    with st.lock:
        c = st.courses.get(course_id)
        if c is None:
            raise NotFound("El curso no existe.", code="COURSE_NOT_FOUND")
        found = False
        enrollments: list[Enrollment] = []
        for e in c.enrollments:
            if e.student_id == student_id:
                found = True
                e = replace(
                    e,
                    status=status,
                    final_grade=None if grade is None else Decimal(str(grade)),
                    result_date=result_date,
                )
            enrollments.append(e)
        if not found:
            raise NotFound("El alumno no está inscripto en el curso.", code="ENROLLMENT_NOT_FOUND")
        st.courses[course_id] = replace(c, enrollments=enrollments)
    return jsonify({"cursoId": course_id, "alumnoId": student_id, "estado": status}), 200


# ── Backoffice: directorio de usuarios ─────────────────────────────────────────────────────
@backoffice.get("/internal/v1/users/<string:user_id>")  # Backoffice real: la ruta que acepta tokens de servicio
@neighbors_auth
def user(user_id: str):
    p = state().profiles.get(user_id)
    if p is None:
        raise NotFound("El usuario no existe.", code="USER_NOT_FOUND")
    return jsonify(
        {
            "userId": p.student_id,
            "email": p.email,
            "firstName": p.first_name,
            "lastName": p.last_name,
            "documentId": p.document,
            "fileNumber": p.file_number,
            "status": "ACTIVE",
        }
    )


# ── Comedor (M4): ruta interna para el backend de los portales ─────────────────────────────
# Forma del swagger de M4 (tag Integracion): {items: [CalendarEntry], nextCursor}. UTC; las canceladas no se listan.
# Datos de ejemplo fijos por usuario (solo forma; la lógica de reservas vive en Comedor).
DINING_SAMPLE: dict[str, list[dict]] = {
    "5f0a8e21-4c7b-4d19-9a3e-61b2c8d7f034": [  # maria.gomez
        {"id": "58df9fe3-4883-4dca-9d9f-4770c81543cf", "start": "2026-10-27T16:00:00Z", "status": "ATTENDED"},
        {"id": "6a1c2e44-0d55-4f1f-8a6b-1f2a3b4c5d6e", "start": "2026-11-03T16:00:00Z", "status": "ATTENDED"},
        {"id": "9d7a0c1e-5b2f-4e8a-9c3d-2f1e0a9b8c7d", "start": "2026-12-15T15:00:00Z", "status": "RESERVED"},
    ],
}


def _calendar_entry(r: dict) -> dict:
    start = datetime.fromisoformat(r["start"].replace("Z", "+00:00"))
    return {
        "id": r["id"],
        "type": "DINING_RESERVATION",
        "title": "Comedor - Sede Monserrat",
        "siteId": "b3f6a1d2-0c4e-4f5a-9b8c-7d6e5f4a3b21",
        "startAt": start.isoformat().replace("+00:00", "Z"),
        "endAt": (start + timedelta(minutes=45)).isoformat().replace("+00:00", "Z"),
        "status": r["status"],
    }


@dining.get("/internal/v1/reservations")
@neighbors_auth
def dining_reservations():
    user_id = request.args.get("userId", "")
    if not user_id:
        raise BadRequest("userId es obligatorio.", code="VALIDATION_ERROR")
    try:
        start = date.fromisoformat(request.args.get("from") or "0001-01-01")
        end = date.fromisoformat(request.args.get("to") or "9999-12-31")
    except ValueError:
        raise BadRequest("from/to deben ser YYYY-MM-DD.", code="VALIDATION_ERROR") from None
    items = [
        _calendar_entry(r)
        for r in DINING_SAMPLE.get(user_id, [])
        if start <= date.fromisoformat(r["start"][:10]) <= end
    ]
    return jsonify({"items": items, "nextCursor": None})
