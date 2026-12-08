---
feature: integracion-trello-ronda3
status: approved   # draft | approved
spec: ./spec.md
---

# Plan: Integración · ronda 3 de pedidos de Trello (03/12 a 08/12)

## Approach
Igual que en la ronda 2, casi todo queda dentro de `integrations/` y `security/`. Las interfaces de `base.py` no cambian de forma, solo `DiningReservation` suma campos opcionales.

- **Comedor:** `DiningLive` deja `/reservations/me` (token del docente) y pasa a `GET /internal/v1/reservations?userId&from&to` con el token de servicio de CORE (`ServiceTokenAuth`), paginando con `cursor` (hasta 10 páginas). La reserva trae `endAt` y `title`; el monto pasa a ser opcional.
- **Firma del gateway:** `gateway_hmac.verify()` implementa el formato que pasó CORE el 04/12. El `before_request` la exige cuando `GATEWAY_HMAC_ENABLED=true`. El chequeo `X-User-Id == sub` se hace en `decorators._authenticate`, que es donde se conoce el JWT.
- **W-53:** `AcademicLive` arma "Mis cursos" con la respuesta de `/docentes/{D}/cursos` (`{docenteId, rol, curso}`), sin pedir el detalle de cada curso. Esos objetos parciales viven solo en `_teacher_cache`, nunca en `_cache` (detalle completo). `get_course`/`authorize_course` siguen pidiendo el detalle.
- **W-62:** `HttpClient` no respeta `Retry-After` y convierte un 429 en `UpstreamError` 503 `UPSTREAM_RATE_LIMITED` con header `Retry-After`. El handler de errores pasa a copiar headers de `AppError`.
- **Eventos:** `courseId`/`subjectId` como string en los dos eventos `teacher.*`.
- **Tienda:** el path pasa a `/orders/me`, y `STORE_BASE_URL` incluye el prefijo (`<CORE>/api/v1/store` por el gateway, `<M5>/api/v1` directo).
- **mock-core:** `/ga/.../docentes/{id}/cursos` devuelve la forma de G9 y suma la ruta interna de Comedor (`/dining/internal/v1/reservations`) con el token de servicio.

