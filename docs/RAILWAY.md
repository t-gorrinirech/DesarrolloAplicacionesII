# Despliegue en Railway — Portal Docente UADEnet

Cómo dejar subido el Portal Docente en [Railway](https://railway.com) **conectado a los módulos reales** (CORE, Gestión
Académica, Backoffice, Tienda). Son **4 servicios nuestros**; los demás módulos son de otros equipos y se consumen por URL.
Cada servicio sale de una carpeta del mismo repositorio (monorepo) y se configura con su "Root Directory".

> Para probar en tu máquina sin los módulos reales (simulador `mock-core`) mirá `ejecucion.md`. Esta guía NO usa simuladores.

```
                          Internet (HTTPS)
                                │
                         ┌──────▼───────┐   único servicio nuestro con dominio público
                         │     web      │   nginx + React  (frontend/)
                         └───┬──────┬───┘
        /api/v1/teacher/*    │      │  /api/v1/auth|wallets|notifications, /.well-known, /socket.io (WebSocket)
          (red privada)      │      │  (HTTPS público)
                ┌────────────▼┐     └──────────────▶  CORE  (módulo de otro equipo)
                │ teacher-    │── JWKS · eventos · notificaciones ──▶ CORE
                │ service     │── cursos / actas ───────────────────▶ Gestión Académica
                │ (backend/)  │── ficha de personas ────────────────▶ Backoffice
                └──┬───────▲──┘
                   │       │ outbox
                   │  ┌────┴─────────┐
                   │  │ outbox-worker│   mismo código que teacher-service, otro comando de arranque
                   │  └────┬─────────┘
                ┌──▼───────▼───┐
                │   Postgres   │   schema `public` (solo teacher-service y worker)
                └──────────────┘

   Tienda (módulo 5): "Mis compras" la consulta teacher-service con el token del propio docente.
```

| # | Servicio Railway | Carpeta (Root Directory) | Qué es | Dominio público |
|---|---|---|---|---|
| 1 | `Postgres` | — (plugin de Railway) | Base de datos del Portal Docente | No |
| 2 | `teacher-service` | `backend` | API del Portal Docente (Flask) | **Sí** (para el gateway de CORE) |
| 3 | `outbox-worker` | `backend` | Reintenta eventos y notificaciones fallidos | No |
| 4 | `web` | `frontend` | Frontend React servido por nginx, que además hace de gateway | **Sí** |

> **Por qué solo `web` es público:** el navegador habla únicamente con `web`. nginx reenvía `/api/v1/teacher/*` por la red
> privada a `teacher-service`, y el resto (`/api/v1/auth|wallets|notifications`, JWKS y el WebSocket) a CORE. Así la cookie
> httpOnly del refresh token y el WebSocket funcionan sin CORS y nuestra API no queda expuesta directamente.

Los nombres de servicio de esta guía (`teacher-service`, `Postgres`) se usan en las *variables de referencia*
(`${{teacher-service.PORT}}`). Si les ponés otro nombre, cambialo también ahí.

---

## 0. Antes de empezar: datos que hay que pedir a los otros equipos

