---
feature: integracion-trello-ronda3
plan: ./plan.md
---

# Tasks: Integración · ronda 3 de pedidos de Trello (03/12 a 08/12)

<!-- [P] = can run in parallel with siblings. Each task has a verify step. -->
<!-- Convención: en cada tarea el test se escribe PRIMERO (falla) y después el código. Comandos desde la raíz del repo. -->

## Bloque A · Errores y cliente HTTP

- [x] **T1** `AppError.headers` + `UpstreamError(retry_after=)` y el handler copia headers (D15). `HttpClient`: `respect_retry_after_header=False`; 429 → `UpstreamError` 503 `UPSTREAM_RATE_LIMITED` con `Retry-After` (D14). El directorio no envuelve ese código. Tests primero en `tests/contract/test_live_adapters.py` — serves AC-14, AC-15
  - files: `backend/app/errors.py`, `backend/app/integrations/http.py`, `backend/app/integrations/student_directory_live.py`, `backend/tests/contract/test_live_adapters.py`
  - verify: `cd backend && pytest tests/contract/test_live_adapters.py -q`

## Bloque B · Firma del gateway

- [x] **T2** `gateway_hmac.verify/sign` con el formato de CORE (D6), exentos (D7), `GATEWAY_SIGNATURE_INVALID`; `X-User-Id == sub` en `_authenticate` (D8); `ConfigError` sin secreto (D9); sacar el warning viejo de `app/__init__.py`. Tests primero en `tests/unit/test_gateway_hmac.py` (nuevo) y `test_config_principal.py` — serves AC-6..AC-10
  - files: `backend/app/security/gateway_hmac.py`, `backend/app/security/decorators.py`, `backend/app/config.py`, `backend/app/__init__.py`, tests
  - verify: `cd backend && pytest tests/unit/test_gateway_hmac.py tests/unit/test_config_principal.py -q`

## Bloque C · Comedor

- [x] **T3** `DiningReservation` con `end_at`/`title`/monto opcional (D2); `DiningLive` con la ruta interna, params `userId/from/to`, `cursor` hasta 10 páginas (D4), log del `code` de G4 en 401/403 (D5); factory con `ServiceTokenAuth` (D1). Reescribir `tests/integration/test_dining_live.py` primero — serves AC-1..AC-5
  - files: `backend/app/integrations/base.py`, `backend/app/integrations/campus_dining_live.py`, `backend/app/integrations/factory.py`, `backend/tests/integration/test_dining_live.py`
  - after: T1
  - verify: `cd backend && pytest tests/integration/test_dining_live.py -q`

- [x] **T4** `calendar_service`: `end` = `end_at` (o +60 min), `title` de G4, `location` solo si hay sede, `reference` sin monto/moneda si faltan. Test de calendario con reserva sin monto — serves AC-2, AC-3
  - files: `backend/app/services/calendar_service.py`, `backend/app/integrations/campus_mock.py` (si hace falta), tests de calendario
  - after: T3
  - verify: `cd backend && pytest tests/integration -k "calendar or dining" -q`

## Bloque D · "Mis cursos" con 1 pedido (W-53)

- [x] **T5** `AcademicLive`: parcial desde `{docenteId, rol, curso}` (D10, D12), cache mixto (D11), `campus_name`/`room_name` (D13) en base, schema y `course_dto`. Tests primero: 1 sola llamada con 8 cursos y campos de `curso` (AC-11/12); `get_course` pide el detalle y no usa el parcial (AC-13) — serves AC-11, AC-12, AC-13
  - files: `backend/app/integrations/base.py`, `backend/app/integrations/academic_live.py`, `backend/app/schemas/courses.py`, `backend/app/services/course_service.py`, `backend/tests/contract/test_live_adapters.py`
  - verify: `cd backend && pytest tests/contract/test_live_adapters.py tests/integration/test_courses.py -q`

- [x] **T6** [P] mock-core: `/ga/planificacion/docentes/{id}/cursos` con forma G9; ruta `/dining/internal/v1/reservations` (token de servicio, sin lógica docente). Frontend: preferir `campusName`/`roomName` — serves AC-11, AC-12, AC-1
  - files: `mock-core/app/routes_neighbors.py`, `mock-core/tests/test_neighbors.py`, `frontend/src/lib/domain.js`, páginas que usan `campusName`/`courseRoom`
  - after: T5
  - verify: `cd mock-core && pytest -q` · `cd frontend && npm test && npm run build`
  - nota: además `backend/docker-compose.yml` apunta Comedor al mock-core (`DINING_MODE=live`, `DINING_BASE_URL=http://mock-core:8090/dining`), así en local se usa la misma ruta interna que en Railway

## Bloque E · Eventos y Tienda

- [x] **T7** [P] `courseId`/`subjectId` como `str` en `grade_service` y `attendance_service`; comentario en `constants.py`. Test primero sobre el payload encolado — serves AC-16
  - files: `backend/app/services/grade_service.py`, `backend/app/services/attendance_service.py`, `backend/app/constants.py`, tests de eventos
  - verify: `cd backend && pytest tests/integration -k "event or outbox or e2e" -q`

- [x] **T8** [P] Tienda: path `/orders/me`, `STORE_BASE_URL` con prefijo (D16). Test con `BASE=<core>/api/v1/store` — serves AC-17
  - files: `backend/app/integrations/campus_store_live.py`, `backend/tests/integration/test_store_live.py`
  - verify: `cd backend && pytest tests/integration/test_store_live.py -q`

## Bloque F · Docs y cierre

- [ ] **T9** (hecho salvo `backend/.env.example`: el agente no tiene permiso de lectura/escritura sobre `.env*`; queda para el equipo) Docs: `IT_ADMIN`, `test.academica@uade.edu.ar`, ruta de Comedor, firma del gateway, `STORE_BASE_URL` por el gateway, `flask outbox-requeue --failed`, códigos nuevos (§13.3), §0.1, eventos; ARCHITECTURE (`gateway_hmac.py`). `make openapi` si aplica — serves AC-18, AC-19
  - files: `backend/.env.example`, `docs/RAILWAY.md`, `CLAUDE.md`, `backend/docs/BACKEND_DESIGN.md`, `docs/ARCHITECTURE.md`
  - verify: `grep -rn "ADMIN_IT" backend/.env.example docs/RAILWAY.md CLAUDE.md backend/docs/BACKEND_DESIGN.md` vacío

- [x] **T10** Suite completa: `cd backend && make test && make lint` · `cd mock-core && pytest` · `cd frontend && npm test && npm run build`
