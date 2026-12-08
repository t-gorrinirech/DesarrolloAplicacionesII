# Portal Docente · UADEnet (TPO Desarrollo de Aplicaciones II, 2Q 2026)

Módulo 2 "Portal del Docente". Repo = `backend/` (Flask, este servicio `teacher-service`) + `frontend/` (React JS)
+ `mock-core/` (servicio EXTERNO que simula CORE + Gestión Académica + Backoffice) + `mockup_pantallas/` (mocks HTML 1ª entrega)
+ `data/` y `data_nueva/` (enunciado TPO y planillas de flujo de datos de los otros grupos). Despliegue: `docs/RAILWAY.md`.

## Alcance de la entrega actual
- Backend + frontend + DB funcionando **SIN conexión con los demás módulos reales**, pero con la topología de producción:
  los vecinos son servicios EXTERNOS que se consumen solo por HTTP/Socket.IO, con los contratos reales (CORE `/docs`,
  planillas de Backoffice, Gestión Académica, Eventos, Comedor, Analítica).
- `mock-core/` (servicio aparte, su propio Dockerfile y schema de DB) simula CORE (login, JWKS, refresh, wallet, débitos,
  notificaciones, eventos, service tokens, **Socket.IO `notification.created`**), Gestión Académica (`/ga`) y Backoffice
  (`/backoffice`). El teacher-service lo usa con sus adaptadores *live*: pasar a los módulos reales = cambiar URLs y secretos.
- NUNCA volver a meter un simulador dentro del teacher-service. Lo único aún en proceso es `campus_mock`
  (Eventos/Comedor/Tienda: en el ecosistema real llegan por eventos de CORE, contrato todavía abierto; `TODO(Eventos/Comedor/Tienda)`).
- Conexiones reales ya cableadas (swaggers y variables en `docs/RAILWAY.md`; el deploy en Railway NO usa `mock-core`, solo se usa en local): CORE, Backoffice (`STUDENT_DIRECTORY_*`), Tienda (`STORE_MODE=live`, token del usuario).
  GA (M9) publica su contrato en `/v3/api-docs`; se consume por el gateway de CORE con el token de servicio de CORE (`ACADEMIC_AUTH_VERIFIER=service_token`). mock-core imita esas formas, pero validar siempre contra el contrato real. Swagger propio en `/docs` (`backend/app/routes/docs.py`, también vía nginx).
- Notificaciones en tiempo real por Socket.IO (namespace `/notifications`); prohibido volver a polling.
- Las compras se abonan ÚNICAMENTE con saldo institucional (`paymentMethod=INSTITUTIONAL_BALANCE`); la tarjeta existe solo al cargar saldo.
- Usuarios demo (`flask seed` en teacher-service + seed de `mock-core`): `maria.gomez@uade.edu.ar` (docente, curso 42), `carlos.diaz@uade.edu.ar` (docente, curso 43),
  `juan.perez@uade.edu.ar` (alumno), `secretaria.academica@uade.edu.ar` (ACADEMIC_ADMIN). Password: `Uade2026!`.
  En el CORE real, el usuario de prueba `ACADEMIC_ADMIN` es `test.academica@uade.edu.ar`.

## Fuentes de verdad (orden)
1. `data/TPO - DEA II 2Q 2026.pdf` (requisitos).
2. CORE OpenAPI: https://core-api-production-e458.up.railway.app/docs (auth, wallet, eventos, notificaciones, gateway).
3. Planillas `data/*.xlsx` (contratos de otros módulos). 4. `backend/docs/BACKEND_DESIGN.md` (§0.1 = últimos cambios).

## Contrato con el ecosistema (no inventar otro)
- IDs de personas = UUID de Backoffice = `sub` del JWT = `docenteId` en GA. Nunca email/legajo como clave.
- Roles (definitivos de CORE): `TEACHER`, `STUDENT`, `ACADEMIC_ADMIN`, `ADMIN_STAFF`, `IT_ADMIN`. Permisos `{modulo}:{recurso}:{accion}`.
- Tokens: JWT RS256, validación local por JWKS. Service tokens `kind=service` (`/internal/v1/service-auth/token`).
- Gateway CORE: `/api/v1/teacher/*` → nuestro `/api/v1/*`, firmado con `X-Core-Signature` (se verifica con
  `GATEWAY_HMAC_ENABLED`/`GATEWAY_HMAC_SECRET`, ver `docs/RAILWAY.md`). Tienda también por el gateway (`<CORE>/api/v1/store`).
