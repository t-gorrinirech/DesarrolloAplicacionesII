---
feature: integracion-trello-ronda3
status: approved   # draft | approved | done
owner: G2 · Portal Docente
created: 2026-12-08
---

# Integración · ronda 3 de pedidos de Trello (03/12 a 08/12)

## Problem
Después de la ronda 2, otros grupos y CORE nos dejaron pedidos y respuestas nuevas en Trello:
- Comedor (G4) no aparece en el calendario docente. G4 publicó una ruta interna nueva para leer reservas con nuestro token de servicio.
- CORE (G10) nos pasó el formato de la firma del gateway (`X-Core-Signature`). Hoy `gateway_hmac.verify()` siempre devuelve `False` (W-11).
- G9 confirmó que `GET …/docentes/{docenteId}/cursos` ya trae el horario de cada curso. Nosotros igual pedimos el detalle de cada curso (1+N pedidos, W-53).
- Cuando CORE responde 429, nuestro cliente HTTP espera el `Retry-After` (hasta 60 s) y el worker de gunicorn muere por timeout (W-62).
- CORE pidió `courseId` y `subjectId` como texto en los eventos `teacher.*`. Hoy van como número.
- CORE confirmó los roles definitivos: `IT_ADMIN` (no `ADMIN_IT`) y `ACADEMIC_ADMIN`.
- CORE ya cargó `STORE_SERVICE_URL`: la Tienda se puede leer por el gateway, como pide el §11.
- El secreto de servicio de `teacher-service` estaba mal y CORE generó uno nuevo (problemas 3 y 4). Eso es configuración, no código.

## Goals
- El calendario docente muestra las reservas reales de Comedor, leídas con el token de servicio.
- El teacher-service verifica la firma del gateway de CORE cuando `GATEWAY_HMAC_ENABLED=true`.
- "Mis cursos" y el calendario hacen 1 solo pedido a G9.
- Un 429 de un vecino se responde enseguida con 503, sin bloquear el worker.
- Los eventos `teacher.*` mandan `courseId` y `subjectId` como string.
- La Tienda se lee por el gateway de CORE.
- Docs y `.env.example` con los roles definitivos y los pasos de configuración pendientes.

## Non-goals
- Consumir eventos de Comedor por el bus de CORE (opción 2 de G4). Seguimos por REST.
- Calendario de Eventos (G6): sigue esperando una ruta REST de G6.
- `actionUrl` del aviso de nota: lo arma CORE (I-01). G2 no cambia nada.
- Publicar `teacher.exam-created.v1`, `teacher.acta-generated.v1` o `teacher.acta-annulled.v1`: CORE no los cataloga.
- Cargar secretos en Railway, redesplegar y responder en Trello: lo hace el equipo a mano (ver "Pasos manuales").

## User stories
- Como docente, quiero ver mis turnos de comedor en el calendario.
- Como docente, quiero que "Mis cursos" cargue aunque muchos docentes entren a la vez.
- Como equipo G2, queremos rechazar pedidos que no vienen del gateway de CORE.
- Como Analítica (G7), quiero `courseId` como texto en los eventos, igual que los manda G9.

## Acceptance criteria

**Comedor (problema 1)**
- **AC-1** Dado `DINING_MODE=live`, cuando el docente `D` abre el calendario del 01/12 al 31/12, entonces el teacher-service hace `GET {DINING_BASE_URL}/internal/v1/reservations?userId=D&from=2026-12-01&to=2026-12-31` con `Authorization: Bearer <token de servicio de CORE>`. Nunca manda el token del docente.
- **AC-2** Dada la respuesta `{"items":[{"id":"9d7a…","type":"DINING_RESERVATION","title":"Comedor - Sede Monserrat","siteId":"…","startAt":"2026-12-05T15:00:00.000Z","endAt":"2026-12-05T15:45:00.000Z","status":"RESERVED"}],"nextCursor":null}`, cuando se arma el calendario, entonces se ve un turno el 05/12 de 15:00 a 15:45 UTC, con título "Comedor - Sede Monserrat" y estado `CONFIRMED`. `ATTENDED` se muestra como `ATTENDED`.
- **AC-3** Dada una reserva sin monto (la ruta nueva no lo trae), cuando se arma el calendario, entonces la entrada no muestra monto y no se loguea un warning por eso.
- **AC-4** Dado que la respuesta trae `nextCursor` no nulo, cuando se leen las reservas, entonces se pide la página siguiente con `cursor=<nextCursor>`, hasta 10 páginas como máximo.
- **AC-5** Dado que Comedor responde 401 o 403, cuando se arma el calendario, entonces responde el mismo error `problem+json` que hoy (`UPSTREAM_REJECTED`) y loguea el `code` de G4.

**Firma del gateway (problema 8 punto 2, W-11)**
- **AC-6** Dado `GATEWAY_HMAC_ENABLED=true` y un pedido con `X-Core-Signature = hex(HMAC-SHA256(secret, "GET\n/api/v1/courses\n<sub>\n<X-Correlation-Id>\n<X-Core-Timestamp>"))`, cuando llega a `/api/v1/courses?x=1`, entonces se acepta. El path firmado es el que recibe el teacher-service, sin query string. `sub` sale de `X-User-Id`.
- **AC-7** Dada una firma incorrecta, una firma que falta o un `X-Core-Timestamp` a más de 5 minutos de nuestro reloj, cuando llega el pedido, entonces responde 401 `problem+json` con `code=GATEWAY_SIGNATURE_INVALID`.
- **AC-8** Dado un pedido firmado con `X-User-Id` distinto del `sub` del JWT, cuando llega, entonces responde 401 `GATEWAY_SIGNATURE_INVALID`.
- **AC-9** `/api/v1/health*`, `/docs` y `/apidocs` no exigen firma. Con `GATEWAY_HMAC_ENABLED=false` (default) nada cambia.
- **AC-10** `GATEWAY_HMAC_ENABLED=true` sin `GATEWAY_HMAC_SECRET` hace fallar el arranque con un error de configuración claro.

