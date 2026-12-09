"""Actas: generation, annulment, retrieval (design §10.9, §11.5-11.8)."""

from __future__ import annotations

import datetime as dt
import logging
from decimal import Decimal

from flask import current_app
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.constants import (
    COURSE_CANCELLED_STATUS,
    EVENT_TYPES,
    ActaStatus,
    ActaType,
    ExamStatus,
    Result,
)
from app.errors import BadRequest, Conflict, CourseNotFound, Forbidden, NotFound, UpstreamError
from app.extensions import db
from app.integrations.factory import get_integrations
from app.models import Acta, ActaDetalle, Calificacion, Examen
from app.schemas.actas import (
    ActaCounts,
    ActaCreatedDto,
    ActaCreateRequest,
    ActaDto,
    ActaPage,
    ActaQuery,
    ActaRow,
    ActaSummaryDto,
    ActaSync,
    AnnulRequest,
    SyncResponse,
)
from app.security.course_access import authorize_course, teacher_keys, teacher_name
from app.security.decorators import is_admin
from app.security.principal import Principal
from app.services import acta_sync_service, event_service, rules
from app.services.course_service import attendance_by_student, course_marks, load_roster
from app.time import now_utc, today_local

log = logging.getLogger("app.actas")

COURSE_PLANNED_STATUS = "PLANIFICADO"
# Warning emitted on GET of an acta that was closed on a course that had not started yet.
ACTA_FUTURE_COURSE_WARNING = (
    "ACTA_FUTURE_COURSE: El curso aún no comenzó. Este cierre de acta debe ser invalidado."
)
# Warning en la respuesta de la anulación cuando G9 no aceptó volver la inscripción al estado previo al acta.
ACTA_REVERT_FAILED_WARNING = (
    "ACTA_REVERT_FAILED: Gestión Académica no aceptó revertir el resultado de {count} alumno(s) "
    "(código {code}). La inscripción en Gestión Académica sigue con el resultado del acta."
)


def _course_not_started(status: str, start: dt.date | None, reference: dt.date) -> bool:
    """§11.6: determinable "not started". Unknown status + start None => not blocked (no regression)."""
    return status == COURSE_PLANNED_STATUS or (start is not None and reference < start)


# --- mapping --------------------------------------------------------------------
def _counts(acta: Acta) -> ActaCounts:
    c = {r: 0 for r in Result}
    for d in acta.detalles:
        c[Result(d.resultado)] += 1
    return ActaCounts(
        approved=c[Result.APROBADO],
        failed=c[Result.DESAPROBADO],
        absent=c[Result.AUSENTE],
        regular=c[Result.REGULAR],
        free=c[Result.LIBRE],
    )


def _summary_fields(a: Acta) -> dict:
    return dict(
        id=a.id,
        number=a.numero,
        type=a.tipo,
        status=a.estado,
        course_id=a.curso_id,
        subject_id=a.asignatura_id,
        period_id=a.periodo_id,
        exam_id=a.examen_id,
        subject=a.materia,
        commission=a.comision,
        period=a.periodo,
        teacher_id=a.docente_id,
        teacher_name=a.docente_nombre,
        date=a.fecha,
        notes=a.observaciones,
        generated_at=a.generada_en,
        annulled_at=a.anulada_en,
        annulment_reason=a.motivo_anulacion,
        annulable_until=a.generada_en + _annul_window(),
        sync=ActaSync(ok=a.sync_ok, error=a.sync_error, last_attempt_at=a.sync_en),
        counts=_counts(a),
    )


def _annul_window() -> dt.timedelta:
    return dt.timedelta(days=current_app.extensions["settings"].annul_window_days)


def acta_summary_dto(a: Acta) -> ActaSummaryDto:
    return ActaSummaryDto(**_summary_fields(a))


def acta_dto(a: Acta) -> ActaDto:
    rows = [
        ActaRow(
            order=d.orden,
            student_id=d.alumno_id,
            student_name=d.alumno_nombre,
            student_file_number=d.alumno_legajo,
            grade=d.nota,
            result=Result(d.resultado),
        )
        for d in a.detalles
    ]
    return ActaDto(**_summary_fields(a), rows=rows)


# --- numbering ------------------------------------------------------------------
def next_number(year: int) -> str:
    """§11.5: transaction-scoped advisory lock serialises numbering per year; taken late to keep it short."""
    db.session.execute(text("select pg_advisory_xact_lock(hashtext(:k))"), {"k": f"acta-number-{year}"})
    last = (
        db.session.scalar(
            text(
                "select max(substring(numero from '^[0-9]{4}-([0-9]+)$')::int) from acta where numero like :p"
            ),
            {"p": f"{year}-%"},
        )
        or 0
    )
    return rules.format_acta_number(year, last + 1)


