---
feature: acta-no-futuro
status: approved
spec: ./spec.md
---

# Plan: Acta sobre un curso que aún no empezó

## Approach
El bloqueo duro se agrega en la sección A (pre-flight, antes de abrir transacción) de
`generate_acta`, reutilizando el `CourseDetail` que ya devuelve `authorize_course(..., fresh=True)`:
no hay red ni consultas extra. La advertencia en lectura se calcula en `get_acta` trayendo el curso
por `get_integrations().academic.get_course(...)` (cacheado) dentro de un `try/except` tolerante.
La condición "no empezó" se factoriza en un helper determinista `_course_not_started(status, start,
reference)` compartido por creación (vs `today_local()`) y lectura (vs `acta.fecha`).

## Decisions
| # | Decision | Alternatives considered | Trade-off |
|---|----------|-------------------------|-----------|
| D1 | "No empezó" = `status == PLANIFICADO` **o** (`start` conocido y `reference < start`) | Solo mirar `status`; solo mirar `start` | Bloquea solo cuando es determinable: evita falsos positivos cuando GA no manda `start` |
| D2 | `warnings` sube de `ActaCreatedDto` a `ActaDto` | Nuevo campo solo en un DTO de GET | Un solo lugar; GET y POST comparten el contrato |
| D3 | Falla de GA en el GET → se omite la advertencia (no rompe la lectura) | Propagar 502 en el GET | Leer el acta es más importante que la advertencia |

## Changes
| Area / module | File / symbol | Change | Serves |
|---------------|---------------|--------|--------|
| Backend | `acta_service.py:_course_not_started` | add | AC-1, AC-2, AC-3, AC-4 |
| Backend | `acta_service.py:generate_acta` (sección A) | modify (bloqueo 409) | AC-1, AC-2 |
| Backend | `acta_service.py:get_acta` + `_future_course_warnings` | modify/add | AC-3, AC-4 |
| Backend | `schemas/actas.py` (`warnings` a `ActaDto`) | modify | AC-3 |
| Frontend | `pages/ActaDetail.jsx` (banner `role="alert"`) | modify | AC-5 |
| Docs | `BACKEND_DESIGN.md` §0.1.2, §11.6, §13.3 | modify | — |

## Data & contracts
- Sin migración de DB. Cambia solo el response DTO: `ActaDto` gana `warnings: list[str] = []`
  (retrocompatible, default vacío). Nuevo código de error `ACTA_COURSE_NOT_STARTED` (409).
- String de advertencia: `"ACTA_FUTURE_COURSE: El curso aún no comenzó; Gestión Académica debe
  invalidar este cierre de acta a futuro."`

## Testing strategy
- Integration (`tests/integration/test_actas.py`): AC-1 (curso 42 a PLANIFICADO → 409), AC-1
  (`start` futuro → 409), AC-2 (status desconocido + `start=None` → no bloquea), AC-3 (GET con curso
  PLANIFICADO → warning), AC-4 (GET curso EN_CURSO → sin warning).
- Todos los tests existentes de actas siguen verdes: los cursos de fixtures son EN_CURSO con `start`
  pasado, así que el bloqueo no se dispara.
- Frontend: `npm run build` (no se agregó test unitario del banner; cubierto por AC-5 manual).

## Risks & rollback
- Riesgo: GA sin `start` en cursos reales. Mitigado por D1 (solo bloquea si es determinable).
- Rollback: revertir el commit; el campo `warnings` por default vacío no rompe clientes.
- TODO(GA): validar que las fechas de asistencia caigan dentro del período del curso (fuera de
  alcance de este cambio).

## Docs impact
- [x] BACKEND_DESIGN.md (§0.1.2, §11.6, §13.3)
- [ ] ARCHITECTURE.md
- [ ] SYSTEM-DESIGN.md
