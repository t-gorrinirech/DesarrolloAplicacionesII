---
feature: acta-anulacion-ventana
status: approved
owner: teacher-service
created: 2026-12-09
---

# Ventana de anulación de actas y reversión en Gestión Académica

## Problem
Hoy el docente puede anular un acta en cualquier momento, aunque Gestión Académica (G9) ya la
tome como firme. Además, al anular, la inscripción en G9 sigue con el resultado del acta: la
anulación no se refleja allá (`ANNUL_REVERTS_ACADEMIC` solo dejaba un log).

## Goals
- Limitar la anulación a `ANNUL_WINDOW_DAYS` (default 3) días desde la generación del acta.
- Avisar al front hasta cuándo se puede anular (`annulableUntil`).
- Con `ANNUL_REVERTS_ACADEMIC=true`, volver la inscripción en G9 al estado previo al acta, sin que
  una falla de G9 impida la anulación.

## Non-goals
- No se guarda el estado previo real de cada inscripción: se infiere por tipo de acta (TODO(GA)).
- No hay flujo para que Gestión Académica revierta un acta firme desde este servicio.
- El GET del acta no recalcula los avisos de la reversión.

## User stories
- Como docente, quiero anular un acta recién cerrada si me equivoqué, y saber cuándo ya no puedo.
- Como Gestión Académica, quiero que un acta firme no la pueda anular el docente.
- Como docente, quiero enterarme si G9 no aceptó revertir la inscripción.

## Acceptance criteria
- **AC-1** Dada un acta generada hace menos de 3 días, cuando se anula, entonces responde 200 con
  `status=ANULADA`. El DTO (detalle y listado) trae `annulableUntil = generatedAt + 3 días`.
- **AC-2** Dada un acta generada hace más de 3 días, cuando se anula, entonces responde 409
  `ACTA_ANNUL_WINDOW_EXPIRED` y el acta sigue `GENERADA`.
- **AC-3** Con `ANNUL_REVERTS_ACADEMIC=true`, al anular se hace, después del commit, un PUT por cada
  alumno que el acta mandó a G9: CURSADA → `CURSANDO`, FINAL → `REGULAR`, `notaFinal=null`,
  `fechaResultado=hoy`. Si todos salen bien, `warnings` queda vacío.
- **AC-4** Con `ANNUL_REVERTS_ACADEMIC=true`, si G9 responde 403/400/5xx o no responde, el acta
  queda `ANULADA`, la respuesta es 200 y `warnings` trae un `ACTA_REVERT_FAILED` por tipo de falla
  (con la cantidad de alumnos y el código). No se lanza excepción. Se loguea `acta_revert_failed`.
- **AC-5** Con `ANNUL_REVERTS_ACADEMIC=false` (default), la anulación no llama a G9.
- **AC-6** En el front, si `annulableUntil` ya pasó y el acta no está anulada, "Anular acta" está
  deshabilitado y se lee "El acta quedó firme. Solo Gestión Académica puede revertirla.". Tras anular,
  un `ACTA_REVERT_FAILED` se muestra en un toast y en el banner de avisos.

## Constraints
- Red fuera de la transacción de escritura; el PUT a G9 nunca se reintenta automáticamente.
- Errores con `code` estable en problem+json.

## Affected areas (from ARCHITECTURE.md)
- backend: `acta_service`, `acta_sync_service`, `schemas/actas`, `config`.
- frontend: `pages/ActaDetail.jsx`, `lib/actaWarnings.js`.

## Open questions
- [ ] TODO(GA): ¿G9 acepta `CURSANDO` para `service=teacher`? Hoy solo REGULAR/LIBRE/APROBADO/DESAPROBADO.
- [ ] TODO(GA): ¿G9 debería exponer el estado previo para no inferirlo?
