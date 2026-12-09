---
feature: acta-no-futuro
status: approved
owner: teacher-service
created: 2026-12-08
---

# Acta sobre un curso que aún no empezó

## Problem
Un docente puede cerrar un acta (registro académico oficial) sobre un curso que todavía no
comenzó (estado `PLANIFICADO` o con fecha de inicio futura). Eso produce un documento oficial a
futuro, que no debería existir. Además ya pueden existir actas así cerradas antes de este cambio.

## Goals
- Impedir la creación de actas sobre cursos no iniciados.
- Marcar las actas ya cerradas sobre cursos no iniciados para que Gestión Académica las invalide.

## Non-goals
- No se valida que las asistencias caigan dentro del período del curso (fuera de alcance; TODO(GA)).
- No se modifica ni se borra automáticamente ninguna acta existente.

## User stories
- Como docente, quiero que el sistema rechace cerrar un acta de un curso que no empezó, para no
  emitir un documento oficial inválido.
- Como Gestión Académica, quiero ver una advertencia en las actas cerradas a futuro, para poder
  invalidarlas.

## Acceptance criteria
- **AC-1** Dado un curso no iniciado (`status == PLANIFICADO` o `today < start`), cuando se hace
  `POST /actas`, entonces responde 409 con `code = ACTA_COURSE_NOT_STARTED`.
- **AC-2** Dado un curso cuyo estado no es `PLANIFICADO` y cuyo `start` es `null` (no determinable),
  cuando se hace `POST /actas`, entonces NO se bloquea (sin regresión sobre cursos EN_CURSO o con
  `start` desconocido).
- **AC-3** Dado un acta cerrada sobre un curso no iniciado (respecto de `acta.fecha`), cuando se hace
  `GET /actas/{id}`, entonces `warnings` contiene una entrada que empieza con `ACTA_FUTURE_COURSE`.
- **AC-4** Dado un acta sobre un curso ya iniciado, cuando se hace `GET /actas/{id}`, entonces
  `warnings` NO contiene ninguna entrada `ACTA_FUTURE_COURSE`.
- **AC-5** El frontend muestra un banner visible (`role="alert"`) cuando `acta.warnings` incluye una
  entrada `ACTA_FUTURE_COURSE`, con el texto humano de la advertencia.

## Constraints
- Reglas de capas: routes finas, lógica en services, nada de ORM fuera del service.
- Nunca `datetime.now()`/`date.today()`: usar `app/time.py` (`today_local`).
- Red fuera de transacciones de escritura; el chequeo de creación usa el `detail` ya traído por
  `authorize_course(..., fresh=True)`.
- Una falla de GA en el GET no debe romper la lectura del acta.

## Affected areas (from ARCHITECTURE.md)
- Backend: `app/services/acta_service.py`, `app/schemas/actas.py`.
- Frontend: `src/pages/ActaDetail.jsx`.

## Open questions
- [ ] Confirmar con GA el flujo de invalidación de actas cerradas a futuro.
