"""Domain constants. Event types follow CORE naming `source.entity-action.v1` (see CORE /docs) and must be
registered in CORE's catalog before going live - single edit point."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from types import SimpleNamespace


class AttendanceStatus(StrEnum):
    PRESENTE = "PRESENTE"
    AUSENTE = "AUSENTE"
    JUSTIFICADO = "JUSTIFICADO"


class Condition(StrEnum):
    REGULAR = "REGULAR"
    LIBRE = "LIBRE"


class Modality(StrEnum):
    PRESENCIAL = "PRESENCIAL"
    VIRTUAL = "VIRTUAL"


class ExamStatus(StrEnum):
    PROGRAMADO = "PROGRAMADO"
    CANCELADO = "CANCELADO"


class ExamPhase(StrEnum):
    UPCOMING = "UPCOMING"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"


class ActaType(StrEnum):
    CURSADA = "CURSADA"
    FINAL = "FINAL"


class ActaStatus(StrEnum):
    GENERADA = "GENERADA"
    ANULADA = "ANULADA"


class Result(StrEnum):
    APROBADO = "APROBADO"
    DESAPROBADO = "DESAPROBADO"
    REGULAR = "REGULAR"
    LIBRE = "LIBRE"
    AUSENTE = "AUSENTE"


class AcademicStatus(StrEnum):
    """Situación del alumno en la materia (régimen de Examen Final Obligatorio). Ver `rules.academic_situation`."""

    CURSANDO = "CURSANDO"
    DEBE_RECUPERAR_P1 = "DEBE_RECUPERAR_P1"
    DEBE_RECUPERAR_P2 = "DEBE_RECUPERAR_P2"
    RECURSA = "RECURSA"
    LIBRE = "LIBRE"  # asistencia < umbral: le gana a cualquier estado de notas
    PENDIENTE_FINAL = "PENDIENTE_FINAL"
    FINAL_DESAPROBADO = "FINAL_DESAPROBADO"
    APROBADA = "APROBADA"


class OutboxStatus(StrEnum):
    PENDING = "PENDING"
    SENT = "SENT"
    FAILED = "FAILED"


COURSE_CANCELLED_STATUS = "CANCELADO"
ENROLLMENT_DROPPED_STATUS = "BAJA"

# Defaults; the effective values come from Settings (env).
PASSING_GRADE = Decimal("4.0")
REGULAR_THRESHOLD = Decimal("75.0")

EVENT_TYPES = SimpleNamespace(
    # En el catálogo de CORE (contracts/events/catalog.json): UN evento por alumno.
    # courseId y subjectId van como string ("1024"), igual que los manda G9 (pedido de CORE/G7, ronda 3).
    attendance_recorded="teacher.attendance.recorded.v1",  # data: studentId, classDate, present, status, courseId, subjectId
    exam_result_published="teacher.exam-result.published.v1",  # data: studentId, subjectId, grade (número), result, publishedAt, courseId, examId, examType
    # TODO(CORE): fuera del catálogo; CORE los rechaza con 400. Se guardan en el outbox solo si se agregan a
    # CORE_EVENT_CATALOG (cuando CORE los catalogue).
    exam_created="teacher.exam-created.v1",
    acta_generated="teacher.acta-generated.v1",
    acta_annulled="teacher.acta-annulled.v1",
)
CORE_EVENT_CATALOG = (EVENT_TYPES.attendance_recorded, EVENT_TYPES.exam_result_published)

EXAM_TYPE_CATALOG = [
    {"type": "PARCIAL_1", "name": "Parcial 1", "category": "PARCIAL"},
    {"type": "PARCIAL_2", "name": "Parcial 2", "category": "PARCIAL"},
    # Un solo recuperatorio por cursada: a cada alumno le recupera el parcial que tenga desaprobado/ausente.
    {"type": "RECUPERATORIO", "name": "Recuperatorio", "category": "RECUPERATORIO"},
    {"type": "TP_1", "name": "TP1", "category": "INTEGRADOR"},
    {"type": "TP_2", "name": "TP2", "category": "INTEGRADOR"},
    {"type": "FINAL", "name": "Final", "category": "FINAL"},
]

DEGRADED_HEADER = "X-Degraded"
# Nombre del módulo ante CORE: `source` de los eventos y header X-Service-Name (= claim `service` del token de
# servicio, `sub=service:teacher`). Contrato CORE §2 y §9.1.
SERVICE_NAME = "teacher"
MISSING_FILE_NUMBER = "S/D"
