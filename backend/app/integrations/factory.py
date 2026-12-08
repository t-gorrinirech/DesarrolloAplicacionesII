from __future__ import annotations

from dataclasses import dataclass
from types import ModuleType

from flask import current_app

from app.config import Settings

from .academic_live import AcademicLive
from .academic_mock import AcademicMock
from .base import AcademicClient, CampusClient, CoreEventsClient, NotificationsClient, StudentDirectoryClient
from .campus_dining_live import DiningLive, NoDining
from .campus_mock import CampusMock
from .campus_store_live import StoreLive
from .core_events_live import CoreEventsLive
from .core_events_mock import CoreEventsMock
from .http import HttpClient
from .notifications import NotificationsLive, NotificationsMock
from .outbound_auth import ForwardUserToken, NoAuth, OutboundAuth, ServiceTokenAuth, StaticBearer
from .student_directory_live import StudentDirectoryLive
from .student_directory_mock import StudentDirectoryMock
from .token_provider import TokenProvider


@dataclass
class Integrations:
    academic: AcademicClient
    core_events: CoreEventsClient
    directory: StudentDirectoryClient
    modes: dict[str, str]
    notifications: NotificationsClient
    campus: CampusClient


def _auth(kind: str, static_token: str, provider: TokenProvider | None) -> OutboundAuth:
    if kind == "static_bearer":
        return StaticBearer(static_token)
    if kind == "service_token" and provider is not None:
        return ServiceTokenAuth(provider)
    return NoAuth()


def build_integrations(cfg: Settings) -> Integrations:
    timeout = (cfg.http_timeout_connect, cfg.http_timeout_read)
    provider = None
    if (
        "live"
        in (
            cfg.academic_mode,
            cfg.core_events_mode,
            cfg.student_directory_mode,
            cfg.notifications_mode,
        )
        or cfg.dining_mode == "live"
    ):
        provider = TokenProvider(
            cfg.core_base_url, cfg.core_service_client_id, cfg.core_service_client_secret, timeout=timeout
        )

    if cfg.academic_mode == "live":
        academic: AcademicClient = AcademicLive(
            HttpClient(
                "academic",
                cfg.academic_base_url,
                _auth(cfg.academic_auth, cfg.academic_static_token, provider),
                timeout=timeout,
                max_retries=cfg.http_max_retries,
            ),
            cache_ttl=cfg.academic_course_cache_ttl,
            fanout_concurrency=cfg.academic_fanout_concurrency,
        )
    else:
        academic = AcademicMock(mock_data(cfg.mock_dataset))

    if cfg.core_events_mode == "live":
        events: CoreEventsClient = CoreEventsLive(
            HttpClient(
                "core",
                cfg.core_base_url,
                _auth(cfg.core_events_auth, cfg.core_events_static_token, provider),
                timeout=timeout,
                max_retries=cfg.http_max_retries,
            )
        )
    else:
        events = CoreEventsMock()

    if cfg.student_directory_mode == "live":
        directory: StudentDirectoryClient = StudentDirectoryLive(
            HttpClient(
                "student-directory",
                cfg.student_directory_base_url,
                _auth(cfg.student_directory_auth, cfg.student_directory_static_token, provider),
                timeout=timeout,
                max_retries=cfg.http_max_retries,
            ),
            path_prefix=cfg.student_directory_path_prefix,
        )
    else:
        directory = StudentDirectoryMock(mock_data(cfg.mock_dataset))

    if cfg.notifications_mode == "live":
        notifications: NotificationsClient = NotificationsLive(
            HttpClient(
                "core",
                cfg.core_base_url,
                _auth("service_token", "", provider),
                timeout=timeout,
                max_retries=cfg.http_max_retries,
            )
        )
    else:
        notifications = NotificationsMock()

    campus: CampusClient = CampusMock()
    if cfg.dining_mode == "live":
        campus = DiningLive(
            HttpClient(
                "dining",
                cfg.dining_base_url,
                _auth(
                    "service_token", "", provider
                ),  # ruta interna de M4: token de servicio, nunca el del docente
                timeout=timeout,
                max_retries=cfg.http_max_retries,
            ),
            rest=campus,
        )
    elif cfg.dining_mode == "off":
        campus = NoDining(rest=campus)
    if cfg.store_mode == "live":
        campus = StoreLive(
            HttpClient(
                "store",
                cfg.store_base_url,
                ForwardUserToken(),
                timeout=timeout,
                max_retries=cfg.http_max_retries,
            ),
            rest=campus,
        )

    return Integrations(
        academic,
        events,
        directory,
        {
            "academic": cfg.academic_mode,
            "coreEvents": cfg.core_events_mode,
            "studentDirectory": cfg.student_directory_mode,
            "notifications": cfg.notifications_mode,
            # Tienda real (compras) y Comedor (reservas). TODO(Eventos): llega por eventos de CORE, sigue simulado.
            "campus": ",".join(
                p
                for p in (
                    "store:live" if cfg.store_mode == "live" else "",
                    f"dining:{cfg.dining_mode}" if cfg.dining_mode != "mock" else "",
                )
                if p
            )
            or "mock",
            "core": "external",  # CORE (real o el servicio mock-core) siempre se consume por HTTP
        },
        notifications,
        campus,
    )


def mock_data(dataset: str) -> ModuleType:
    """Fixtures module behind the GA/Backoffice mocks and `flask seed` (MOCK_DATASET)."""
    from . import fixtures, fixtures_demo

    return fixtures_demo if dataset == "demo" else fixtures


def get_integrations() -> Integrations:
    return current_app.extensions["integrations"]