- Eventos: `POST /internal/v1/events`, envelope CORE
  (`correlationId` UUID, `source=teacher`, tipos `teacher.<entidad>-<accion>.v1` en `app/constants.py`).
- Dinero: string decimal `"1500.00"` + `currency`. Notas: número JSON (Decimal internamente). Fechas ISO 8601.
- Errores: `application/problem+json` con `code` estable, `detail` en español, `correlationId`, `instance`.

## Backend — comandos (desde `backend/`)
`make up` (docker compose: db + mock-core + api + worker + web; migra y seedea) · `make migrate` · `make seed` · `make test` · `make lint` · `make openapi` · `make outbox`
Local sin Docker para la API: `python -m venv .venv && .venv/bin/pip install -e '.[dev]'`, copiar `.env.example` a `.env`.
Tests: PostgreSQL 16 real vía testcontainers (necesita Docker; sin Docker `pip install pixeltable-pgserver`). E2E: `pytest tests/integration/test_e2e_*.py`
(firman JWT RS256 con una clave de test; el contrato de CORE se prueba en `mock-core/tests`, `pip install -r requirements-dev.txt && pytest`, usa SQLite).

## Reglas de código (backend)
- Código, identificadores y claves de API en inglés. Columnas DB y VALORES de enums en español (`APROBADO`, `PRESENTE`).
- Capas: routes (finas) → services (reglas, transacciones) → models; integraciones solo vía ABCs en `app/integrations/base.py`.
- Routes no tocan `db.session` ni `requests`. Services no importan `flask.request`. Objetos ORM no salen de services.
- Nunca `float` para notas ni dinero; `Decimal`. Nunca `datetime.now()`/`date.today()`: usar `app/time.py`.
- Toda llamada HTTP saliente con timeout; POST nunca se reintenta automáticamente.
- Red FUERA de transacciones de escritura. Sync GA y despacho de eventos DESPUÉS del commit.
- Eventos y notificaciones: encolar en `outbox_event` en la MISMA transacción del cambio de negocio.
- Cambios de DB: migración Alembic escrita a mano (índices parciales, vistas). Mantener verde `tests/test_schema_matches_models.py`.
- Errores: lanzar subclases de `AppError` con `code` estable; nunca JSON de error ad-hoc.
- Comportamiento marcado [OPEN] en el diseño: usar el default indicado y dejar `TODO(<equipo>)`.
- Toda ruta tiene modelos Pydantic de request/response y aparece en Swagger (`/apidocs`).
- `mock-core/` es un simulador: no agregar lógica de negocio docente ahí. Es un deployable independiente (su propio paquete `app`):
  no importar nada entre `backend/` y `mock-core/`.
- Explicar simple al usuario: es un equipo de estudiantes.

## Definition of done (por endpoint)
Schema · service · route · OpenAPI · tests de aceptación (diseño §15.3) · códigos de error (§13.3) · cubierto por los E2E.

## Frontend (React JS) — `frontend/`
Vite + React 19 + Redux Toolkit (RTK Query) + React Router. Comandos: `npm run dev` (5173, `BACKEND_URL` elige el backend),
`npm test` (Vitest), `npm run build`. Docker: servicio `web` del compose (nginx, puerto 3000). Cómo correr todo: `ejecucion.md`.
- Pantallas = mockups 1:1. CSS de cada mockup aislado en `src/styles/pages/<id>.css` bajo `.pg-<id>`; íconos en
  `src/components/icons.generated.jsx`. Ambos se GENERAN con `npm run extract-mockups`: no editarlos a mano.
- Toda llamada HTTP va por `src/api/api.js` (RTK Query). Teacher: `/api/v1/teacher/*`; CORE: `/api/v1/auth|wallets|notifications`.
- Access token solo en memoria (Redux); refresh por cookie httpOnly. Errores: `toApiError()` (problem+json → `detail`).
- Tiempo real: `src/lib/notificationsSocket.js` + `components/RealtimeNotifications.jsx` (una conexión Socket.IO por sesión, montada en `RequireAuth`).
  El navegador habla solo con su origen: Vite (dev) y nginx (Docker/Railway) reenvían `/api/v1/teacher` → teacher-service y el resto → CORE.
- Nunca datos demo ni fallback local para datos del teacher-service (diseño §17.4). Lo que no tiene API: `TODO(<equipo>)`.
