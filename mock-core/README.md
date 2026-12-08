# mock-core — simulador externo de CORE, Gestión Académica y Backoffice

Servicio **aparte** del `teacher-service` (otro proceso, otra imagen, otro schema de base de datos). El Portal Docente
le habla solo por HTTP y Socket.IO, igual que lo haría con los módulos reales. Pasar a los módulos reales es cambiar
URLs y credenciales en el teacher-service; no se toca código.

| Qué simula | Rutas | Contrato |
|---|---|---|
| CORE: auth | `POST /api/v1/auth/login · refresh · logout · password/forgot`, `GET /api/v1/auth/me`, `GET /.well-known/jwks.json` | CORE `/docs` |
| CORE: wallet | `GET /api/v1/wallets/me`, `GET …/transactions`, `POST …/top-ups` (Idempotency-Key) | CORE `/docs` |
| CORE: wallet interno | `POST /internal/v1/wallets/{userId}/debits · credits`, `POST /internal/v1/wallet-transactions/{id}/reversals` | planilla CORE v5 |
| CORE: notificaciones | `GET/PATCH /api/v1/notifications…`, `POST /internal/v1/notifications` | CORE `/docs` |
| CORE: **tiempo real** | Socket.IO `/socket.io`, namespace `/notifications`, evento `notification.created` | planilla CORE v5 (WebSocket) |
| CORE: eventos | `POST/GET /internal/v1/events` (valida `source` = módulo del token) | CORE `/docs` |
| CORE: service auth | `POST /internal/v1/service-auth/token` | CORE `/docs` |
| Gestión Académica | `/ga/planificacion/periodos · turnos-examen · cursos · cursos/{id} · docentes/{docenteId}/cursos`, `PUT …/inscripciones/{alumnoId}`, `/ga/academica/asignaturas/{id}/correlatividades` | adaptador `academic_live` |
| Backoffice | `/backoffice/internal/v1/users/{userId}` | adaptador `student_directory_live` |
| Comedor (M4) | `/dining/internal/v1/reservations?userId&from&to` (forma del swagger de M4, tag Integracion; datos fijos) | adaptador `campus_dining_live` (`DINING_BASE_URL=<mock-core>/dining`) |

Las rutas de GA y Backoffice exigen un **token de servicio** de CORE (como en el ecosistema real). GA responde como G9 detrás del gateway: sin token o token inválido → 401 `UNAUTHORIZED`; token de usuario o de un módulo que no es `teacher` → 403 `FORBIDDEN`.

## Variables de entorno

| Variable | Default | Para qué |
|---|---|---|
| `DATABASE_URL` | — (obligatoria) | Postgres. Acepta `postgres://` y `postgresql://` (Railway) |
| `DB_SCHEMA` | vacío | Schema propio dentro de un Postgres compartido (ej. `mock_core`); se crea solo |
| `PORT` | `8090` | Puerto HTTP (Railway lo inyecta) |
| `SERVICE_CLIENTS` | vacío | Pares `clientId:secret` separados por coma. El teacher-service usa `teacher-service:<secret>` |
| `MOCK_DATASET` | `demo` | `demo` = datos realistas, `base` = mínimos |
| `NEIGHBORS_AUTH` | `service_token` | `none` deja `/ga`, `/backoffice` y `/dining` abiertos: sirve cuando CORE es el real y este mock solo hace de Gestión Académica |
| `SEED_ON_START` | `true` | Crea usuarios y billeteras de ejemplo al arrancar (idempotente) |
| `APP_ENV` | `development` | `production` activa cookie `Secure` |
| `COOKIE_SECURE` / `COOKIE_SAMESITE` | según `APP_ENV` / `Lax` | Cookie del refresh token |
| `CORS_ORIGINS` | vacío | Orígenes permitidos para HTTP y Socket.IO si el navegador le pega directo. `*` abre Socket.IO a cualquier origen (la conexión se autentica con token, no con cookies). Por el nginx/Vite del front no hace falta |
| `JWT_ISSUER` / `JWT_AUDIENCE` | `uadenet-core` / `uadenet` | Claims de los tokens |
| `ACCESS_TOKEN_TTL_SECONDS` / `REFRESH_TOKEN_TTL_SECONDS` | `900` / `604800` | Vida de los tokens |

Usuarios demo (password `Uade2026!`): `maria.gomez@uade.edu.ar`, `carlos.diaz@uade.edu.ar` (docentes),
`juan.perez@uade.edu.ar` (alumno), `secretaria.academica@uade.edu.ar` (ACADEMIC_ADMIN).

## Correr y testear

```bash
cd mock-core
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q                      # usa SQLite, no necesita Docker ni Postgres
DATABASE_URL=sqlite:///mock.db SERVICE_CLIENTS=teacher-service:secret .venv/bin/python -c "from app.realtime import socketio; from app import create_app; a=create_app(); socketio.run(a, port=8090, allow_unsafe_werkzeug=True)"
```

En producción corre con `gunicorn -k gthread -w 1 --threads 100` (un solo proceso: el push de Socket.IO es en memoria).
