---
feature: acta-anulacion-ventana
status: approved
spec: ./spec.md
---

# Plan: Ventana de anulación de actas y reversión en Gestión Académica

## Approach
`annul_acta` valida la ventana antes de tocar el acta. Antes del commit arma la lista de reversión
como valores planos (`revert_targets_for` = los mismos alumnos de `targets_for`, con el estado previo
y sin nota). Después del commit llama a `run_revert`, que comparte con `run_sync` el envío en paralelo
(`_dispatch`) y agrupa las fallas por código. Cada grupo es un warning `ACTA_REVERT_FAILED` en la
respuesta. El front deshabilita el botón con `annulableUntil` y guarda los warnings de la respuesta.

## Decisions
| # | Decision | Alternatives considered | Trade-off |
|---|----------|-------------------------|-----------|
| D1 | Estado previo inferido por tipo (CURSADA → CURSANDO, FINAL → REGULAR) | Guardar el estado de G9 al generar | Sin migración; puede no coincidir con el real (TODO(GA)) |
| D2 | Falla de G9 = warning, no error | Fallar la anulación / revertir la anulación | La anulación local siempre se completa; G9 puede quedar desfasado |
| D3 | Un warning por tipo de falla (code de G9, si no status HTTP, si no nuestro code; `TIMEOUT` si no terminó) | Uno por alumno | Mensaje corto; el detalle por alumno queda en el log |
| D4 | `annulableUntil` en `ActaSummaryDto` | Solo en `ActaDto` | El listado también lo puede usar |
| D5 | Ventana configurable (`ANNUL_WINDOW_DAYS`, ≥ 0) | Fija en código | Se ajusta sin deploy de código |

## Changes
| Area / module | File / symbol | Change | Serves |
|---------------|---------------|--------|--------|
| config | `app/config.py:Settings.annul_window_days` | add | AC-1, AC-2 |
| schemas | `app/schemas/actas.py:ActaSummaryDto.annulable_until` | add | AC-1, AC-6 |
| services | `app/services/acta_service.py:annul_acta` | modify | AC-1..AC-5 |
| services | `app/services/acta_sync_service.py:_dispatch, revert_targets_for, run_revert` | add | AC-3, AC-4 |
| frontend | `src/lib/actaWarnings.js`, `src/pages/ActaDetail.jsx` | add / modify | AC-6 |
| docs | `BACKEND_DESIGN.md` §0.1.2, §10, §13.3; `.env.example`; `docs/RAILWAY.md`; `openapi.json` | modify | — |

## Data & contracts
- Sin migración. Nuevo campo `annulableUntil` (ISO 8601 UTC) en `ActaSummaryDto`/`ActaDto`.
- Nuevo error 409 `ACTA_ANNUL_WINDOW_EXPIRED`; nuevo warning `ACTA_REVERT_FAILED` en la respuesta de la anulación.

## Testing strategy
- Integration: `backend/tests/integration/test_acta_annulment_window.py` (AC-1..AC-5).
- Unit (front): `frontend/src/test/actaWarnings.test.js` (AC-6).

## Risks & rollback
- G9 rechaza `CURSANDO`: se ve como `ACTA_REVERT_FAILED`; poner `ANNUL_REVERTS_ACADEMIC=false` lo apaga.
- Ventana demasiado corta: subir `ANNUL_WINDOW_DAYS`.

## Docs impact
- [ ] ARCHITECTURE.md
- [ ] SYSTEM-DESIGN.md