| Dato | Se lo pedimos a | Variable donde va |
|---|---|---|
| URL base de CORE (ya la tenemos: `https://core-api-production-e458.up.railway.app`) | — | `CORE_BASE_URL`, `CORE_URL` |
| **Client ID y Secret de servicio** `teacher-service` | CORE | `CORE_SERVICE_CLIENT_ID`, `CORE_SERVICE_CLIENT_SECRET` |
| Catalogar los otros 4 tipos `teacher.*.v1` (hoy solo se publican los 2 del catálogo; ver `docs/PEDIDOS-OTROS-EQUIPOS.md`) | CORE | `CORE_EVENT_CATALOG` |
| Registrar el dominio público de `teacher-service` en el gateway | CORE | `TEACHER_SERVICE_URL` (del lado de CORE) |
| URL del Backoffice que valida los tokens del CORE real (permiso `backoffice:people:read` ya lo da CORE) | Backoffice | `STUDENT_DIRECTORY_BASE_URL` |
| URL base de Gestión Académica y cómo se autentica (token de servicio de CORE o token estático) | Gestión Académica | `ACADEMIC_BASE_URL`, `ACADEMIC_AUTH_VERIFIER` |
| Tienda: va por el gateway de CORE (`<CORE>/api/v1/store`; CORE ya cargó `STORE_SERVICE_URL`) | — | `STORE_BASE_URL` |
| Comedor: URL del backend de M4 (ya la tenemos: `https://modulo-comedor-tp-desarrollo-de-apps-2-production.up.railway.app`) | — | `DINING_BASE_URL` |
| **Secreto de firma del gateway** (`TEACHER_GATEWAY_SIGNING_SECRET` de CORE; NO es el `clientSecret`) | CORE | `GATEWAY_HMAC_SECRET` |
| `iss` y `aud` de los JWT de CORE (se ven decodificando un token real en jwt.io) | CORE | `JWT_ISSUER`, `JWT_AUDIENCE` |
| Que CORE permita el `Origin` del dominio de `web` en su WebSocket (si lo rechaza) | CORE | — |

Además:
1. El repositorio tiene que estar en GitHub y Railway tiene que tener acceso (ver permisos de la organización/repo).
2. **Los secretos no se suben al repositorio**: se cargan solo en la pestaña *Variables* de Railway.
3. Los `railway.json` de cada carpeta ya dicen cómo construir (Dockerfile) y qué healthcheck usar.