## Decisions
| # | Decision | Alternatives considered | Trade-off |
|---|----------|-------------------------|-----------|
| D1 | Comedor con `ServiceTokenAuth(provider)`. El `TokenProvider` se crea también cuando `DINING_MODE=live`. | Token estático propio para G4 | Mismo token que GA/eventos; sin variables nuevas. |
| D2 | `DiningReservation`: `amount`/`currency` pasan a `str \| None`; se agregan `end_at: datetime \| None` y `title: str \| None`; `site_name` pasa a `str \| None`. Sin monto → `None` y sin warning (AC-3). Con monto y sin moneda → ARS + warning (igual que hoy). | Borrar monto y moneda | La ruta vieja (forma `slot`/`cost`) se sigue entendiendo con el mismo parser tolerante: cero costo de mantenerla. |
| D3 | El filtro de fechas sigue también local (`start <= slot.date() <= end`), aunque G4 ya filtra con `from`/`to`. | Confiar en G4 | Defensa barata; las reservas vienen en UTC. |
| D4 | Paginación: `cursor=<nextCursor>`, tope 10 páginas (igual que Tienda). Al llegar al tope se loguea `dining_pages_truncated` y se devuelve lo leído. | Error 502 | El calendario no se cae por un docente con muchas reservas. |
| D5 | 401/403 de Comedor → `UPSTREAM_REJECTED` (igual que hoy) + `log.warning("dining_rejected", upstreamStatus, upstreamCode)`. El calendario lo marca `degraded: ["dining"]` como cualquier fuente. | Propagar el error al calendario | Comportamiento actual (AC-5 pide "el mismo error que hoy"). |
| D6 | Firma: `hex(HMAC-SHA256(secret, "METHOD\npath\nsub\ncorrelationId\ntimestamp"))`, `path` = path crudo codificado (`RAW_URI`/`REQUEST_URI`, sin query; `request.path` viene decodificado — corregido tras la respuesta de CORE del 08/12), `sub = X-User-Id` (CORE: nunca vacío; `service:<módulo>` con token de servicio), timestamp en ms con tolerancia ±5 min (`app.time.now_utc`), `hmac.compare_digest` sobre el hex en minúsculas. | Firmar el body | Es el formato de CORE (body no firmado). |
| D7 | Exentos: `/api/v1/health*`, `/docs*`, `/apidocs*` y `OPTIONS` (preflight CORS, no lo firma nadie). | Solo health | AC-9. |
| D8 | AC-8 en `_authenticate`: si `gateway_hmac_enabled` y el principal no es de servicio estático, `X-User-Id` debe ser igual a `principal.user_id` → si no, 401 `GATEWAY_SIGNATURE_INVALID`. Rutas sin token (health) no pasan por ahí. | Decodificar el JWT en el `before_request` | No duplica la verificación del token. Un token de servicio de CORE también trae `sub` y se compara igual. |
| D9 | `GATEWAY_HMAC_ENABLED=true` sin `GATEWAY_HMAC_SECRET` → problema en `ConfigError` (falla el arranque). Se borra el warning `gateway_hmac_enabled_but_verify_not_implemented`. | Warning | AC-10. |
| D10 | W-53: cada elemento con `curso` (dict) se convierte en un `CourseDetail` parcial (`teachers=[(0, docenteId, rol)]`, `enrollments=[]`, `schedule` plano, `active_enrolled=inscriptosActivos`, `campus_name=sedeNombre`, `room_name=aulaNombre`). Elementos sin `curso` (forma vieja `{id}`/`{cursoId}`) siguen pidiendo el detalle. | Pedir siempre el detalle | 1 pedido por docente (AC-11); compatibilidad si G9 vuelve a la forma vieja. |
| D11 | `_teacher_cache[(key, period)]` guarda `list[int \| CourseDetail]`: parciales tal cual, ids para resolver con `_details` (que usa `_cache`). Los parciales nunca entran en `_cache`. | Guardar parciales en `_cache` | `get_course` siempre devuelve detalle completo (padrón, docentes) → `authorize_course` y AC-13 intactos. |
| D12 | Periodo del parcial: si `curso.periodo` trae fechas se usa `_period`; si no, `Period(id, anio/0, numero/0, date.min, date.min)` (mismo default que `_detail`). | Fallar | El listado no se cae porque G9 abrevie el período. |
| D13 | `CourseSummary.campus_name` y `Schedule.room_name` (opcionales) → `CourseDto.campusName` y `ScheduleDto.roomName` (aditivo). El frontend los prefiere sobre el catálogo fijo `CAMPUS`. | No exponerlos | AC-12 pide sede y aula de `curso`. |
| D14 | `Retry(respect_retry_after_header=False)`. 429 → `UpstreamError(status=503, code="UPSTREAM_RATE_LIMITED", upstream_status=429, retry_after=<header o "60">)`. Eventos/notificaciones ya convierten `UpstreamError` en `PublishError(retryable=True)`. El directorio deja pasar `UPSTREAM_RATE_LIMITED` sin envolverlo. | Esperar el `Retry-After` | AC-14/AC-15; el worker de gunicorn no se bloquea. |
| D15 | `AppError.headers` (dict, default vacío); `register_error_handlers` los copia a la respuesta. | Header en `extra` | `extra` va al body. |
| D16 | Tienda: `StoreLive.path = "/orders/me"`; `STORE_BASE_URL` trae el prefijo `/api/v1` (directo) o `/api/v1/store` (gateway). | Variable de prefijo aparte | Una sola variable, como `ACADEMIC_BASE_URL`. |

## Changes
| Area / module | File / symbol | Change | Serves |
|---|---|---|---|
| base | `app/integrations/base.py:DiningReservation` (`end_at`, `title`, opcionales) · `CourseSummary.campus_name` · `Schedule.room_name` | modify | AC-2, AC-3, AC-12 |
| dining | `app/integrations/campus_dining_live.py:DiningLive.list_dining_reservations` (ruta interna, params, cursor, log de rechazo) · `_reservation` (title, endAt, monto opcional) | modify | AC-1..AC-5 |
| factory | `app/integrations/factory.py` → provider también con `dining_mode=live`; Comedor con `ServiceTokenAuth` | modify | AC-1 |
| calendar | `app/services/calendar_service.py` → `end`, `title`, `location`, `reference` sin monto si falta | modify | AC-2, AC-3 |
| security | `app/security/gateway_hmac.py:verify/sign/register_gateway_hmac` | modify | AC-6, AC-7, AC-9 |
| security | `app/security/decorators.py:_authenticate` → chequeo `X-User-Id` | modify | AC-8 |
| config | `app/config.py:from_env` → error si HMAC sin secreto | modify | AC-10 |
| app | `app/__init__.py` → sacar warning viejo | modify | AC-10 |
| errors | `app/errors.py:AppError.headers`, `UpstreamError(retry_after=)`, handler | modify | AC-14 |
| http | `app/integrations/http.py` → `respect_retry_after_header=False`, 429 → 503 | modify | AC-14, AC-15 |
| directory | `app/integrations/student_directory_live.py:get_profiles` → no envolver `UPSTREAM_RATE_LIMITED` | modify | AC-14 |
| GA | `app/integrations/academic_live.py` → `_teacher_rows`, `_partial`, cache mixto | modify | AC-11, AC-12, AC-13 |
| courses | `app/schemas/courses.py`, `app/services/course_service.py:course_dto` → `campusName`, `roomName` | modify | AC-12 |
| events | `app/services/grade_service.py`, `attendance_service.py`, `app/constants.py` (comentario) | modify | AC-16 |
| store | `app/integrations/campus_store_live.py` → `/orders/me` | modify | AC-17 |
| mock-core | `mock-core/app/routes_neighbors.py` (forma G9 en `/docentes/{id}/cursos`, ruta interna de Comedor) | modify | AC-11, AC-1 |
| compose | `backend/docker-compose.yml` → `DINING_MODE=live`, `DINING_BASE_URL=http://mock-core:8090/dining` (agregado al implementar) | modify | AC-1 |
| docs | `backend/docs/eventos.md`, `backend/app/routes/docs.py` (intro de Swagger), `mock-core/README.md` (agregado al implementar) | modify | AC-16, AC-14 |
| frontend | `frontend/src/lib/domain.js`, `MyCourses.jsx`, `Calendar.jsx`, `Dashboard.jsx` → preferir `campusName`/`roomName` | modify | AC-12 |
| docs | `backend/.env.example`, `docs/RAILWAY.md`, `CLAUDE.md`, `backend/docs/BACKEND_DESIGN.md`, `docs/ARCHITECTURE.md` | modify | AC-18, AC-19 |