# --- visibility -----------------------------------------------------------------
def _load_acta(principal: Principal, acta_id: int, *, write: bool = False) -> Acta:
    a = db.session.scalar(select(Acta).where(Acta.id == acta_id).options(selectinload(Acta.detalles)))
    if a is None:
        raise NotFound("El acta no existe.", code="ACTA_NOT_FOUND")
    if principal.is_service and not write:
        return a  # allow-listed service module reading (route decorator checked the module)
    owner = a.docente_id in set(teacher_keys(principal))
    if not owner and (write or not is_admin(principal)):
        # 404 (not 403): don't leak the existence of other teachers' actas
        raise NotFound("El acta no existe.", code="ACTA_NOT_FOUND")
    return a


def get_acta(principal: Principal, acta_id: int) -> ActaDto:
    acta = _load_acta(principal, acta_id)
    dto = acta_dto(acta)
    # Anulada = ya se hizo el rollback de nuestro lado: el aviso de "debe ser invalidado" no aplica.
    warnings = [] if acta.estado == ActaStatus.ANULADA else _future_course_warnings(acta.curso_id, acta.fecha)
    if warnings:
        dto = dto.model_copy(update={"warnings": warnings})
    return dto


def _future_course_warnings(course_id: int, acta_date: dt.date) -> list[str]:
    """Advierte si el acta se cerró sobre un curso que aún no había empezado. Una falla de GA no
    rompe la lectura: se omite la advertencia."""
    try:
        course = get_integrations().academic.get_course(course_id).course
    except (UpstreamError, CourseNotFound):
        return []
    if _course_not_started(course.status, course.start, acta_date):
        return [ACTA_FUTURE_COURSE_WARNING]
    return []


def list_actas(principal: Principal, q: ActaQuery) -> ActaPage:
    stmt = select(Acta)
    if not (principal.is_service or is_admin(principal)):
        stmt = stmt.where(Acta.docente_id.in_(teacher_keys(principal)))
    if q.student_id:
        stmt = stmt.where(
            Acta.id.in_(select(ActaDetalle.acta_id).where(ActaDetalle.alumno_id == q.student_id))
        )
    for col, val in (
        (Acta.curso_id, q.course_id),
        (Acta.periodo_id, q.period_id),
        (Acta.tipo, q.type.value if q.type else None),
        (Acta.estado, q.status.value if q.status else None),
    ):
        if val is not None:
            stmt = stmt.where(col == val)
    total = db.session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = db.session.scalars(
        stmt.options(selectinload(Acta.detalles))
        .order_by(Acta.generada_en.desc(), Acta.id.desc())
        .limit(q.limit)
        .offset(q.offset)
    ).all()
    return ActaPage(items=[acta_summary_dto(a) for a in rows], total=total, limit=q.limit, offset=q.offset)


# --- generation -----------------------------------------------------------------
def _existing_valid(course_id: int, tipo: str, exam_id: int | None) -> Acta | None:
    return db.session.scalar(
        select(Acta).where(
            Acta.curso_id == course_id,
            Acta.tipo == tipo,
            Acta.estado == "GENERADA",
            func.coalesce(Acta.examen_id, 0) == (exam_id or 0),
        )
    )


def _already_exists(existing_id: int) -> Conflict:
    return Conflict(
        "Ya existe un acta generada para este curso y tipo.",
        code="ACTA_ALREADY_EXISTS",
        existingActaId=existing_id,
    )


