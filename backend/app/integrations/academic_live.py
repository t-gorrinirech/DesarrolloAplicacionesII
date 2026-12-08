"""Gestión Académica live adapter (design §9.5). Spanish JSON -> internal dataclasses happens ONLY here.

TODO(GA): exact DTO field names are taken from the design/contract hints; `_pick` tolerates variants.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import date, time
from decimal import Decimal
from typing import Any
from urllib.parse import quote

from cachetools import TTLCache

from app.errors import AcademicAccessDenied, CourseNotFound, UpstreamError

from .base import (
    AcademicClient,
    CourseDetail,
    CourseSummary,
    Enrollment,
    ExamTurn,
    Period,
    Prerequisite,
    Schedule,
    Subject,
    TeacherAssignment,
)
from .http import HttpClient, _problem_code

log = logging.getLogger("app.integrations.academic_live")


def _pick(d: dict, *keys: str, default: Any = None) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    return default


def _date(v: Any) -> date | None:
    return date.fromisoformat(str(v)[:10]) if v else None


def _req_date(d: dict, *keys: str) -> date:
    """Mandatory date in a GA payload; a missing one is an upstream contract break (502), not our bug."""
    v = _date(_pick(d, *keys))
    if v is None:
        raise UpstreamError("academic", f"Gestión Académica no envió {keys[0]}.", code="UPSTREAM_REJECTED")
    return v


def _time(v: Any) -> time:
    return time.fromisoformat(str(v)) if v else time(0, 0)


def _dec(v: Any) -> Decimal | None:
    return None if v is None else Decimal(str(v))


def _period(d: dict) -> Period:
    return Period(
        id=int(d["id"]),
        year=int(_pick(d, "anio", "año", "year")),
        number=int(_pick(d, "numero", "cuatrimestre", "number")),
        start=_req_date(d, "fechaInicio", "inicio"),
        end=_req_date(d, "fechaFin", "fin"),
        enroll_from=_date(_pick(d, "inscripcionDesde", "fechaInscripcionDesde")),
        enroll_until=_date(_pick(d, "inscripcionHasta", "fechaInscripcionHasta")),
    )


def _teacher_rows(key: str, body: Any) -> list[int | CourseDetail]:
    """Respuesta de `/docentes/{D}/cursos` (lista o `{items}`).

    Forma de G9 (W-53, CursoDelDocenteRespuestaDto): `{docenteId, rol, curso: CursoDto}` → `CourseDetail` parcial,
    sin pedir el detalle. Forma vieja `{id}` / `{cursoId}` → id (se pide el detalle, como antes).
    """
    rows = body.get("items") if isinstance(body, dict) else body
    if isinstance(rows, list):
        try:
            return [
                _partial(key, r) if isinstance(r.get("curso"), dict) else int(_pick(r, "id", "cursoId"))
                for r in rows
            ]
        except (TypeError, ValueError, AttributeError, KeyError):
            pass
    raise UpstreamError(
        "academic",
        "Gestión Académica devolvió los cursos del docente con un formato inesperado.",
        code="UPSTREAM_REJECTED",
    )


def _partial(key: str, row: dict) -> CourseDetail:
    """Curso de "Mis cursos" armado SOLO con `curso` (plan D10): sin padrón ni lista completa de docentes.

    Nunca entra en el cache de detalle: abrir el curso (padrón, acta, asistencia) sigue pidiendo el detalle (AC-13).
    """
    c = row["curso"]
    raw_subj, raw_per = c.get("asignatura"), c.get("periodo")
    subj: dict = raw_subj if isinstance(raw_subj, dict) else {"nombre": raw_subj} if raw_subj else {}
    per: dict = raw_per if isinstance(raw_per, dict) else {}
    summary = _summary(
        {
            **c,
            "id": _pick(c, "id", "cursoId"),
            "asignaturaId": _pick(c, "asignaturaId", default=subj.get("id")),
            "periodoId": _pick(c, "periodoId", default=per.get("id")),
        }
    )
    if per and _pick(per, "fechaInicio", "inicio") and _pick(per, "fechaFin", "fin"):
        period = _period({**per, "id": _pick(per, "id", default=summary.period_id)})
    else:  # G9 puede abreviar el período (plan D12): mismo default que `_detail`
        period = Period(
            summary.period_id,
            int(_pick(per, "anio", "año", "year", default=0)),
            int(_pick(per, "numero", "cuatrimestre", "number", default=0)),
            date.min,
            date.min,
        )
    return CourseDetail(
        course=summary,
        subject=Subject(
            int(_pick(subj, "id", default=summary.subject_id)),
            str(_pick(subj, "codigo", default="")),
            str(_pick(subj, "nombre", default="")),
        ),
        period=period,
        teachers=[
            TeacherAssignment(
                0, str(_pick(row, "docenteId", default=key)), str(_pick(row, "rol", default="TITULAR"))
            )
        ],
        schedule=_schedule({}, c),
    )


def _summary(d: dict) -> CourseSummary:
    return CourseSummary(
        id=int(d["id"]),
        code=str(_pick(d, "codigo", "comision", default="")),
        subject_id=int(_pick(d, "asignaturaId", default=(d.get("asignatura") or {}).get("id", 0))),
        period_id=int(_pick(d, "periodoId", default=(d.get("periodo") or {}).get("id", 0))),
        campus_id=_pick(d, "sedeId"),
        modality=str(_pick(d, "modalidad", default="PRESENCIAL")),
        status=str(_pick(d, "estado", default="EN_CURSO")),
        max_seats=int(_pick(d, "cupoMaximo", "cupo", default=0)),
        start=_date(_pick(d, "fechaInicio")),
        end=_date(_pick(d, "fechaFin")),
        active_enrolled=int(_pick(d, "inscriptosActivos", "inscriptos", default=0)),
        campus_name=_str_or_none(_pick(d, "sedeNombre")),
    )


def _str_or_none(v: Any) -> str | None:
    return str(v) if v is not None and str(v).strip() else None


def _schedule(data: dict, curso: dict) -> list[Schedule]:
    """M9 manda el horario PLANO en `curso` (diaSemana, horaInicio, horaFin, aulaId): un curso = una franja.
    Se acepta también una colección `horarios[]` por si GA la agrega."""
    rows = data.get("horarios") or curso.get("horarios")
    if not rows and _pick(curso, "diaSemana", "dia"):
        rows = [{"id": 0, **curso}]
    return [
        Schedule(
            int(h.get("id") or 0),
            _pick(h, "aulaId"),
            str(_pick(h, "diaSemana", "dia", default="")),
            _time(_pick(h, "horaInicio")),
            _time(_pick(h, "horaFin")),
            _str_or_none(_pick(h, "aulaNombre")),
        )
        for h in rows or []
    ]


def _prerequisite_rows(subject_id: int, body: Any) -> list[Prerequisite]:
    """M9: {asignaturaId, condiciones: [{tipo, materiasCorrelativas: [{asignaturaId|id, ...}]}]}.
    Se acepta también la lista plana [{asignaturaRequeridaId, tipo}] (formato anterior / mock)."""
    if isinstance(body, dict):
        out: list[Prerequisite] = []
        for cond in body.get("condiciones") or []:
            kind = str(_pick(cond, "tipo", "condicion", default="REGULAR"))
            for m in cond.get("materiasCorrelativas") or []:
                m = m if isinstance(m, dict) else {"asignaturaId": m}
                required = _pick(m, "asignaturaId", "materiaId", "id")
                if required is not None:
                    out.append(Prerequisite(0, subject_id, int(required), kind))
        return out
    return [
        Prerequisite(
            int(r.get("id", 0)),
            subject_id,
            int(_pick(r, "asignaturaRequeridaId", "correlativaId", "prerequisiteId")),
            str(_pick(r, "tipo", "kind", default="REGULAR")),
        )
        for r in body or []
    ]


class AcademicLive(AcademicClient):
    def __init__(
        self,
        http: HttpClient,
        *,
        cache_ttl: int = 60,
        fanout_concurrency: int = 6,
    ):
        self.http = http
        self.fanout = max(1, fanout_concurrency)
        self._cache: TTLCache = TTLCache(maxsize=512, ttl=cache_ttl)
        # docente→cursos por (docenteId, periodId): "Mis cursos", calendario, /me y exámenes lo comparten (D3)
        self._teacher_cache: TTLCache = TTLCache(maxsize=256, ttl=cache_ttl)
        self._lock = threading.Lock()

    # -- helpers -------------------------------------------------------------
    def _get_json(self, path: str, *, params: dict | None = None, template: str | None = None) -> Any:
        resp = self.http.request("GET", path, params=params, template=template)
        if resp.status_code == 404:
            return None
        if resp.status_code == 403:  # G9 rechaza nuestro token de servicio: configuración (plan D8)
            raise AcademicAccessDenied(upstream_code=_problem_code(resp))
        if resp.status_code >= 400:
            raise self.http.rejected(resp)
        return resp.json()

    # -- reads ---------------------------------------------------------------
    def list_periods(self) -> list[Period]:
        return [_period(p) for p in self._get_json("/planificacion/periodos") or []]

    def list_exam_turns(self) -> list[ExamTurn]:
        out = []
        for t in self._get_json("/planificacion/turnos-examen") or []:
            out.append(
                ExamTurn(
                    id=int(t["id"]),
                    name=str(_pick(t, "nombre", "titulo", default="")),
                    start=_req_date(t, "fechaInicio"),
                    end=_req_date(t, "fechaFin"),
                    enroll_from=_req_date(t, "inscripcionDesde", "fechaInscripcionDesde"),
                    enroll_until=_req_date(t, "inscripcionHasta", "fechaInscripcionHasta"),
                )
            )
        return out

    def list_courses(self, period_id: int | None = None) -> list[CourseSummary]:
        params = {"periodoId": period_id} if period_id is not None else None
        return [_summary(c) for c in self._get_json("/planificacion/cursos", params=params) or []]

    def get_course(self, course_id: int, *, fresh: bool = False) -> CourseDetail:
        if not fresh:
            with self._lock:
                hit = self._cache.get(course_id)
            if hit is not None:
                return hit
        data = self._get_json(
            f"/planificacion/cursos/{int(course_id)}", template="/planificacion/cursos/{id}"
        )
        if data is None:
            raise CourseNotFound(course_id)
        detail = self._detail(data)
        with self._lock:
            self._cache[course_id] = detail
        return detail

    def _detail(self, data: dict) -> CourseDetail:
        c = data.get("curso") or data
        subj = c.get("asignatura") or {}
        per = c.get("periodo") or {}
        summary = _summary(
            {
                **c,
                "asignaturaId": _pick(c, "asignaturaId", default=subj.get("id")),
                "periodoId": _pick(c, "periodoId", default=per.get("id")),
            }
        )
        enrollments = [
            Enrollment(
                id=int(e.get("id", 0)),
                student_id=str(_pick(e, "alumnoId", "studentId")),
                enrolled_on=_date(_pick(e, "fechaInscripcion")),
                status=str(_pick(e, "estado", default="CURSANDO")),
                final_grade=_dec(e.get("notaFinal")),
                result_date=_date(e.get("fechaResultado")),
            )
            for e in data.get("inscripciones") or []
        ]
        return CourseDetail(
            course=CourseSummary(
                **{
                    **summary.__dict__,
                    "active_enrolled": sum(1 for e in enrollments if e.status != "BAJA")
                    or summary.active_enrolled,
                }
            ),
            subject=Subject(
                int(subj.get("id", summary.subject_id)),
                str(_pick(subj, "codigo", default="")),
                str(_pick(subj, "nombre", default="")),
            ),
            period=_period(per)
            if per
            else Period(summary.period_id, 0, 0, date.min, date.min, date.min, date.min),
            teachers=[
                TeacherAssignment(
                    int(t.get("id", 0)),
                    str(_pick(t, "docenteId", "teacherId")),
                    str(_pick(t, "rol", "role", default="TITULAR")),
                )
                for t in data.get("docentes") or []
            ],
            enrollments=enrollments,
            schedule=_schedule(data, c),
        )

    def list_courses_for_teacher(
        self, teacher_keys: set[str], period_id: int | None = None
    ) -> list[CourseDetail]:
        """Una llamada a `/docentes/{D}/cursos` por key (W-53): con la forma de G9 alcanza, sin pedir detalles.

        Si G9 manda solo ids, se pide el detalle de cada uno. Si la ruta da 404, plan B: fan-out de antes (D2).
        """
        found: dict[int, CourseDetail] = {}
        for key in sorted(teacher_keys):
            for d in self._teacher_courses(key, period_id):
                found.setdefault(d.course.id, d)
        return list(found.values())

    def _teacher_courses(self, key: str, period_id: int | None) -> list[CourseDetail]:
        # Se cachean parciales (forma de G9) e ids (forma vieja / plan B). Los parciales NUNCA van a self._cache
        # (detalle completo); los ids se resuelven con self._cache, que el PUT de un resultado invalida (D11).
        with self._lock:
            entries = self._teacher_cache.get((key, period_id))
        if entries is None:
            entries = self._fetch_teacher_courses(key, period_id)
            with self._lock:
                self._teacher_cache[(key, period_id)] = entries
        # El detalle puede venir fresco (el PUT lo invalidó): se vuelve a filtrar por docente (D4).
        return self._own(key, self._resolve(entries))

    def _fetch_teacher_courses(self, key: str, period_id: int | None) -> list[int | CourseDetail]:
        params = {"periodoId": period_id} if period_id is not None else None
        resp = self.http.request(
            "GET",
            f"/planificacion/docentes/{quote(key, safe='')}/cursos",
            params=params,
            template="/planificacion/docentes/{docenteId}/cursos",
        )
        if resp.status_code == 404:
            # Plan B (D2): G9 sin la ruta desplegada. Un docente sin cursos es 200 [] y no llega acá.
            log.warning("ga_teacher_courses_route_missing", extra={"periodId": period_id})
            return [d.course.id for d in self._fanout({key}, period_id)]
        if resp.status_code == 403:
            raise AcademicAccessDenied(upstream_code=_problem_code(resp))
        if resp.status_code >= 400:
            raise self.http.rejected(resp)
        try:
            body = resp.json()
        except ValueError:  # 200 que no es JSON (p. ej. HTML de un proxy): _teacher_rows lo rechaza
            body = None
        return _teacher_rows(key, body)

    def _resolve(self, entries: list[int | CourseDetail]) -> list[CourseDetail]:
        """Parciales tal cual; ids → detalle (en paralelo, con cache). Mantiene el orden de G9."""
        ids = [e for e in entries if isinstance(e, int)]
        details = {d.course.id: d for d in self._details(ids)}
        out: list[CourseDetail] = []
        for e in entries:
            if isinstance(e, CourseDetail):
                out.append(e)
            elif e in details:
                out.append(details[e])
        return out

    @staticmethod
    def _own(key: str, details: list[CourseDetail]) -> list[CourseDetail]:
        """Filtro local igual que authorize_course (D4): nunca listar un curso que después da 403."""
        mine = [d for d in details if any(t.teacher_id == key for t in d.teachers)]
        if len(mine) != len(details):
            log.warning(
                "ga_teacher_course_mismatch",
                extra={"courseIds": [d.course.id for d in details if d not in mine]},
            )
        return mine

    def _fanout(self, teacher_keys: set[str], period_id: int | None) -> list[CourseDetail]:
        details = self._details([s.id for s in self.list_courses(period_id)])
        return [d for d in details if any(t.teacher_id in teacher_keys for t in d.teachers)]

    def _details(self, course_ids: list[int]) -> list[CourseDetail]:
        if not course_ids:
            return []
        with ThreadPoolExecutor(self.fanout) as pool:
            # copy_context: cada hilo ve el request actual (X-Correlation-Id del request en los logs y en G9)
            futures = [pool.submit(copy_context().run, self._visible_course, cid) for cid in course_ids]
            results = [f.result() for f in futures]
        denied = [r for r in results if isinstance(r, UpstreamError)]
        if len(denied) == len(results):
            # 403 en TODOS los detalles: no es un curso suelto, GA rechaza nuestro token (T5, plan D8)
            raise AcademicAccessDenied(upstream_code=denied[0].upstream_code)
        return [r for r in results if isinstance(r, CourseDetail)]

    def _visible_course(self, course_id: int) -> CourseDetail | UpstreamError | None:
        """Un curso que GA no deja ver (403) o que ya no existe (404) se saltea: no corta el listado (AC-3).

        El 403 se devuelve (no se lanza) para que `_details` distinga "todos denegados" de "algunos".
        """
        try:
            return self.get_course(course_id)
        except CourseNotFound:
            return None
        except UpstreamError as e:
            if e.upstream_status == 403:
                return e
            raise

    def list_prerequisites(self, subject_id: int) -> list[Prerequisite]:
        body = self._get_json(
            f"/academica/asignaturas/{int(subject_id)}/correlatividades",
            template="/academica/asignaturas/{id}/correlatividades",
        )
        try:
            return _prerequisite_rows(int(subject_id), body)
        except (TypeError, ValueError, AttributeError) as e:
            raise UpstreamError(
                "academic",
                "Gestión Académica devolvió correlatividades con un formato inesperado.",
                code="UPSTREAM_REJECTED",
            ) from e

    # -- writes --------------------------------------------------------------
    def update_enrollment_result(
        self, course_id: int, student_id: str, *, status: str, final_grade: Decimal | None, result_date: date
    ) -> None:
        path = f"/planificacion/cursos/{int(course_id)}/inscripciones/{quote(student_id, safe='')}"
        body = {
            "estado": status,
            "notaFinal": float(final_grade) if final_grade is not None else None,
            "fechaResultado": result_date.isoformat(),
        }
        resp = self.http.request(
            "PUT", path, json=body, template="/planificacion/cursos/{id}/inscripciones/{alumnoId}"
        )
        if resp.status_code == 403:
            raise AcademicAccessDenied(upstream_code=_problem_code(resp))
        if resp.status_code >= 400:
            raise UpstreamError(
                "academic",
                f"GA rechazó la actualización de {student_id}.",
                code="UPSTREAM_REJECTED",
                upstream_status=resp.status_code,
                upstream_code=_problem_code(resp),  # p. ej. BUSINESS_RULE_VIOLATION (plan D13)
            )
        with self._lock:
            self._cache.pop(course_id, None)
            # Los parciales de "Mis cursos" traen inscriptosActivos: también quedan viejos (D11).
            self._teacher_cache.clear()