## Data & contracts
- **DB:** sin cambios.
- **Salida a G4:** `GET {DINING_BASE_URL}/internal/v1/reservations?userId=&from=YYYY-MM-DD&to=YYYY-MM-DD[&cursor=]`, `Authorization: Bearer <svc>`. Respuesta `{items:[{id,type,title,siteId,startAt,endAt,status}], nextCursor}` (swagger G4, tag Integracion). `DINING_BASE_URL` = raíz del servicio de Comedor.
- **Entrada desde el gateway:** headers `X-Core-Signature`, `X-Core-Timestamp` (ms), `X-User-Id`, `X-Correlation-Id`. Código nuevo `GATEWAY_SIGNATURE_INVALID` (401).
- **Códigos nuevos:** `GATEWAY_SIGNATURE_INVALID` (401), `UPSTREAM_RATE_LIMITED` (503 + `Retry-After`).
- **API propia (aditivo):** `CourseDto.campusName`, `ScheduleDto.roomName`. En el calendario, `DINING_RESERVATION.reference` sin `amount`/`currency` cuando G4 no los manda.
- **Eventos:** `courseId`, `subjectId` → string en `teacher.exam-result.published.v1` y `teacher.attendance.recorded.v1`.
- **Config:** `GATEWAY_HMAC_SECRET` obligatorio si `GATEWAY_HMAC_ENABLED=true`. `STORE_BASE_URL` ahora incluye el prefijo `/api/v1` (o `/api/v1/store`).

## Testing strategy
- **Unit:** `tests/unit/test_gateway_hmac.py` (nuevo: firma válida con query, inválida, faltante, timestamp viejo, exentos, deshabilitado, `X-User-Id` ≠ `sub`); `test_config_principal.py` (HMAC sin secreto → `ConfigError`).
- **Contract:** `test_live_adapters.py` → 1 sola llamada con forma `{docenteId, rol, curso}` (AC-11/12), `get_course` sigue pidiendo detalle (AC-13), 429 → 503 rápido con `Retry-After` (AC-14), `respect_retry_after_header is False` (AC-15).
- **Integration:** `test_dining_live.py` reescrito para la ruta interna (AC-1..AC-5); `test_store_live.py` con `BASE=<core>/api/v1/store` (AC-17); test de eventos con `courseId` string (AC-16); calendario con reserva sin monto.
- **E2E / mock-core:** `pytest tests/integration/test_e2e_*.py`; `mock-core/tests/test_neighbors.py` para la forma nueva y la ruta de Comedor.

## Risks & rollback
- Activar `GATEWAY_HMAC_ENABLED=true` antes de que CORE cargue el secreto deja afuera todo pedido (incluido el frontend vía nginx, que no pasa por el gateway). Por eso queda en `false` por default y el paso 4 manual lo activa.
- Si G9 vuelve a la forma `{id}`, el parser cae al detalle por curso (D10).
- Rollback: revertir el commit; no hay migraciones.

## Docs impact
- [x] ARCHITECTURE.md (`gateway_hmac.py` deja de ser stub)
- [ ] SYSTEM-DESIGN.md