def generate_acta(principal: Principal, body: ActaCreateRequest) -> ActaCreatedDto:
    cfg = current_app.extensions["settings"]

    # A. pre-flight: network allowed, no write transaction open ------------------------
    if body.type == ActaType.FINAL and body.exam_id is None:
        raise BadRequest(
            "examId es obligatorio para un acta FINAL.",
            code="VALIDATION_ERROR",
            errors=[{"field": "examId", "code": "REQUIRED", "message": "Obligatorio para FINAL."}],
        )
    if body.type == ActaType.CURSADA and body.exam_id is not None:
        raise BadRequest(
            "examId no corresponde a un acta CURSADA.",
            code="VALIDATION_ERROR",
            errors=[{"field": "examId", "code": "NOT_ALLOWED", "message": "No permitido en CURSADA."}],
        )
    access = authorize_course(principal, body.course_id, write=True, fresh=True)
    detail = access.detail
    if detail.course.status == COURSE_CANCELLED_STATUS:
        raise Conflict("El curso está cancelado.", code="COURSE_CANCELLED")
    if _course_not_started(detail.course.status, detail.course.start, today_local()):
        raise Conflict(
            "El curso aún no comenzó; no se puede cerrar un acta a futuro.",
            code="ACTA_COURSE_NOT_STARTED",
        )
    roster = load_roster(detail, strict=True)  # directory failure -> 502, nothing persisted
    if not roster.entries:
        raise Conflict("El curso no tiene alumnos inscriptos.", code="NO_STUDENTS")
    warnings = [f"PROFILE_MISSING:{e.student_id}" for e in roster.entries if e.profile is None]
    teacher_id = access.teacher_id
    t_name = teacher_name(principal, teacher_id)

    # B. transaction -------------------------------------------------------------
    existing = _existing_valid(body.course_id, body.type.value, body.exam_id)
    if existing is not None:
        raise _already_exists(existing.id)

    attendance = attendance_by_student(body.course_id)
    rows: list[tuple[str, str, str, Decimal | None, Result]] = []  # id, name, legajo, grade, result
    if body.type == ActaType.FINAL:
        exam = db.session.get(Examen, body.exam_id)
        if exam is None or exam.curso_id != body.course_id:
            raise NotFound("El examen no existe en este curso.", code="EXAM_NOT_FOUND")
        if exam.estado == ExamStatus.CANCELADO:
            raise Conflict("El examen está cancelado.", code="EXAM_CANCELLED")
        if exam.tipo not in cfg.final_exam_types:
            raise Conflict("El examen no es de tipo final.", code="EXAM_NOT_FINAL_TYPE")
        cals = {
            c.alumno_id: c
            for c in db.session.scalars(select(Calificacion).where(Calificacion.examen_id == exam.id))
        }
        numeric = 0
        # Situación SIN asistencia: la regla de asistencia del final la aplica `final_acta_row`
        # (configurable con FINAL_REQUIRES_REGULAR).
        marks = course_marks(body.course_id, exclude_exam_id=exam.id)
        for e in roster.entries:
            cal = cals.get(e.student_id)
            final = rules.Mark(cal.nota, cal.ausente) if cal else None
            if cal is not None and cal.nota is not None:
                numeric += 1
            situation = rules.situation_from_marks(
                [*marks.get(e.student_id, []), *([(exam.tipo, final)] if final else [])],
                final_types=cfg.final_exam_types,
                passing_grade=cfg.passing_grade,
            )
            att = attendance.get(e.student_id)
            grade, res = rules.final_acta_row(
                situation=situation,
                final=final,
                condition=att.condicion if att else None,
                passing_grade=cfg.passing_grade,
                requires_regular=cfg.final_requires_regular,
            )
            rows.append((e.student_id, e.name, e.file_number, grade, res))
        if numeric == 0:
            raise Conflict("No hay calificaciones cargadas para este examen.", code="NO_GRADES")
        exam_id: int | None = exam.id
    else:
        if not attendance:
            raise Conflict("No hay clases con asistencia registrada.", code="NO_ATTENDANCE_RECORDED")
        # Cursada aprobada = asistencia >= 75 % Y P1/P2 efectivos (con recuperatorio) >= nota mínima.
        marks = course_marks(body.course_id)
        for e in roster.entries:
            att = attendance.get(e.student_id)  # no attendance rows => LIBRE
            situation = rules.situation_from_marks(
                marks.get(e.student_id, []), final_types=cfg.final_exam_types, passing_grade=cfg.passing_grade
            )
            res = rules.cursada_result(condition=att.condicion if att else None, situation=situation)
            rows.append((e.student_id, e.name, e.file_number, None, res))
        exam_id = None

    day = today_local()
    try:
        acta = Acta(
            numero=next_number(day.year),
            tipo=body.type.value,
            curso_id=body.course_id,
            asignatura_id=detail.subject.id,
            periodo_id=detail.period.id,
            examen_id=exam_id,
            materia=detail.subject.name,
            comision=detail.course.code,
            periodo=detail.period.label,
            docente_id=teacher_id,
            docente_nombre=t_name,
            fecha=day,
            observaciones=body.notes,
            estado=ActaStatus.GENERADA.value,
            generada_en=now_utc(),  # app clock (testable); the DB default stays as safety net
            sync_ok=0,
            sync_error=0,
        )
        acta.detalles = [
            ActaDetalle(
                orden=i, alumno_id=sid, alumno_nombre=name, alumno_legajo=leg, nota=grade, resultado=res.value
            )
            for i, (sid, name, leg, grade, res) in enumerate(rows, 1)
        ]
        db.session.add(acta)
        db.session.flush()
        counts = _counts(acta)
        event_service.enqueue(
            db.session,
            EVENT_TYPES.acta_generated,
            f"acta/{acta.id}",
            {
                "actaId": acta.id,
                "number": acta.numero,
                "type": acta.tipo,
                "courseId": str(acta.curso_id),  # CORE 04/12: ids de curso como texto en teacher.*
                "examId": acta.examen_id,
                "teacherId": teacher_id,
                "status": "GENERADA",
                "date": day.isoformat(),
                "counts": counts.model_dump(),
                "results": [
                    {"studentId": sid, "grade": float(g) if g is not None else None, "result": res.value}
                    for sid, _n, _l, g, res in rows
                ],
            },
            actor_id=teacher_id,
        )
        db.session.commit()
    except IntegrityError as e:
        db.session.rollback()
        dup = _existing_valid(body.course_id, body.type.value, body.exam_id)
        if dup is not None:
            raise _already_exists(dup.id) from e
        raise

    # C. after commit: publish to GA, then record the outcome in a second short transaction ----
    outcome = acta_sync_service.run_sync(acta.curso_id, acta.fecha, acta_sync_service.targets_for(acta))
    _store_outcome(acta, outcome)
    data = acta_dto(acta).model_dump()
    data["warnings"] = warnings
    return ActaCreatedDto(**data)


