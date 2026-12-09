"""Typed settings parsed once from the environment. Fails fast listing ALL problems (design §5)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from app.constants import CORE_EVENT_CATALOG


class ConfigError(Exception):
    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("Invalid configuration:\n - " + "\n - ".join(problems))


def _db_url(url: str) -> str:
    """Railway/Heroku entregan postgres:// o postgresql://; SQLAlchemy necesita el driver (psycopg 3) en el esquema."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


def _prefix(env: Mapping[str, str], name: str, default: str) -> str:
    """Prefijo de ruta: sin barra final; vacío es válido si la variable está definida (ej. gateway de CORE)."""
    if name not in env:
        return default
    raw = env[name].strip().rstrip("/")
    return raw if not raw or raw.startswith("/") else "/" + raw


def _csv(value: str) -> tuple[str, ...]:
    return tuple(p.strip() for p in value.split(",") if p.strip())


@dataclass(frozen=True)
class Settings:
    app_env: str = "development"
    port: int = 8080
    app_timezone: str = "America/Argentina/Buenos_Aires"
    log_level: str = "INFO"
    cors_origins: tuple[str, ...] = ()

    database_url: str = ""
    db_pool_size: int = 5
    db_pool_recycle: int = 1800

    auth_verifier: str = "jwt"
    token_cache_ttl: int = 60
    token_cache_max_entries: int = 2000
    core_me_path: str = "/api/v1/auth/me"
    service_tokens: tuple[str, ...] = ()
    core_jwks_url: str = ""
    jwt_algorithms: tuple[str, ...] = ("RS256",)
    jwt_issuer: str = "https://core-api-production-e458.up.railway.app"  # `iss` con el que firma CORE
    jwt_audience: str = "uadenet"
    jwt_leeway_seconds: int = 30
    teacher_roles: tuple[str, ...] = ("TEACHER",)
    service_roles: tuple[str, ...] = ("SERVICE",)
    # service tokens allowed on read routes (/results, /students/*, courses attendances/exams/grades, actas)
    service_modules: tuple[str, ...] = ("student", "analytics", "academic")
    admin_roles: tuple[str, ...] = ("ACADEMIC_ADMIN", "ADMIN_STAFF")
    gateway_hmac_enabled: bool = False
    gateway_hmac_secret: str = ""
    invalid_token_limit_per_minute: int = 30

    academic_auth: str = "service_token"
    academic_static_token: str = ""
    core_events_auth: str = "service_token"
    core_events_static_token: str = ""
    student_directory_auth: str = "static_bearer"
    student_directory_static_token: str = ""

    # Datos de ejemplo de `flask seed` y de los adaptadores en modo mock (los tests usan `base`).
    # CORE, GA y Backoffice simulados NO viven acá: son el servicio aparte `mock-core/` (ver mock-core/README.md).
    mock_dataset: str = "base"  # base = test fixtures (Appendix B) | demo = realistic data for demos
    student_portal_base_url: str = "/student"  # prefix of actionUrl in notifications sent to students

    academic_mode: str = "mock"
    core_events_mode: str = "mock"
    student_directory_mode: str = "mock"
    notifications_mode: str = "mock"

    core_base_url: str = "https://core-api-production-e458.up.railway.app"
    core_service_client_id: str = ""
    core_service_client_secret: str = ""
    academic_base_url: str = ""
    student_directory_base_url: str = ""
    # Backoffice: <BASE>/internal/v1/users/{id}, la ruta que acepta el token de servicio (permiso backoffice:people:read).
    # Por /api/v1 (directo o por el gateway de CORE) Backoffice responde 403 a un token de servicio.
    student_directory_path_prefix: str = "/internal/v1"
    store_mode: str = "mock"  # Tienda del Campus (historial de compras); eventos/comedor siguen simulados
    store_base_url: str = ""
    # Comedor (calendario): mock = datos de ejemplo (solo local) | live = GET /internal/v1/reservations con el token
    # de servicio de CORE | off = sin reservas (para entornos reales mientras Comedor no esté conectado).
    dining_mode: str = "mock"
    dining_base_url: str = ""
    docs_api_base: str = (
        "/api/v1"  # prefijo con el que se ve la API en /docs (detrás del gateway: /api/v1/teacher)
    )
    http_timeout_connect: float = 3.0
    http_timeout_read: float = 8.0
    http_max_retries: int = 2
    academic_course_cache_ttl: int = 60
    academic_fanout_concurrency: int = 6

    passing_grade: Decimal = Decimal("4.0")
    regular_threshold: Decimal = Decimal("75.0")
    final_exam_types: tuple[str, ...] = ("FINAL",)
    final_requires_regular: bool = True
    lock_after_acta: bool = True
    annul_reverts_academic: bool = False
    # Días desde la generación en que el docente todavía puede anular un acta; después queda firme.
    annul_window_days: int = 3

    outbox_poll_seconds: int = 5
    outbox_batch_size: int = 20
    outbox_max_attempts: int = 10
    events_inline_dispatch: bool = True
    # Tipos de evento que CORE tiene catalogados: solo esos se encolan (el resto CORE los rechaza con 400).
    core_event_catalog: tuple[str, ...] = CORE_EVENT_CATALOG
    # Aviso de nota publicada: CORE lo arma a partir del evento teacher.exam-result.published.v1. El aviso
    # directo (POST /internal/v1/notifications) duplicaría el aviso y hoy da 403 (falta notifications:write).
    grade_direct_notification: bool = False

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.app_timezone)

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    def unconfigured_integrations(self) -> list[str]:
        """Variables de vecinos que faltan. El servicio arranca igual: lo que las necesita responde 503
        (UPSTREAM_NOT_CONFIGURED) hasta que se carguen; el resto de los endpoints funciona normal."""
        missing: list[str] = []
        if self.academic_mode == "live" and not self.academic_base_url:
            missing.append("ACADEMIC_BASE_URL")
        if self.student_directory_mode == "live" and not self.student_directory_base_url:
            missing.append("STUDENT_DIRECTORY_BASE_URL")
        if self.store_mode == "live" and not self.store_base_url:
            missing.append("STORE_BASE_URL")
        if self.dining_mode == "live" and not self.dining_base_url:
            missing.append("DINING_BASE_URL")
        if (
            "live"
            in (
                self.academic_mode,
                self.core_events_mode,
                self.student_directory_mode,
                self.notifications_mode,
                self.dining_mode,
            )
        ) and not (self.core_service_client_id and self.core_service_client_secret):
            missing.append("CORE_SERVICE_CLIENT_ID/CORE_SERVICE_CLIENT_SECRET")
        return missing

    def as_flask_config(self) -> dict[str, Any]:
        return {
            "SQLALCHEMY_DATABASE_URI": self.database_url,
            "SQLALCHEMY_ENGINE_OPTIONS": {
                "pool_pre_ping": True,
                "pool_recycle": self.db_pool_recycle,
                "pool_size": self.db_pool_size,
            },
            "MAX_CONTENT_LENGTH": 1024 * 1024,
            "JSON_SORT_KEYS": False,
        }

    @classmethod
    def from_env(cls, config_name: str | None = None, environ: Mapping[str, str] | None = None) -> Settings:
        env: dict[str, str] = dict(os.environ if environ is None else environ)
        if config_name == "test":
            env.setdefault("APP_ENV", "test")
            env.setdefault("AUTH_VERIFIER", "dev")
            env.setdefault("INTEGRATIONS_MODE", "mock")
            env.setdefault("EVENTS_INLINE_DISPATCH", "false")
        problems: list[str] = []

        def s(name: str, default: str = "") -> str:
            return env.get(name, default).strip()

        def i(name: str, default: int) -> int:
            raw = s(name)
            if not raw:
                return default
            try:
                return int(raw)
            except ValueError:
                problems.append(f"{name} must be an integer (got {raw!r})")
                return default

        def f(name: str, default: float) -> float:
            raw = s(name)
            if not raw:
                return default
            try:
                return float(raw)
            except ValueError:
                problems.append(f"{name} must be a number (got {raw!r})")
                return default

        def d(name: str, default: str) -> Decimal:
            raw = s(name) or default
            try:
                return Decimal(raw)
            except InvalidOperation:
                problems.append(f"{name} must be a decimal (got {raw!r})")
                return Decimal(default)

        def b(name: str, default: bool) -> bool:
            raw = s(name).lower()
            if not raw:
                return default
            if raw in ("1", "true", "yes", "on"):
                return True
            if raw in ("0", "false", "no", "off"):
                return False
            problems.append(f"{name} must be a boolean (got {raw!r})")
            return default

        def c(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
            raw = s(name)
            return _csv(raw) if raw else default

        def choice(name: str, default: str, allowed: tuple[str, ...]) -> str:
            raw = s(name) or default
            if raw not in allowed:
                problems.append(f"{name} must be one of {allowed} (got {raw!r})")
            return raw

        global_mode = choice("INTEGRATIONS_MODE", "mock", ("mock", "live"))

        def mode(name: str) -> str:
            return choice(name, global_mode, ("mock", "live")) if s(name) else global_mode

        app_env = choice("APP_ENV", "development", ("development", "test", "production"))
        auth_verifier = choice("AUTH_VERIFIER", "jwt", ("introspect", "jwt", "dev"))
        if auth_verifier == "dev" and app_env == "production":
            problems.append("AUTH_VERIFIER=dev is refused when APP_ENV=production")
        # G9 exige el token de servicio de CORE por el gateway (I-14); el JWT del docente no sirve.
        # TODO(G2): bloquear también static_bearer cuando APP_ENV=production (plan D9, pendiente del equipo).
        if s("ACADEMIC_AUTH_VERIFIER") == "user_token":
            problems.append(
                "ACADEMIC_AUTH_VERIFIER=user_token ya no se admite: Gestión Académica (G9) exige el token "
                "de servicio de CORE por el gateway (I-14). Usar service_token."
            )
            academic_auth = "service_token"
        else:
            academic_auth = choice(
                "ACADEMIC_AUTH_VERIFIER", "service_token", ("service_token", "static_bearer", "none")
            )
        tz = s("APP_TIMEZONE") or cls.app_timezone
        try:
            ZoneInfo(tz)
        except Exception:
            problems.append(f"APP_TIMEZONE {tz!r} is not a valid timezone")

        settings = cls(
            app_env=app_env,
            port=i("PORT", 8080),
            app_timezone=tz,
            log_level=(s("LOG_LEVEL") or "INFO").upper(),
            cors_origins=c("CORS_ORIGINS", ()),
            database_url=_db_url(s("DATABASE_URL")),
            db_pool_size=i("DB_POOL_SIZE", 5),
            db_pool_recycle=i("DB_POOL_RECYCLE", 1800),
            auth_verifier=auth_verifier,
            token_cache_ttl=i("TOKEN_CACHE_TTL_SECONDS", 60),
            token_cache_max_entries=i("TOKEN_CACHE_MAX_ENTRIES", 2000),
            core_me_path=s("CORE_ME_PATH") or "/api/v1/auth/me",
            service_tokens=c("SERVICE_TOKENS", ()),
            core_jwks_url=s("CORE_JWKS_URL"),
            jwt_algorithms=c("JWT_ALGORITHMS", ("RS256",)),
            jwt_issuer=s("JWT_ISSUER", cls.jwt_issuer),
            jwt_audience=s("JWT_AUDIENCE", cls.jwt_audience),
            jwt_leeway_seconds=i("JWT_LEEWAY_SECONDS", 30),
            teacher_roles=c("TEACHER_ROLES", cls.teacher_roles),
            service_roles=c("SERVICE_ROLES", cls.service_roles),
            service_modules=c("SERVICE_MODULES", cls.service_modules),
            mock_dataset=choice("MOCK_DATASET", "base", ("base", "demo")),
            student_portal_base_url=(s("STUDENT_PORTAL_BASE_URL") or cls.student_portal_base_url).rstrip("/"),
            admin_roles=c("ADMIN_ROLES", cls.admin_roles),
            gateway_hmac_enabled=b("GATEWAY_HMAC_ENABLED", False),
            gateway_hmac_secret=s("GATEWAY_HMAC_SECRET"),
            invalid_token_limit_per_minute=i("INVALID_TOKEN_LIMIT_PER_MINUTE", 30),
            academic_auth=academic_auth,
            academic_static_token=s("ACADEMIC_STATIC_TOKEN"),
            core_events_auth=choice(
                "CORE_EVENTS_AUTH_VERIFIER", "service_token", ("static_bearer", "service_token", "none")
            ),
            core_events_static_token=s("CORE_EVENTS_STATIC_TOKEN"),
            student_directory_auth=choice(
                "STUDENT_DIRECTORY_AUTH_VERIFIER", "static_bearer", ("static_bearer", "service_token", "none")
            ),
            student_directory_static_token=s("STUDENT_DIRECTORY_STATIC_TOKEN"),
            academic_mode=mode("ACADEMIC_MODE"),
            core_events_mode=mode("CORE_EVENTS_MODE"),
            student_directory_mode=mode("STUDENT_DIRECTORY_MODE"),
            notifications_mode=mode("NOTIFICATIONS_MODE"),
            core_base_url=(s("CORE_BASE_URL") or cls.core_base_url).rstrip("/"),
            core_service_client_id=s("CORE_SERVICE_CLIENT_ID"),
            core_service_client_secret=s("CORE_SERVICE_CLIENT_SECRET"),
            academic_base_url=s("ACADEMIC_BASE_URL").rstrip("/"),
            student_directory_base_url=s("STUDENT_DIRECTORY_BASE_URL").rstrip("/"),
            student_directory_path_prefix=_prefix(env, "STUDENT_DIRECTORY_PATH_PREFIX", "/internal/v1"),
            store_mode=choice("STORE_MODE", "mock", ("mock", "live")),
            store_base_url=s("STORE_BASE_URL").rstrip("/"),
            dining_mode=choice("DINING_MODE", "mock", ("mock", "live", "off")),
            dining_base_url=s("DINING_BASE_URL").rstrip("/"),
            docs_api_base=_prefix(env, "DOCS_API_BASE", "/api/v1") or "/api/v1",
            http_timeout_connect=f("HTTP_TIMEOUT_CONNECT", 3.0),
            http_timeout_read=f("HTTP_TIMEOUT_READ", 8.0),
            http_max_retries=i("HTTP_MAX_RETRIES", 2),
            academic_course_cache_ttl=i("ACADEMIC_COURSE_CACHE_TTL", 60),
            academic_fanout_concurrency=i("ACADEMIC_FANOUT_CONCURRENCY", 6),
            passing_grade=d("PASSING_GRADE", "4.0"),
            regular_threshold=d("REGULAR_THRESHOLD", "75.0"),
            final_exam_types=c("FINAL_EXAM_TYPES", ("FINAL",)),
            final_requires_regular=b("FINAL_REQUIRES_REGULAR", True),
            lock_after_acta=b("LOCK_AFTER_ACTA", True),
            annul_reverts_academic=b("ANNUL_REVERTS_ACADEMIC", False),
            annul_window_days=i("ANNUL_WINDOW_DAYS", 3),
            outbox_poll_seconds=i("OUTBOX_POLL_SECONDS", 5),
            outbox_batch_size=i("OUTBOX_BATCH_SIZE", 20),
            outbox_max_attempts=i("OUTBOX_MAX_ATTEMPTS", 10),
            events_inline_dispatch=b("EVENTS_INLINE_DISPATCH", True),
            core_event_catalog=c("CORE_EVENT_CATALOG", CORE_EVENT_CATALOG),
            grade_direct_notification=b("GRADE_DIRECT_NOTIFICATION", False),
        )
        if settings.gateway_hmac_enabled and not settings.gateway_hmac_secret:
            problems.append(
                "GATEWAY_HMAC_ENABLED=true requiere GATEWAY_HMAC_SECRET (el TEACHER_GATEWAY_SIGNING_SECRET de CORE)"
            )
        if not settings.database_url:
            problems.append("DATABASE_URL is required")
        if settings.annul_window_days < 0:
            problems.append(f"ANNUL_WINDOW_DAYS must be >= 0 (got {settings.annul_window_days})")
        # Las URLs de los vecinos NO son obligatorias para arrancar (ver unconfigured_integrations()).
        # El JWKS de CORE se deduce de CORE_BASE_URL si no se define.
        if settings.auth_verifier == "jwt" and not settings.core_jwks_url:
            settings = replace(settings, core_jwks_url=f"{settings.core_base_url}/.well-known/jwks.json")
        if problems:
            raise ConfigError(problems)
        return settings