**"Mis cursos" con 1 pedido (W-53)**
- **AC-11** Dado un docente con 8 cursos, cuando abre "Mis cursos" o el calendario, entonces el teacher-service hace 1 solo pedido a G9 (`/planificacion/docentes/D/cursos`) y no pide `/planificacion/cursos/{id}`.
- **AC-12** Dado cada elemento `{docenteId, rol, curso}` de esa respuesta, cuando se arma la lista, entonces cada curso muestra asignatura, período, día, hora de inicio, hora de fin, sede, aula, modalidad, estado, cupo e inscriptos, tomados de `curso`.
- **AC-13** Dado un docente que abre un curso (padrón, acta, asistencia), cuando se arma esa pantalla, entonces se sigue pidiendo el detalle `/planificacion/cursos/{id}`. La pertenencia (`docenteId == sub`) se sigue verificando con ese detalle.

**429 de un vecino (W-62)**
- **AC-14** Dado que un vecino responde 429 con `Retry-After: 60`, cuando el teacher-service lo recibe, entonces responde en menos de 1 s un 503 `problem+json` con `code=UPSTREAM_RATE_LIMITED` y header `Retry-After`. No espera ni reintenta.
- **AC-15** Dado un 503 de un vecino con `Retry-After`, cuando se reintenta un GET, entonces el reintento usa el backoff corto actual y no el `Retry-After`.

**Eventos (problema 8 punto 4)**
- **AC-16** Dados `teacher.exam-result.published.v1` y `teacher.attendance.recorded.v1`, cuando se encolan, entonces `courseId` y `subjectId` van como string (`"1024"`). `grade` sigue siendo número.

**Tienda por el gateway (problema 8 punto 3)**
- **AC-17** Dado `STORE_BASE_URL=<CORE>/api/v1/store`, cuando el docente pide su historial, entonces el teacher-service hace `GET <CORE>/api/v1/store/orders/me?status=COMPLETED&limit=50` con el token del docente.

**Docs (problemas 3, 4, 5, 8)**
- **AC-18** `.env.example`, `docs/RAILWAY.md`, `CLAUDE.md` y `BACKEND_DESIGN.md` usan `IT_ADMIN` (no `ADMIN_IT`) y nombran a `test.academica@uade.edu.ar` como usuario `ACADEMIC_ADMIN` de CORE.
- **AC-19** `docs/RAILWAY.md` explica: la ruta nueva de Comedor y su variable, la firma del gateway (`GATEWAY_HMAC_ENABLED`, `GATEWAY_HMAC_SECRET` = el `TEACHER_GATEWAY_SIGNING_SECRET` de CORE, distinto del `clientSecret`), `STORE_BASE_URL` por el gateway, y cómo reencolar eventos `FAILED` con `flask outbox-requeue --failed`.

## Pasos manuales (fuera del código, los hace el equipo)
1. Cargar en Railway el `clientSecret` nuevo de `teacher-service` (CORE lo pasó por privado el 04/12) y redesplegar `teacher-service` y `outbox-worker`.
2. Correr `flask outbox-requeue --failed`. CORE confirmó que reenviar con el mismo `eventId` no duplica.
3. Probar con `test.docente`: "Mis cursos" responde 200. Con un alumno: `/students/{id}/courses/11/grades` responde 200 por el gateway.
4. Confirmar con G10 que cargó `TEACHER_SERVICE_URL` y `TEACHER_GATEWAY_SIGNING_SECRET`. Después activar `GATEWAY_HMAC_ENABLED=true`.
5. Cambiar `DINING_BASE_URL` y `STORE_BASE_URL` en Railway.
6. Responder en Trello (G1 por la prueba del curso 11, G4, G8 por W-11/W-53/W-62, CORE).

## Constraints
- Contratos: CORE `/docs` y respuesta del 04/12 (formato de firma), swagger de G4 (`/docs`, tag Integracion), respuesta de G9 del 04/12 (W-53).
- Cupo de CORE: 100 pedidos por minuto por IP.
- Reglas del repo: timeout en toda llamada saliente, POST/PUT sin reintento automático, `AppError` con `code` estable, nada de `datetime.now()` (usar `app/time.py`).
- El mock-core imita las formas nuevas (ruta interna de Comedor, firma del gateway si aplica). No se agrega lógica docente ahí.
- E2E y `test_schema_matches_models.py` siguen verdes.

## Affected areas (from ARCHITECTURE.md)
- `integrations/`: `campus_dining_live.py`, `academic_live.py`, `campus_store_live.py`, `http.py`, `factory.py`, `base.py` (`DiningReservation`).
- `security/gateway_hmac.py`, `config.py`, `errors.py`.
- `services/`: `calendar_service`, `course_service`, `grade_service`, `attendance_service`.
- `mock-core/`: ruta de Comedor interna (si el mock la sirve).
- Docs: `backend/.env.example`, `docs/RAILWAY.md`, `CLAUDE.md`, `backend/docs/BACKEND_DESIGN.md`.

## Open questions
- [x] Q1 · Tienda por el gateway (AC-17): entra en esta ronda.
- [x] Q2 · `actionUrl` contradictorio de CORE: no es código de G2, queda fuera de esta ronda.