def _store_outcome(acta: Acta, outcome: acta_sync_service.SyncOutcome) -> None:
    """Transacción corta, después de la red. Los rechazos de G9 quedan en la fila (plan D13) y siguen
    contando como error en cada intento: el resync no los vuelve a mandar, pero la pantalla los muestra."""
    for detalle in acta.detalles:
        code = outcome.rejected.get(detalle.alumno_id)
        if code:
            detalle.sync_rechazo = code
    # outcome.error ya incluye los rechazados de ESTE intento; se suman los de intentos anteriores.
    previous = sum(1 for d in acta.detalles if d.sync_rechazo and d.alumno_id not in outcome.rejected)
    acta.sync_ok, acta.sync_error, acta.sync_en = outcome.ok, outcome.error + previous, outcome.at
    db.session.commit()
    db.session.refresh(acta)


# --- sync retry & annulment -------------------------------------------------------
def resync_acta(principal: Principal, acta_id: int) -> SyncResponse:
    acta = _load_acta(principal, acta_id, write=True)
    if acta.estado != ActaStatus.GENERADA:
        raise Conflict("El acta está anulada.", code="ACTA_ANNULLED")
    outcome = acta_sync_service.run_sync(acta.curso_id, acta.fecha, acta_sync_service.targets_for(acta))
    _store_outcome(acta, outcome)
    return SyncResponse(sync=ActaSync(ok=acta.sync_ok, error=acta.sync_error, last_attempt_at=acta.sync_en))


def annul_acta(principal: Principal, acta_id: int, body: AnnulRequest) -> ActaDto:
    cfg = current_app.extensions["settings"]
    acta = _load_acta(principal, acta_id, write=True)
    if acta.estado == ActaStatus.ANULADA:
        raise Conflict("El acta ya está anulada.", code="ACTA_ALREADY_ANNULLED")
    now = now_utc()
    if now - acta.generada_en > _annul_window():
        raise Conflict(
            f"El acta quedó firme: pasaron más de {cfg.annul_window_days} días desde su cierre. "
            "Solo Gestión Académica puede revertirla.",
            code="ACTA_ANNUL_WINDOW_EXPIRED",
        )
    # Valores planos antes del commit: la reversión en GA corre después, fuera de la transacción.
    revert = acta_sync_service.revert_targets_for(acta) if cfg.annul_reverts_academic else []
    acta.estado, acta.anulada_en, acta.motivo_anulacion = ActaStatus.ANULADA.value, now, body.reason
    event_service.enqueue(
        db.session,
        EVENT_TYPES.acta_annulled,
        f"acta/{acta.id}",
        {
            "actaId": acta.id,
            "number": acta.numero,
            "courseId": str(acta.curso_id),
            "annulledAt": now.isoformat().replace("+00:00", "Z"),
            "reason": body.reason,
        },
        actor_id=acta.docente_id,
    )
    db.session.commit()
    db.session.refresh(acta)
    dto = acta_dto(acta)

    # Después del commit: volver la inscripción en GA al estado previo al acta (ANNUL_REVERTS_ACADEMIC).
    # Fail-safe: si GA rechaza o no responde, el acta sigue ANULADA y se devuelve un warning por tipo de falla.
    if revert:
        failures = acta_sync_service.run_revert(acta.id, acta.curso_id, today_local(), revert)
        warnings = [
            ACTA_REVERT_FAILED_WARNING.format(count=n, code=code) for code, n in sorted(failures.items())
        ]
        if warnings:
            dto = dto.model_copy(update={"warnings": warnings})
    return dto


_ = Forbidden  # noqa: F841