Swaggers de referencia: [CORE](https://core-api-production-e458.up.railway.app/docs) ·
[Tienda](https://modulo5daa2-production.up.railway.app/docs) ·
[Comedor](https://modulo-comedor-tp-desarrollo-de-apps-2-production.up.railway.app/docs) (tag *Integracion*) ·
[Backoffice](https://frontend-production-d79fc.up.railway.app/docs/swagger-ui/index.html).

---

## 1. Crear el proyecto y la base de datos

1. Railway → **New Project** → **Deploy PostgreSQL**. Queda un servicio llamado `Postgres`.
2. No hay nada más que configurar: los otros servicios lo referencian con `${{Postgres.DATABASE_URL}}`
   (usa la red privada `postgres.railway.internal`). El servicio convierte solo el formato `postgresql://` de Railway.

Las tablas las crea `teacher-service` con migraciones Alembic en cada arranque.

---

## 2. Servicio `teacher-service`

**New → GitHub Repo → (tu repo)**.

| Pestaña | Campo | Valor |
|---|---|---|
| Settings → Source | **Root Directory** | `backend` |
| Settings → Build | Config file | `backend/railway.json` (es el default de esa carpeta) |
| Settings → Networking | Dominio público | **Generar** (Generate Domain). Lo usa el gateway de CORE: el Portal del Alumno (M1) lee asistencia, notas y resultados por `<CORE>/api/v1/teacher/*`, y CORE lo reenvía a `${TEACHER_SERVICE_URL}/api/v1/*`. Pasarle a CORE ese dominio como `TEACHER_SERVICE_URL` (y acordar `TEACHER_GATEWAY_SIGNING_SECRET`). No sirve el dominio de `web`: su nginx manda todo `/api/v1/*` que no sea `/teacher` a CORE |
| Settings → Deploy | Healthcheck | `/api/v1/health` (ya viene en `railway.json`) |

**Variables** (pestaña *Variables* → *Raw Editor* y pegar; completá los `<...>`):

```env
DATABASE_URL=${{Postgres.DATABASE_URL}}
PORT=8080
APP_ENV=production
RUN_MIGRATIONS=true
RUN_SEED=false
WEB_CONCURRENCY=2

# CORE real: los tokens (RS256) se validan localmente contra su JWKS
AUTH_VERIFIER=jwt
CORE_BASE_URL=https://core-api-production-e458.up.railway.app
CORE_JWKS_URL=${{CORE_BASE_URL}}/.well-known/jwks.json
CORE_SERVICE_CLIENT_ID=teacher-service
CORE_SERVICE_CLIENT_SECRET=<SECRETO QUE DA CORE>
JWT_ISSUER=https://core-api-production-e458.up.railway.app
JWT_AUDIENCE=<aud de CORE, o vacío si no se valida>
LOG_LEVEL=INFO

# Todos los vecinos por HTTP (adaptadores "live")
INTEGRATIONS_MODE=live

# Gestión Académica real (G9). SIEMPRE por el gateway de CORE con el token de servicio de CORE (I-14):
# G9 exige X-Core-Signature (solo la pone CORE) y no acepta el JWT del docente. Nunca la URL directa de G9.
# "Mis cursos" usa GET /planificacion/docentes/{docenteId}/cursos (si da 404, plan B: listado + filtro).
ACADEMIC_BASE_URL=https://core-api-production-e458.up.railway.app/api/v1/academic
ACADEMIC_AUTH_VERIFIER=service_token

# Backoffice real (ficha de personas): backend directo, ruta de servicio /internal/v1, con token de servicio de CORE.
# Usar el Backoffice que valida los tokens del CORE real (pedir la URL a Backoffice: e464 valida el CORE simulado).
STUDENT_DIRECTORY_BASE_URL=<URL del backend de Backoffice integrado con CORE>
STUDENT_DIRECTORY_PATH_PREFIX=/internal/v1
STUDENT_DIRECTORY_AUTH_VERIFIER=service_token

# Eventos a CORE con token de servicio; se despachan al confirmar el cambio y el worker reintenta lo que falle
CORE_EVENTS_AUTH_VERIFIER=service_token
EVENTS_INLINE_DISPATCH=true

# Tienda real por el gateway de CORE (§11): "Mis compras" = GET {STORE_BASE_URL}/orders/me con el token del propio
# docente (no de servicio). CORE reenvía /api/v1/store/* al /api/v1/* de la Tienda.
# Directo a la Tienda (sin gateway) sería STORE_BASE_URL=https://modulo5daa2-production.up.railway.app/api/v1
STORE_MODE=live
STORE_BASE_URL=https://core-api-production-e458.up.railway.app/api/v1/store

# Comedor (calendario): ruta interna de M4 con el token de servicio de CORE (nunca el del docente):
# GET {DINING_BASE_URL}/internal/v1/reservations?userId=&from=&to=  (off = sin reservas; nunca datos de ejemplo)
DINING_MODE=live
DINING_BASE_URL=https://modulo-comedor-tp-desarrollo-de-apps-2-production.up.railway.app

# Firma del gateway de CORE (X-Core-Signature). Activar SOLO cuando CORE confirme que cargó TEACHER_SERVICE_URL y
# TEACHER_GATEWAY_SIGNING_SECRET. El secreto es el TEACHER_GATEWAY_SIGNING_SECRET de CORE, distinto del clientSecret.
GATEWAY_HMAC_ENABLED=false
GATEWAY_HMAC_SECRET=<TEACHER_GATEWAY_SIGNING_SECRET de CORE>

# Swagger en https://<dominio de web>/docs: detrás de nginx la API se ve en /api/v1/teacher
DOCS_API_BASE=/api/v1/teacher

# Anulación de actas: ventana de 3 días; al anular, volver la inscripción en GA al estado previo al acta
ANNUL_WINDOW_DAYS=3
ANNUL_REVERTS_ACADEMIC=true
```

| Variable | Para qué |
|---|---|
| `RUN_MIGRATIONS` | Corre `flask db upgrade` en cada arranque (idempotente) |
| `RUN_SEED=false` | **No** cargar datos demo: los docentes, cursos y alumnos son los reales de CORE / GA / Backoffice |
| `AUTH_VERIFIER=jwt` | Valida RS256 con el JWKS de CORE. (`dev` está prohibido con `APP_ENV=production`) |
| `CORE_BASE_URL` | Base de CORE para pedir el token de servicio, publicar eventos y crear notificaciones |
| `CORE_SERVICE_CLIENT_*` | Credenciales de servicio que entrega CORE. Con ellas se obtiene un token de servicio (`sub=service:teacher`, claim `service`) |
| `JWT_ISSUER` / `JWT_AUDIENCE` | Se exige que coincidan con los claims `iss`/`aud` del token. El `iss` de CORE es su URL (es el default). Vacío = no se valida |
| `LOG_LEVEL` | `INFO` es seguro desde el fix de I-13 (antes cualquier llamada saliente daba 500 con INFO) |
| `CORE_EVENT_CATALOG` | Tipos de evento que se publican (default: `teacher.exam-result.published.v1,teacher.attendance.recorded.v1`, los del catálogo de CORE). Sumar uno cuando CORE lo catalogue |
| `GRADE_DIRECT_NOTIFICATION` | `false` (default): el aviso de nota lo arma CORE con el evento. `true` además lo manda por `POST /internal/v1/notifications` (necesita `notifications:write` y duplica el aviso) |
| `STUDENT_DIRECTORY_PATH_PREFIX` | `/internal/v1` (default). Por `/api/v1`, directo o por el gateway, Backoffice responde 403 a un token de servicio |
| `INTEGRATIONS_MODE=live` | GA, Backoffice, eventos y notificaciones por HTTP |
| `ACADEMIC_AUTH_VERIFIER=service_token` | GA se llama por el gateway de CORE con el token de servicio (`CORE_SERVICE_CLIENT_*`). Es el default; llamar a GA con el JWT del docente ya no se admite (el servicio no arranca). Un 403 de GA sale como `502 ACADEMIC_ACCESS_DENIED`; un 401 `INVALID_GATEWAY_SIGNATURE`, como `502 UPSTREAM_GATEWAY_SIGNATURE_INVALID` |
| `*_AUTH_VERIFIER` | `service_token` = llamar con el token de servicio de CORE. `static_bearer` (con `*_STATIC_TOKEN`) si el otro equipo da un token fijo. `none` = sin autenticación |
| `STORE_MODE=live` | "Mis compras" sale de la Tienda. Solo se muestran órdenes `COMPLETED`. Siempre `paymentMethod=INSTITUTIONAL_BALANCE` |
| `STORE_BASE_URL` | Incluye el prefijo: `<CORE>/api/v1/store` por el gateway (recomendado, §11) o `<Tienda>/api/v1` directo. El servicio agrega `/orders/me` |
| `DINING_MODE` / `DINING_BASE_URL` | `live` + raíz del backend de Comedor: `GET /internal/v1/reservations?userId&from&to` con el token de servicio de CORE (pagina con `cursor`, hasta 10 páginas). Si Comedor responde 401/403, el calendario sale sin turnos (`degraded: ["dining"]`) y el log `dining_rejected` muestra el `code` de G4. `off` = sin reservas |
| `GATEWAY_HMAC_ENABLED` / `GATEWAY_HMAC_SECRET` | Verifican que cada pedido venga del gateway de CORE: `X-Core-Signature` = hex de `HMAC-SHA256(secreto, "METHOD\npath\nsub\nX-Correlation-Id\nX-Core-Timestamp")` (`path` codificado tal como llega, sin query; `sub` = `X-User-Id`, que con token de servicio es `service:<módulo>`), con `X-Core-Timestamp` a menos de 5 min y `X-User-Id` igual al `sub` del token. Si falla: `401 GATEWAY_SIGNATURE_INVALID`. `/api/v1/health*`, `/docs` y `/apidocs` no la piden. Con `true` y sin secreto el servicio **no arranca**. Ojo: con `true`, el front (`web`) también tiene que llegar por el gateway de CORE; hoy nginx va directo a `teacher-service` |
| `ANNUL_WINDOW_DAYS` | Días (default `3`) en que el docente puede anular un acta desde que la generó. Después el acta queda firme: `409 ACTA_ANNUL_WINDOW_EXPIRED` y solo Gestión Académica puede revertirla. El front deshabilita "Anular acta" con `annulableUntil` |
| `ANNUL_REVERTS_ACADEMIC` | `true`: al anular, después de guardar, se hace PUT en GA a cada alumno que el acta había mandado, con el estado previo (CURSADA → `CURSANDO`, FINAL → `REGULAR`, sin nota). Si G9 lo rechaza (hoy solo acepta `REGULAR/LIBRE/APROBADO/DESAPROBADO` para `service=teacher`, así que `CURSANDO` puede dar 400/403) o no responde, el acta **igual queda anulada** y la respuesta trae el warning `ACTA_REVERT_FAILED` (log `acta_revert_failed`). `false` (default): no se llama a GA al anular |
| `WEB_CONCURRENCY` | Procesos de gunicorn (default 3) |
| `DOCS_API_BASE` | Prefijo con el que `/docs` muestra la API (`/api/v1/teacher`, porque el front la publica por el gateway) |

No usar el gateway de CORE para Backoffice: el gateway arma `<BACKOFFICE>/api/v1/<resto>` y esa ruta da 403 a los tokens de servicio.

Roles de CORE (definitivos): `TEACHER`, `STUDENT`, `ACADEMIC_ADMIN`, `ADMIN_STAFF`, `IT_ADMIN`. Usuario de prueba de CORE
con rol `ACADEMIC_ADMIN`: `test.academica@uade.edu.ar` (lectura de cualquier curso, sin escribir).

Si un vecino responde `429` (cupo de CORE: 100 pedidos por minuto por IP), el servicio contesta enseguida `503`
`UPSTREAM_RATE_LIMITED` con header `Retry-After`: no espera ni reintenta.

Al desplegar, el log debe mostrar las migraciones `0001 … 0005` y luego gunicorn escuchando en `0.0.0.0:8080`.

**Los datos de los otros módulos no son obligatorios para arrancar.** Si falta `ACADEMIC_BASE_URL`,
`STUDENT_DIRECTORY_BASE_URL`, `STORE_BASE_URL` o las credenciales de servicio de CORE, el servicio levanta igual y deja un
aviso en el log (`integrations_not_configured: ...`). Los endpoints propios (`/health`, `/docs`, notas y asistencia
guardadas, etc.) responden normal; solo lo que necesita ese módulo responde `503` con `code=UPSTREAM_NOT_CONFIGURED`.
`GET /api/v1/teacher/health/ready` lista qué falta (`missing:<VARIABLE>`). El JWKS se deduce de `CORE_BASE_URL` si no se
define `CORE_JWKS_URL`. Lo único que sigue siendo obligatorio es `DATABASE_URL`.

---

## 3. Servicio `outbox-worker`

Es el **mismo código** que `teacher-service` con otro comando de arranque. Reintenta los eventos y notificaciones que
fallaron (por ejemplo, CORE caído un momento). Sin él, lo que falle al primer intento no se reenvía.

**New → GitHub Repo → (el mismo repo)**.

| Pestaña | Campo | Valor |
|---|---|---|
| Settings → Source | **Root Directory** | `backend` |
| Settings → Config-as-code | **Railway Config File** | `/backend/railway.worker.json` (define `startCommand = flask outbox-worker`, sin healthcheck HTTP) |
| Settings → Networking | Dominio público | No |

**Variables:** las mismas de `teacher-service`, **excepto** `PORT`, `RUN_MIGRATIONS`, `RUN_SEED` y `WEB_CONCURRENCY`
(no sirve HTTP ni migra). Se referencian para no duplicar secretos:

```env
DATABASE_URL=${{Postgres.DATABASE_URL}}
APP_ENV=production
AUTH_VERIFIER=jwt
CORE_BASE_URL=${{teacher-service.CORE_BASE_URL}}
CORE_JWKS_URL=${{teacher-service.CORE_JWKS_URL}}
CORE_SERVICE_CLIENT_ID=${{teacher-service.CORE_SERVICE_CLIENT_ID}}
CORE_SERVICE_CLIENT_SECRET=${{teacher-service.CORE_SERVICE_CLIENT_SECRET}}
JWT_ISSUER=${{teacher-service.JWT_ISSUER}}
JWT_AUDIENCE=${{teacher-service.JWT_AUDIENCE}}
INTEGRATIONS_MODE=live
ACADEMIC_BASE_URL=${{teacher-service.ACADEMIC_BASE_URL}}
ACADEMIC_AUTH_VERIFIER=${{teacher-service.ACADEMIC_AUTH_VERIFIER}}
STUDENT_DIRECTORY_BASE_URL=${{teacher-service.STUDENT_DIRECTORY_BASE_URL}}
STUDENT_DIRECTORY_AUTH_VERIFIER=${{teacher-service.STUDENT_DIRECTORY_AUTH_VERIFIER}}
CORE_EVENTS_AUTH_VERIFIER=${{teacher-service.CORE_EVENTS_AUTH_VERIFIER}}
STORE_MODE=live
STORE_BASE_URL=${{teacher-service.STORE_BASE_URL}}
DINING_MODE=${{teacher-service.DINING_MODE}}
DINING_BASE_URL=${{teacher-service.DINING_BASE_URL}}
```

> Corré **una sola instancia** del worker. Desplegalo después de que `teacher-service` haya migrado la base.
>
> Una variable de referencia `${{teacher-service.X}}` vale **vacío** si `X` no está definida en `teacher-service`.
> Por eso, mientras no tengas un dato, cargalo igual (aunque sea vacío) en `teacher-service`, o dejá esa línea afuera del worker.

---

## 4. Servicio `web` (frontend + gateway)

**New → GitHub Repo → (el mismo repo)**.

| Pestaña | Campo | Valor |
|---|---|---|
| Settings → Source | **Root Directory** | `frontend` |
| Settings → Build | Builder | Dockerfile (de `frontend/railway.json`) |
| Settings → Networking | **Generate Domain** | **Sí**, apuntando al puerto `8080`. Es la URL que se comparte |
| Settings → Deploy | Healthcheck | `/healthz` (ya viene en `railway.json`) |

**Variables:**

```env
PORT=8080
TEACHER_SERVICE_URL=http://${{teacher-service.RAILWAY_PRIVATE_DOMAIN}}:${{teacher-service.PORT}}
CORE_URL=https://core-api-production-e458.up.railway.app
SOCKET_HOST_MODE=upstream
NGINX_RESOLVER=[fd12::10]
```

| Variable | Para qué |
|---|---|
| `PORT` | Puerto donde escucha nginx |
| `TEACHER_SERVICE_URL` | A dónde va `/api/v1/teacher/*` (nginx lo reescribe a `/api/v1/*`). Red privada |
| `CORE_URL` | A dónde van `/api/v1/auth`, `/wallets`, `/notifications`, `/.well-known` y el WebSocket `/socket.io` |
| `SOCKET_HOST_MODE=upstream` | El WebSocket llega a CORE con **su** Host (el edge de Railway enruta por Host). Con `public` iría con el Host de `web` |
| `NGINX_RESOLVER` | DNS de la red privada de Railway (IPv6, **con corchetes**). nginx resuelve en cada request, así que arranca aunque otro servicio todavía no esté arriba |

> Si nginx no pudiera resolver el nombre público de CORE o de `teacher-service` con `[fd12::10]`, generá un dominio público
> para `teacher-service`, usalo en `TEACHER_SERVICE_URL` (`https://…`) y poné `NGINX_RESOLVER=1.1.1.1`.

No hay variables de build: el front llama a rutas relativas (`/api/v1/...`) y al WebSocket del mismo origen.

---

## 5. Orden de despliegue y verificación

Orden recomendado: **Postgres → teacher-service → outbox-worker → web**. Si algo falla por el orden, un *Redeploy* lo resuelve.

Reemplazá `$WEB` por el dominio generado de `web`:

```powershell
$WEB = "tu-servicio-web.up.railway.app"
curl https://$WEB/healthz                       # ok (nginx)
curl https://$WEB/api/v1/teacher/health         # status ok (llega a teacher-service)
curl https://$WEB/.well-known/jwks.json         # JWKS de CORE (RS256)
```

Swagger de nuestra API: **`https://$WEB/docs`** (contrato en `/docs/openapi.json`). Botón *Authorize* → token de CORE.

Prueba funcional en el navegador, en `https://$WEB`, con un **docente real** (cuenta de CORE con rol `TEACHER`):

1. Login → Inicio con sus cursos (cursos = Gestión Académica; nombres de alumnos = Backoffice).
2. **Tiempo real:** con un alumno de ese curso en otra ventana (incógnito) abrí Notificaciones. Con el docente, publicá una
   nota (Mis cursos → Calificaciones). La campana y la lista del alumno se actualizan **sin recargar**
   (DevTools → Network → WS → `/socket.io/` con estado 101).
3. Cuenta institucional → Cargar saldo → el saldo del chip del encabezado sube (billetera de CORE).
4. Mis compras → detalle de una compra → **Medio de pago = Saldo institucional** (nunca tarjeta).
5. Generar un acta: CORE recibe el evento `teacher.acta-generated.v1` y GA refleja el resultado de cada alumno.

---

## 6. Problemas comunes en Railway

| Síntoma | Causa y solución |
|---|---|
| `web` responde `502 Bad Gateway` en `/api/v1/teacher/...` | nginx no llega a `teacher-service`. Revisá `TEACHER_SERVICE_URL`, que el puerto coincida con el `PORT` de `teacher-service` y `NGINX_RESOLVER=[fd12::10]` (con corchetes) |
| `web` responde `502` en `/api/v1/auth/...` | nginx no llega a CORE. Revisá `CORE_URL` (con `https://`) y probá `NGINX_RESOLVER=1.1.1.1` |
| `teacher-service` o el worker no arrancan con `Invalid configuration` | Solo `DATABASE_URL` (y valores mal escritos, como un `PORT` no numérico) impiden el arranque. El log lista **todos** los problemas juntos |
| Un endpoint responde `503` con `UPSTREAM_NOT_CONFIGURED` | Es esperado mientras falte la URL o credencial de ese módulo: `GET /api/v1/teacher/health/ready` dice cuál (`missing:...`) |
| Railway: `dockerfile invalid: failed to parse dockerfile` | Error de sintaxis en el Dockerfile del servicio (ya corregido en `frontend/Dockerfile`). Hacé push y redeploy |
| Login OK pero toda llamada nuestra da `401` | El token no valida: revisá `CORE_JWKS_URL` y que `JWT_ISSUER`/`JWT_AUDIENCE` coincidan con los claims reales (o dejalos vacíos) |
| Login OK pero `/courses` viene vacío o da `502`/`401` | Falla Gestión Académica: revisá `ACADEMIC_BASE_URL`, `ACADEMIC_AUTH_VERIFIER` y que el `docenteId` que espera GA sea el `sub` del JWT |
| Nombres de alumnos vacíos | Falla Backoffice: revisá `STUDENT_DIRECTORY_BASE_URL` y que el token de servicio tenga permiso de lectura de usuarios |
| Eventos en estado `FAILED` en la tabla `outbox_event` | CORE rechaza el evento: 400 = tipo no dado de alta en su catálogo; 401/403 = credenciales de servicio; `EVENT_SOURCE_MISMATCH` = el token de servicio no es del módulo `teacher`. Corregido el problema (p. ej. el `clientSecret` nuevo), reencolarlos con `flask outbox-requeue --failed` (en la consola de `teacher-service` o del worker): vuelven a `PENDING` y el worker los reenvía. CORE no los duplica (mismo `eventId`) |
| Todo pedido da `401 GATEWAY_SIGNATURE_INVALID` | `GATEWAY_HMAC_ENABLED=true` con un secreto distinto del `TEACHER_GATEWAY_SIGNING_SECRET` de CORE, reloj desfasado más de 5 min, o pedidos que no pasan por el gateway (p. ej. el front por nginx). Volver a `false` mientras se revisa |
| Respuestas `503 UPSTREAM_RATE_LIMITED` | Un vecino (casi siempre CORE) respondió 429: se agotó el cupo. El header `Retry-After` dice cuántos segundos esperar |
| Mis compras da `401` | La Tienda exige el JWT de CORE del usuario (sin token: `AUTH_TOKEN_REQUIRED`). Revisá que `STORE_BASE_URL` sea correcta (por el gateway: `<CORE>/api/v1/store`, sin `/orders/me`) y que la sesión esté vigente |
| La sesión se pierde al recargar | La cookie de refresh la fija CORE: entrá por `https://` (el dominio de Railway ya lo es) |
| La campana no se actualiza sola | WebSocket bloqueado: DevTools → Network → WS. `502`: revisá `CORE_URL`. `400`/`403` en `/socket.io/`: CORE rechazó el `Origin` → pedirles que permitan el dominio de `web`. Si conecta pero no llega nada, CORE no está emitiendo `notification.created` para ese usuario |
| `teacher-service`: `ModuleNotFoundError: psycopg2` o `Can't load plugin: sqlalchemy.dialects:postgres` | No debería pasar: el servicio convierte `postgres://`/`postgresql://` a `postgresql+psycopg://`. Verificá que `DATABASE_URL` sea la referencia a Postgres |
| Quiero empezar de cero | En Postgres: `DROP SCHEMA public CASCADE; CREATE SCHEMA public;` y redeploy de `teacher-service` |

---

## 7. Estado de cada integración

| Módulo | Estado |
|---|---|
| CORE: login, refresh, wallet, notificaciones, JWKS | Contrato verificado contra su swagger. Falta probar con credenciales reales |
| CORE: eventos `teacher.*.v1` | CORE valida un **catálogo** de eventos: hay que pedir el alta de los 6 tipos. Si no, se rechazan con 400 y quedan `FAILED` |
| CORE: Socket.IO | Namespace `/notifications`, evento `notification.created`, token en el handshake (`auth.token`). Sin probar con token real |
| Backoffice | `GET /users/{id}` devuelve los campos que usamos. Requiere token de servicio con permiso de lectura |
| Tienda | `GET <CORE>/api/v1/store/orders/me` (gateway de CORE) con el JWT del usuario. Solo órdenes `COMPLETED` |
| Comedor | `GET /internal/v1/reservations?userId&from&to` con el token de servicio de CORE (`DINING_MODE=live`) |
| Gestión Académica | M9 publica su contrato en `<M9>/v3/api-docs`. `academic_live` ya usa sus formas (horario plano, correlatividades agrupadas, nota obligatoria en APROBADO/DESAPROBADO). Se llama por el gateway de CORE con el token de servicio (`ACADEMIC_AUTH_VERIFIER=service_token`) |
| Eventos | Sin REST propio todavía (esperamos una ruta de G6). Hasta entonces el calendario muestra esos datos desde `campus_mock` dentro del servicio (`TODO(Eventos)`) |

---

## 8. Pasos manuales de la ronda 3 (08/12)

Los hace el equipo a mano, en este orden:

1. Cargar en `teacher-service` el `clientSecret` nuevo (`CORE_SERVICE_CLIENT_SECRET`, CORE lo pasó por privado el 04/12) y
   redesplegar `teacher-service` y `outbox-worker`.
2. Reencolar los eventos que quedaron `FAILED` con el secreto viejo: `flask outbox-requeue --failed`.
3. Probar con `test.docente`: "Mis cursos" responde 200. Con un alumno: `/students/{id}/courses/11/grades` responde 200 por el gateway.
4. Confirmar con CORE que cargó `TEACHER_SERVICE_URL` y `TEACHER_GATEWAY_SIGNING_SECRET`. Después cargar
   `GATEWAY_HMAC_SECRET` y activar `GATEWAY_HMAC_ENABLED=true`.
5. Cambiar `DINING_MODE=live`, `DINING_BASE_URL` (raíz de Comedor) y `STORE_BASE_URL=<CORE>/api/v1/store`.
